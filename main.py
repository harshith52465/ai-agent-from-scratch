"""FastAPI web layer: exposes the agent over HTTP, behind API-key auth and rate limits.

Run:   uvicorn main:app --reload
Docs:  http://127.0.0.1:8000/docs   (use the Authorize button to enter your API key)
"""
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Security
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from psycopg_pool import PoolTimeout

from agent import run_agent
from db import (
    check_rate_limit,
    conversation_exists,
    find_api_key,
    init_db,
    new_conversation,
    ping,
)

RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()  # runs once when the server starts: creates tables if missing
    yield


app = FastAPI(title="AI Agent", lifespan=lifespan)

# Inside a container the hostname is the container ID, so this header shows
# WHICH copy of the backend served a request.
HOSTNAME = socket.gethostname()


# Content-Security-Policy for the chat page: the browser may only load scripts, styles
# and connections from THIS server, and the page may not be embedded in other sites.
# (Applied only to the UI, because the /docs page needs scripts from a CDN.)
UI_CSP = "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"


@app.middleware("http")
async def add_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = HOSTNAME
    response.headers["X-Content-Type-Options"] = "nosniff"
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Content-Security-Policy"] = UI_CSP
    return response


# ------------------------------------------------------------------ frontend
# The chat page is served by the same server as the API. Same origin means the browser
# needs no CORS configuration. (A frontend on another address would need CORS.)
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


# ---------------------------------------------------------------- security
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(key: str | None = Security(api_key_header)) -> int:
    """Authentication (who are you?) and rate limiting (how often?) for every call."""
    if not key:
        raise HTTPException(status_code=401, detail="missing API key (send X-API-Key header)")
    key_id = find_api_key(key)
    if key_id is None:
        raise HTTPException(status_code=401, detail="invalid or revoked API key")

    allowed, retry_after = check_rate_limit(key_id, RATE_LIMIT_PER_MINUTE)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"rate limit exceeded ({RATE_LIMIT_PER_MINUTE} requests per minute)",
            headers={"Retry-After": str(retry_after)},
        )
    return key_id


# Request/response shapes. FastAPI validates incoming JSON against these
# and returns a clear 422 error if something is missing or the wrong type.
class ChatRequest(BaseModel):
    # max_length stops someone sending a huge message that costs a lot of tokens
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None  # omit it to start a new conversation


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str


@app.get("/health")
def health():
    # LIVENESS: "is the process alive?" Does not touch the database, so a database
    # outage doesn't make an orchestrator restart healthy backend containers.
    # Public on purpose: load balancers and Kubernetes call this without a key.
    return {"status": "ok"}


@app.get("/ready")
def ready():
    # READINESS: "can this copy serve traffic right now?" A load balancer stops
    # sending requests to a copy that fails this, without killing it.
    try:
        ping()
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.exception_handler(PoolTimeout)
async def pool_exhausted(request, exc):
    # Every database connection stayed busy longer than DB_POOL_TIMEOUT.
    return JSONResponse(
        status_code=503,
        content={"detail": "server busy, please retry shortly"},
        headers={"Retry-After": "2"},
    )


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest, key_id: int = Depends(require_api_key)):
    if req.conversation_id:
        # Only the key that created a conversation may continue it. We answer 404
        # (not 403) so nobody can probe which conversation IDs exist.
        if not conversation_exists(req.conversation_id, key_id):
            raise HTTPException(status_code=404, detail="conversation not found")
        cid = req.conversation_id
    else:
        cid = new_conversation(key_id)

    reply = run_agent(cid, req.message)  # the same agent loop as before
    return ChatResponse(conversation_id=cid, reply=reply)