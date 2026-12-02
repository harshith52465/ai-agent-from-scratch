# AI Agent From Scratch

A small but production-minded AI agent, built without an agent framework so every moving part is visible: the tool-calling loop, a locked-down code sandbox, web search, persistent memory in PostgreSQL, API-key authentication, rate limiting, and a chat web UI. Python, FastAPI, PostgreSQL and Docker.

> **Status:** learning project, working locally. Not yet hardened for the public internet (see [Limitations](#limitations)).

## What it does

You send a message. The LLM decides whether to answer directly or call a tool. The backend runs the tool, feeds the result back, and repeats until the model gives a final answer.

| Tool | What it does |
|---|---|
| `web_search` | Searches the web through the Tavily API |
| `web_fetch` | Downloads a public page and returns its readable text |
| `run_python` | Runs model-written Python in a throwaway, locked-down Docker container |
| `calculate` | Safe arithmetic (parses the expression, never uses `eval`) |
| `get_current_time` | Current date and time |

## Architecture

```mermaid
flowchart LR
    B[Browser chat UI] -->|POST /chat + X-API-Key| A[FastAPI]
    A --> L[Agent loop]
    L <--> M[(LLM API)]
    L --> T[Tools]
    T --> S[Docker sandbox]
    T --> W[Web search / fetch]
    A <--> P[(PostgreSQL)]
```

- **Framework-free agent loop** (`agent.py`): ask the model, run the tools it requests, append the results, repeat. A step limit stops runaway loops.
- **Stateless backend:** conversations, tool calls, API keys and rate-limit counters all live in PostgreSQL, so any number of backend copies can serve any request.
- **Any OpenAI-compatible LLM endpoint** works (Groq, vLLM, OpenAI, and others). Pick a model that supports tool calling.

## Features

**Agent**
- Tool-calling loop with a step limit and tool errors fed back to the model
- Persistent conversation memory; old tool results (such as whole web pages) are shortened before being re-sent, while the full results stay in the database
- Audit log of every tool call: arguments, result, duration, error flag

**Security**
- API keys stored only as SHA-256 hashes, shown once at creation, revocable
- Per-key rate limiting stored in PostgreSQL, shared by all backend copies
- Conversation ownership: a key can only continue its own conversations
- Sandbox with no network, 256 MB memory, 0.5 CPU, 64 processes, read-only filesystem, non-root user, 10 second timeout
- `web_fetch` blocks private and internal addresses (SSRF protection) and re-checks every redirect
- Web content is labelled untrusted to the model (prompt-injection awareness)
- Chat UI never inserts model output as HTML, and is served with a strict Content-Security-Policy

**Operations**
- PostgreSQL connection pool with automatic recovery after a database restart
- `/health` (liveness) and `/ready` (readiness) endpoints
- Docker image and Docker Compose stack

## Project layout

```
.
├── agent.py            agent loop, tools, system prompt, terminal chat
├── main.py             FastAPI app: /chat, /health, /ready, auth, rate limits, serves the UI
├── db.py               PostgreSQL layer: schema, connection pool, keys, rate limits, messages
├── sandbox.py          run_python: locked-down throwaway Docker container
├── web_tools.py        web_search (Tavily) and web_fetch (SSRF-protected)
├── keys.py             create / list / revoke API keys
├── static/             chat UI (index.html, style.css, app.js)
├── Dockerfile
├── docker-compose.yaml
├── requirements.txt
├── .env.example
├── pool_demo.py        demo: one shared connection vs. the connection pool
└── test_sandbox.py     checks the sandbox limits directly, without an LLM
```

## Quick start (local)

Requirements: Python 3.12+, Docker, an LLM API key (any OpenAI-compatible provider), and optionally a [Tavily](https://tavily.com) key for web search.

```bash
git clone https://github.com/harshith52465/ai-agent-from-scratch.git
cd ai-agent-from-scratch

python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt

cp .env.example .env          # then fill in your keys and a database password

docker pull python:3.12-slim  # image used by the code sandbox
docker compose up -d db       # PostgreSQL (with pgvector)

python keys.py create dev     # prints an API key once; copy it
uvicorn main:app --reload
```

Open <http://127.0.0.1:8000/>, paste the API key into the panel, and start chatting.

Terminal chat (no web UI, no API key needed):

```bash
python agent.py
```

## Run everything in Docker

```bash
echo "DOCKER_GID=$(stat -c '%g' /var/run/docker.sock)" >> .env
docker compose up -d --build
curl -s http://127.0.0.1:8000/ready
```

> The Compose file mounts the Docker socket into the backend so the sandbox can start containers. **This is a development shortcut** (see [Limitations](#limitations)).

## Configuration

Set these in `.env` (see `.env.example`).

| Variable | Default | Purpose |
|---|---|---|
| `LLM_API_KEY` | required | Key for your LLM provider |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` | OpenAI-compatible endpoint |
| `LLM_MODEL` | `llama-3.3-70b-versatile` | Model name (must support tool calling) |
| `TAVILY_API_KEY` | empty | Enables `web_search` |
| `AGENT_NAME` | `Jarvis` | Name the agent uses for itself |
| `POSTGRES_PASSWORD` | required | Database password |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `127.0.0.1` / `5433` | Database address |
| `POSTGRES_USER` / `POSTGRES_DB` | `agent` / `agentdb` | Database user and name |
| `RATE_LIMIT_PER_MINUTE` | `20` | Requests per API key per minute |
| `DB_POOL_MIN` / `DB_POOL_MAX` / `DB_POOL_TIMEOUT` | `2` / `10` / `10` | Connection pool size and wait time |
| `DOCKER_GID` | none | Docker-in-Compose only: group that owns the Docker socket |

## API

| Endpoint | Auth | Description |
|---|---|---|
| `POST /chat` | `X-API-Key` | Send a message, get the agent's reply |
| `GET /health` | none | Liveness: is the process alive? |
| `GET /ready` | none | Readiness: can it reach the database? |
| `GET /docs` | none | Interactive API documentation |
| `GET /` | none | Chat UI |

```bash
curl -sS -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $AGENT_KEY" \
  -d '{"message": "What is 23 * 47 plus 100?"}'
# {"conversation_id": "...", "reply": "..."}
```

Pass the returned `conversation_id` in later requests to continue the conversation. Status codes: `401` missing or invalid key, `404` unknown conversation, `422` invalid message (1 to 4000 characters), `429` rate limit (with `Retry-After`), `503` database unavailable or busy.

## Managing API keys

```bash
python keys.py create NAME    # key is shown once; only its hash is stored
python keys.py list
python keys.py revoke NAME
```

## Limitations

This is a learning project. Know these before exposing it anywhere:

- **The sandbox needs Docker access.** In Compose, the backend mounts `/var/run/docker.sock`, which is effectively root on the host. Fine for local use; do not run it that way on a public server. Planned fix: a separate sandbox service with stronger isolation (gVisor or Firecracker).
- **No HTTPS.** API keys travel in plain text unless you put a TLS-terminating proxy in front.
- **Replies are not streamed.** The UI shows a loading indicator until the full answer is ready.
- **Conversation memory only.** There is no long-term memory across conversations yet.
- **`web_fetch` is not DNS-rebinding-proof.** It checks the address before connecting; production should add network-level egress rules too.
- **No per-key cost budget** beyond the per-minute rate limit.

## Roadmap

- [ ] Streaming responses with live tool progress
- [ ] Long-term memory (pgvector is already in the Compose image)
- [ ] Separate sandbox service
- [ ] Cloud deployment with HTTPS, CI/CD and monitoring

## License

MIT, see [LICENSE](LICENSE).
