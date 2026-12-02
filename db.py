"""Database layer: everything that touches PostgreSQL lives in this file.

Tables:
  api_keys      - who may call the API (only a HASH of each key is stored)
  conversations - one row per chat session, owned by an API key
  messages      - every user / assistant / tool message, in order
  tool_runs     - an audit log of every tool call (what, with which args, result, time)
  rate_limits   - request counters per API key per minute (shared by all backend copies)
"""
import atexit
import hashlib
import os
import random
import secrets

import psycopg
from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

load_dotenv(override=True)

# A POOL of connections instead of one shared connection.
# Many requests can talk to PostgreSQL at the same time, and connections are reused
# instead of being opened and closed for every request (opening one is slow).
#
# CAPACITY RULE: (number of backend copies) x DB_POOL_MAX must stay below PostgreSQL's
# max_connections (100 by default), or the database will start refusing connections.
pool = ConnectionPool(
    conninfo=make_conninfo(
        host=os.getenv("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.getenv("POSTGRES_PORT", "5433")),
        user=os.getenv("POSTGRES_USER", "agent"),
        password=os.getenv("POSTGRES_PASSWORD"),
        dbname=os.getenv("POSTGRES_DB", "agentdb"),
    ),
    min_size=int(os.getenv("DB_POOL_MIN", "2")),
    max_size=int(os.getenv("DB_POOL_MAX", "10")),
    timeout=float(os.getenv("DB_POOL_TIMEOUT", "10")),  # seconds a request waits for a free connection
    kwargs={"autocommit": True},                          # every statement is saved immediately
    check=ConnectionPool.check_connection,                # test a connection before handing it out, so a
                                                          # restarted database is recovered from automatically
    open=False,
)
pool.open(wait=True, timeout=30)
atexit.register(pool.close)


# Small helpers. IMPORTANT: a connection is borrowed only for the duration of ONE
# statement and returned right away. Never hold one while calling the LLM (that takes
# seconds), or a few slow requests would use up the whole pool.
def _execute(sql: str, params=None) -> int:
    with pool.connection() as conn:
        return conn.execute(sql, params).rowcount


def _fetchone(sql: str, params=None):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchone()


def _fetchall(sql: str, params=None):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    id         BIGSERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    key_hash   TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS conversations (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Added later: which API key owns the conversation (NULL = created from the terminal).
-- IF NOT EXISTS makes this safe on a database that already has data.
ALTER TABLE conversations
    ADD COLUMN IF NOT EXISTS api_key_id BIGINT REFERENCES api_keys(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS messages (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,
    message         JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages (conversation_id, id);

CREATE TABLE IF NOT EXISTS tool_runs (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    tool_name       TEXT NOT NULL,
    arguments       JSONB NOT NULL,
    result          TEXT,
    is_error        BOOLEAN NOT NULL DEFAULT FALSE,
    duration_ms     INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rate_limits (
    api_key_id   BIGINT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    window_start TIMESTAMPTZ NOT NULL,
    count        INTEGER NOT NULL,
    PRIMARY KEY (api_key_id, window_start)
);
"""


def init_db() -> None:
    """Create the tables if they don't exist yet (safe to run every start)."""
    _execute(SCHEMA)


def ping() -> bool:
    """Used by the readiness check: can we reach the database right now?"""
    return _fetchone("SELECT 1")[0] == 1


# ------------------------------------------------------------------ API keys
def _hash(raw_key: str) -> str:
    # SHA-256 is fine here because API keys are long random strings.
    # (Human-chosen passwords need a slow hash such as bcrypt or argon2 instead.)
    return hashlib.sha256(raw_key.encode()).hexdigest()


def create_api_key(name: str) -> str:
    """Returns the raw key ONCE. Only its hash is stored, so it cannot be shown again."""
    raw = "agk_" + secrets.token_urlsafe(32)
    _execute("INSERT INTO api_keys (name, key_hash) VALUES (%s, %s)", (name, _hash(raw)))
    return raw


def find_api_key(raw_key: str) -> int | None:
    row = _fetchone(
        "SELECT id FROM api_keys WHERE key_hash = %s AND revoked_at IS NULL",
        (_hash(raw_key),),
    )
    return row[0] if row else None


def revoke_api_key(name: str) -> bool:
    return _execute(
        "UPDATE api_keys SET revoked_at = now() WHERE name = %s AND revoked_at IS NULL",
        (name,),
    ) > 0


def list_api_keys() -> list[tuple]:
    return _fetchall("SELECT id, name, created_at, revoked_at FROM api_keys ORDER BY id")


# -------------------------------------------------------------- rate limiting
def check_rate_limit(api_key_id: int, limit_per_minute: int) -> tuple[bool, int]:
    """Count this request in the current minute. Returns (allowed, seconds_until_reset).

    The counter lives in PostgreSQL, not in Python memory, so ALL copies of the
    backend share it. A counter in process memory would give every copy its own
    limit and break as soon as you scale out.
    """
    count, retry_after = _fetchone(
        """INSERT INTO rate_limits (api_key_id, window_start, count)
           VALUES (%s, date_trunc('minute', now()), 1)
           ON CONFLICT (api_key_id, window_start)
           DO UPDATE SET count = rate_limits.count + 1
           RETURNING count, (60 - floor(extract(second from now())))::int""",
        (api_key_id,),
    )
    if random.random() < 0.01:  # occasional cleanup of old windows
        _execute("DELETE FROM rate_limits WHERE window_start < now() - interval '1 hour'")
    return count <= limit_per_minute, retry_after


# ------------------------------------------------------------- conversations
def new_conversation(api_key_id: int | None = None) -> str:
    row = _fetchone(
        "INSERT INTO conversations (api_key_id) VALUES (%s) RETURNING id", (api_key_id,)
    )
    return str(row[0])


def conversation_exists(conversation_id: str, api_key_id: int | None = None) -> bool:
    """With api_key_id, the conversation must also BELONG to that key.
    Without it (terminal use), any existing conversation matches."""
    try:
        if api_key_id is None:
            row = _fetchone("SELECT 1 FROM conversations WHERE id = %s", (conversation_id,))
        else:
            row = _fetchone(
                "SELECT 1 FROM conversations WHERE id = %s AND api_key_id = %s",
                (conversation_id, api_key_id),
            )
    except psycopg.errors.InvalidTextRepresentation:  # not a valid UUID
        return False
    return row is not None


def load_messages(conversation_id: str) -> list[dict]:
    """Return the saved messages exactly as the LLM API expects them."""
    rows = _fetchall(
        "SELECT message FROM messages WHERE conversation_id = %s ORDER BY id",
        (conversation_id,),
    )
    return [r[0] for r in rows]  # psycopg turns JSONB back into Python dicts


def save_message(conversation_id: str, message: dict) -> None:
    _execute(
        "INSERT INTO messages (conversation_id, role, message) VALUES (%s, %s, %s)",
        (conversation_id, message["role"], Jsonb(message)),
    )


def log_tool_run(
    conversation_id: str,
    tool_name: str,
    arguments: dict,
    result: str,
    is_error: bool,
    duration_ms: int,
) -> None:
    _execute(
        """INSERT INTO tool_runs
           (conversation_id, tool_name, arguments, result, is_error, duration_ms)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (conversation_id, tool_name, Jsonb(arguments), result, is_error, duration_ms),
    )