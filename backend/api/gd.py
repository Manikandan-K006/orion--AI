from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from mysql.connector import MySQLConnection

from backend.ai.evaluation import evaluate_transcript
from backend.database import queries
from backend.database.db import get_db
from backend.email_service import send_invitation_email
from backend.models.schemas import GDSessionCreate, GDTranscriptSubmit, GDLeaderboardEntry
from backend.security import get_current_user

router = APIRouter(prefix="/gd", tags=["Group Discussion"])


@router.get("/quote")
def get_gd_quote(
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    quote = queries.get_random_gd_quote(connection)
    if not quote:
        return {"quote": "Together we achieve more!", "author": "Unknown"}
    return quote


@router.get("/topics")
def list_topics(
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> list[dict]:
    return queries.list_gd_topics(connection)


@router.post("/topics/refresh")
def refresh_topic(
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    """Get a fresh random topic (max 3 refreshes per user)."""
    result = queries.refresh_gd_topic(connection, current_user["id"])
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.post("/topics/reset-refreshes")
def reset_refreshes(
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    """Reset refresh count so user gets 3 fresh refreshes on next login."""
    queries.reset_topic_refreshes(connection, current_user["id"])
    return {"message": "Refresh count reset"}


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
def create_gd(
    payload: GDSessionCreate,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session_code = queries.create_gd_session(connection, payload.topic_id, payload.team_size)
    queries.join_gd_session(connection, session_code, current_user["id"])
    queries.reset_topic_refreshes(connection, current_user["id"])
    return {"session_code": session_code, "message": "GD session created. Share the session code with your team."}


@router.get("/sessions")
def list_gd_sessions(
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> list[dict]:
    return queries.list_gd_sessions(connection)


@router.get("/sessions/{session_code}")
def get_gd_session(
    session_code: str,
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    members = queries.get_gd_team_members(connection, session_code)
    session["members"] = members
    return session


@router.post("/sessions/{session_code}/join")
def join_gd(
    session_code: str,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session["status"] != "waiting":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GD already started")
    if queries.is_member_of_gd(connection, session_code, current_user["id"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Already joined")

    member_count = len(queries.get_gd_team_members(connection, session_code))
    if member_count >= session["team_size"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team is full")

    queries.join_gd_session(connection, session_code, current_user["id"])
    return {"message": "Joined GD session successfully"}


@router.post("/sessions/{session_code}/invite")
def invite_to_gd(
    session_code: str,
    payload: dict,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    """Invite users to a GD session (max 1 invitee, team_size max 2)."""
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session["status"] != "waiting":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GD already started")

    user_ids = payload.get("user_ids", [])
    if not user_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No users specified")
    if len(user_ids) > 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Can only invite 1 member")

    member_count = len(queries.get_gd_team_members(connection, session_code))
    if member_count >= session["team_size"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team is already full")

    invited = 0
    for uid in user_ids:
        if uid == current_user["id"]:
            continue
        if member_count + invited >= session["team_size"]:
            break
        queries.create_gd_invitation(connection, session_code, current_user["id"], uid)
        invited += 1
        # send email notification
        invited_user = queries.get_user_by_id(connection, uid)
        if invited_user:
            send_invitation_email(
                to_email=invited_user["email"],
                to_name=invited_user["name"],
                from_name=current_user["name"],
                session_code=session_code,
                topic=session["topic"],
            )

    return {"message": f"Invitation sent to {invited} user(s)", "invited_count": invited}


@router.get("/invitations")
def list_invitations(
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> list[dict]:
    """List pending invitations for the current user."""
    inv = queries.get_pending_invitations(connection, current_user["id"])
    # convert datetime objects to strings for JSON serialization
    result = []
    for i in inv:
        r = dict(i)
        if isinstance(r.get("created_at"), datetime):
            r["created_at"] = r["created_at"].isoformat()
        result.append(r)
    return result


@router.post("/invitations/{invitation_id}/accept")
def accept_invitation(
    invitation_id: int,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    """Accept a GD invitation and join the session."""
    success = queries.accept_invitation(connection, invitation_id, current_user["id"])
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot accept invitation")
    return {"message": "Joined the session"}


@router.post("/invitations/{invitation_id}/decline")
def decline_invitation(
    invitation_id: int,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    """Decline a GD invitation."""
    queries.decline_invitation(connection, invitation_id, current_user["id"])
    return {"message": "Invitation declined"}


@router.post("/sessions/{session_code}/start")
def start_gd(
    session_code: str,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if not queries.is_member_of_gd(connection, session_code, current_user["id"]):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this session")

    members = queries.get_gd_team_members(connection, session_code)
    if len(members) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Need at least 2 members to start")

    queries.update_gd_status(connection, session_code, "preparation")
    return {
        "message": "GD started! 4 minutes preparation time begins now.",
        "topic": session["topic"],
        "preparation_minutes": 4,
        "speaking_minutes": 16,
    }


@router.post("/sessions/{session_code}/submit")
def submit_transcript(
    session_code: str,
    payload: GDTranscriptSubmit,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session["status"] not in ("preparation", "speaking"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GD is not in progress")
    if not queries.is_member_of_gd(connection, session_code, current_user["id"]):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this session")

    result = evaluate_transcript(payload.transcript, topic=session.get("topic", ""))

    relevance_score = result.topic_relevance_score
    content_quality = result.content_quality_score
    accent_score = result.pronunciation_score
    overall = result.overall_score
    points = round(overall * 0.5, 2)

    queries.create_gd_evaluation(
        connection, session_code, current_user["id"],
        result.fluency_score, result.grammar_score, accent_score,
        relevance_score, content_quality, overall,
        payload.transcript, points,
    )
    return {
        "message": "Transcript evaluated",
        "overall_score": overall,
        "credential_points": points,
    }


@router.post("/sessions/{session_code}/finish")
def finish_gd(
    session_code: str,
    current_user: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    session = queries.get_gd_session(connection, session_code)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if current_user.get("role") != "admin" and not queries.is_member_of_gd(connection, session_code, current_user["id"]):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized to finish this session")
    if session.get("status") == "completed":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GD session is already completed")

    evaluations = queries.get_gd_evaluations(connection, session_code)
    if not evaluations:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No evaluations to rank")

    sorted_evals = sorted(evaluations, key=lambda x: x["overall_score"], reverse=True)
    for rank, ev in enumerate(sorted_evals, 1):
        queries.save_gd_leaderboard(connection, session_code, ev["user_id"], rank, ev["overall_score"], ev["credential_points"])
        queries.upsert_progress(connection, ev["user_id"], ev["overall_score"], 1, ev["credential_points"])

    queries.update_gd_status(connection, session_code, "completed")
    return {"message": "GD completed! Check the leaderboard.", "status": "completed"}


@router.get("/sessions/{session_code}/leaderboard")
def get_leaderboard(
    session_code: str,
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> list[dict]:
    return queries.get_gd_leaderboard(connection, session_code)


DEPARTMENTS = ["ALL", "IT", "AIDS", "CSE", "ECE", "EEE", "MECH", "CIVIL"]
YEARS = ["ALL", "1st Year", "2nd Year", "3rd Year", "4th Year"]


@router.get("/leaderboard/comprehensive")
def get_comprehensive_leaderboard(
    department: str = Query("ALL"),
    year: str = Query("ALL"),
    timeframe: str = Query("all"),
    _: dict = Depends(get_current_user),
    connection: MySQLConnection = Depends(get_db),
) -> dict:
    if department not in DEPARTMENTS:
        raise HTTPException(status_code=400, detail=f"Invalid department. Choose from {DEPARTMENTS}")
    if year not in YEARS:
        raise HTTPException(status_code=400, detail=f"Invalid year. Choose from {YEARS}")

    start_date = None
    end_date = None
    now = datetime.utcnow()
    if timeframe == "this_month":
        start_date = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        end_date = None
    elif timeframe == "past_month":
        first_of_this = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last_month_end = first_of_this - timedelta(seconds=1)
        last_month_start = last_month_end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start_date = last_month_start.isoformat()
        end_date = first_of_this.isoformat()

    rankings = queries.get_comprehensive_leaderboard(connection, department, year, start_date, end_date)
    stats = queries.get_leaderboard_stats(connection, department, year, start_date, end_date)
    achievers = queries.get_all_time_achievers(connection)

    # Add rank to rankings
    for i, r in enumerate(rankings, 1):
        r["rank"] = i
        for col in ("overall_score", "grammar", "fluency", "accent", "relevance", "content_quality", "total_credits"):
            r[col] = round(float(r[col]), 2)

    for i, a in enumerate(achievers, 1):
        a["rank"] = i
        a["total_credits"] = round(float(a["total_credits"]), 2)

    return {
        "departments": DEPARTMENTS,
        "years": YEARS,
        "stats": stats,
        "rankings": rankings,
        "all_time_achievers": achievers,
    }
