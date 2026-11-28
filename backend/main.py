from contextlib import asynccontextmanager
import logging
import sys
import threading

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from backend.api import auth, gd, gd_live, interviews, progress, questions, reports, solo
from backend.realtime import gd_ws
from backend.config import get_settings

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("speaksense")

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        from backend.database.db import get_connection, _return
        conn = get_connection()
        _return(conn)
        logger.info("DB connection pool warmed at startup")
    except Exception as exc:
        logger.warning("DB pool warm-up skipped: %s", exc)

    def _prewarm_ai():
        try:
            from backend.ai.topic_relevance import _get_sentence_model
            _get_sentence_model()
            logger.info("AI sentence-transformers model pre-warmed and ready.")
        except Exception as exc:
            logger.warning("AI model pre-warm skipped: %s", exc)

    threading.Thread(target=_prewarm_ai, daemon=True).start()
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)


class IPFilterMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/health" or request.method == "OPTIONS":
            return await call_next(request)

        if settings.network_restriction_enabled.strip().lower() != "true":
            return await call_next(request)

        allowed = settings.allowed_ips.strip()
        if allowed:
            forwarded = request.headers.get("x-forwarded-for", "")
            client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "")

            local_ips = {"127.0.0.1", "::1", "localhost", ""}
            allowed_list = {ip.strip() for ip in allowed.split(",") if ip.strip()}
            allowed_list |= local_ips

            if client_ip not in allowed_list:
                logger.warning("Blocked request from IP: %s", client_ip)
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Access restricted to college network. Please connect via college WiFi."}
                )
        return await call_next(request)


if settings.network_restriction_enabled.strip().lower() == "true":
    app.add_middleware(IPFilterMiddleware)

app.add_middleware(
    CORSMiddleware,
    # Explicit localhost origins for development (host PC access)
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    # Regex allows any LAN/production HTTP/HTTPS origin (covers 10.x.x.x, 192.168.x.x etc.)
    allow_origin_regex=r"https?://.*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


# Raw ASGI middleware for Private Network Access (PNA) — must be added LAST so it
# wraps outermost around CORSMiddleware. CORSMiddleware is a raw ASGI handler that
# short-circuits OPTIONS without calling call_next, so BaseHTTPMiddleware cannot
# intercept its response. This raw ASGI wrapper intercepts send() directly.
class _PNAMiddleware:
    """Inject Access-Control-Allow-Private-Network header on HTTP responses for browser PNA compatibility."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_pna(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"access-control-allow-private-network", b"true"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_pna)


app.add_middleware(_PNAMiddleware)



@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled error on %s %s: %s %s", request.method, request.url.path, type(exc).__name__, exc)
    origin = request.headers.get("origin", "")
    headers = {}
    if origin:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Access-Control-Allow-Methods"] = "*"
        headers["Access-Control-Allow-Headers"] = "*"
    return JSONResponse(
        status_code=500,
        content={"detail": f"Database or Server error: {exc}"},
        headers=headers,
    )


@app.get("/", tags=["System"])
def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["System"])
def health_check() -> dict:
    return {"status": "ok", "service": settings.app_name}


@app.get("/health/database", tags=["System"])
def health_database() -> dict:
    try:
        from backend.database.db import get_connection, _return
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        cursor.close()
        _return(conn)
        return {"status": "connected", "database": "mysql"}
    except Exception as exc:
        logger.error("Database health check failed: %s", exc)
        return JSONResponse(status_code=503, content={"status": "disconnected", "database": "mysql", "error": str(exc)})


app.include_router(auth.router)
app.include_router(questions.router)
app.include_router(interviews.router)
app.include_router(progress.router)
app.include_router(reports.router)
app.include_router(gd.router)
app.include_router(gd_live.router)
app.include_router(solo.router)
app.include_router(gd_ws.router)
