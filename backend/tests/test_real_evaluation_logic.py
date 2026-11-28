import time
from unittest.mock import MagicMock

# Import helper functions from gd_ws
from backend.realtime.gd_ws import (
    _compute_scores_sync,
    _update_chat_signals,
    TeamState
)
from backend.api.gd_live import _compute_scores

def test_compute_scores_sync_uses_direct_ai_outputs():
    # Setup a mock evaluation output containing real relevance and quality
    mock_eval = MagicMock()
    mock_eval.overall_score = 88.5
    mock_eval.grammar_score = 90.0
    mock_eval.fluency_score = 85.0
    mock_eval.pronunciation_score = 80.0
    mock_eval.confidence_score = 95.0
    mock_eval.vocabulary_score = 82.0
    mock_eval.topic_relevance_score = 94.0
    mock_eval.content_quality_score = 87.0
    mock_eval.weaknesses = ["Vocabulary needs improvement"]
    mock_eval.recommendations = ["Read widely and learn new words daily"]

    scores = _compute_scores_sync(mock_eval)
    assert scores["overall"] == 88.5
    assert scores["relevance"] == 94.0
    assert scores["quality"] == 87.0
    assert scores["weaknesses"] == "Vocabulary needs improvement"
    assert scores["tips"] == "Read widely and learn new words daily"


def test_update_chat_signals_teamwork_and_leadership():
    members = [{"user_id": 1, "name": "Student A"}]
    ts = TeamState(team_number=1, topic="AI in Education", members=members)

    # 1. Test Agreement
    _update_chat_signals(ts, user_id=1, text="I absolutely agree with that point, it is very well said!")
    assert ts.agree_disagree_votes[1]["agree"] == 1
    assert ts.agree_disagree_votes[1]["disagree"] == 0

    # 2. Test Disagreement
    _update_chat_signals(ts, user_id=1, text="I differ on this. On the contrary, let's consider another view.")
    assert ts.agree_disagree_votes[1]["disagree"] == 1

    # 3. Test Question
    _update_chat_signals(ts, user_id=1, text="What do you think about this? Is it scalable?")
    assert ts.agree_disagree_votes[1]["questions"] == 1

    # 4. Test Leadership (Summarize / Guide)
    _update_chat_signals(ts, user_id=1, text="In conclusion, to sum up, we should focus on the main topic.")
    assert ts.relevant_points_count[1] == 2  # one for sum up/conclusion, one for guidance/focus
    assert ts.consensus_claimed_by == 1


def test_compute_scores_shared():
    # Verify api/gd_live.py _compute_scores also matches behavior
    mock_eval = MagicMock()
    mock_eval.overall_score = 79.0
    mock_eval.grammar_score = 80.0
    mock_eval.fluency_score = 78.0
    mock_eval.pronunciation_score = 75.0
    mock_eval.confidence_score = 80.0
    mock_eval.vocabulary_score = 77.0
    mock_eval.topic_relevance_score = 82.0
    mock_eval.content_quality_score = 80.0
    mock_eval.weaknesses = ["Grammar errors detected"]
    mock_eval.recommendations = ["Practice tenses"]

    scores = _compute_scores(mock_eval)
    assert scores["overall"] == 79.0
    assert scores["relevance"] == 82.0
    assert scores["quality"] == 80.0


def test_pick_score_preserves_zero_and_handles_none():
    from backend.realtime.gd_ws import _pick_score

    # 0.0 must not be replaced by a non-zero default
    assert _pick_score({"overall_score": 0.0}, {"overall_score": 50.0}, "overall_score", "overall_score") == 0.0
    # None in DB falls back to in-memory score
    assert _pick_score({"originality_score": None}, {"originality_score": 64.5}, "originality_score", "originality_score") == 64.5
    # Both None falls back to default (0.0)
    assert _pick_score(None, {}, "overall_score", "overall_score") == 0.0


def test_solo_submit_passes_session_topic(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.database import queries
    from backend.database.db import get_db
    from backend.main import app
    from backend.security import create_access_token

    captured = {}

    def fake_get_user_by_id(conn, uid):
        return {"id": uid, "name": "Student", "email": "s@example.com", "role": "student"}

    monkeypatch.setattr(queries, "get_user_by_id", fake_get_user_by_id)
    monkeypatch.setattr(
        queries,
        "get_solo_session",
        lambda conn, sid: {"id": sid, "user_id": 5, "topic": "Artificial Intelligence in Healthcare", "status": "speaking"},
    )
    monkeypatch.setattr(queries, "complete_solo_session", lambda *a, **kw: None)
    monkeypatch.setattr(queries, "get_progress", lambda conn, uid: None)
    monkeypatch.setattr(queries, "upsert_progress", lambda *a, **kw: None)
    monkeypatch.setattr(queries, "get_last_solo_session", lambda conn, uid: None)

    import backend.api.solo as solo_mod
    real_eval = solo_mod.evaluate_transcript

    def spy_eval(transcript, audio_path=None, topic="", **kwargs):
        captured["topic"] = topic
        return real_eval(transcript, audio_path=audio_path, topic=topic)

    monkeypatch.setattr(solo_mod, "evaluate_transcript", spy_eval)
    app.dependency_overrides[get_db] = lambda: iter([MagicMock()])
    try:
        client = TestClient(app)
        token = create_access_token({"sub": "5", "role": "student"})
        res = client.post(
            "/solo/submit",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "session_id": 12,
                "transcript": "Artificial intelligence assists healthcare diagnosis through clinical imaging and hospitals.",
            },
        )
        assert res.status_code == 200
        assert captured["topic"] == "Artificial Intelligence in Healthcare"
    finally:
        app.dependency_overrides.clear()


def test_finish_gd_requires_member_or_admin_and_prevents_double_finish(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.database import queries
    from backend.database.db import get_db
    from backend.main import app
    from backend.security import create_access_token

    monkeypatch.setattr(
        queries,
        "get_user_by_id",
        lambda conn, uid: {"id": uid, "name": "User", "email": "u@example.com", "role": "student"},
    )
    monkeypatch.setattr(
        queries,
        "get_gd_session",
        lambda conn, code: {"session_code": code, "status": "speaking"},
    )
    monkeypatch.setattr(queries, "is_member_of_gd", lambda conn, code, uid: False)

    app.dependency_overrides[get_db] = lambda: iter([MagicMock()])
    try:
        client = TestClient(app)
        token = create_access_token({"sub": "99", "role": "student"})
        res = client.post("/gd/sessions/ABC123/finish", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 403

        # Member attempting to finish an already-completed session gets 400
        monkeypatch.setattr(queries, "is_member_of_gd", lambda conn, code, uid: True)
        monkeypatch.setattr(
            queries,
            "get_gd_session",
            lambda conn, code: {"session_code": code, "status": "completed"},
        )
        res2 = client.post("/gd/sessions/ABC123/finish", headers={"Authorization": f"Bearer {token}"})
        assert res2.status_code == 400
    finally:
        app.dependency_overrides.clear()

