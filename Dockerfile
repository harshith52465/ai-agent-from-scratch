# Image for the agent backend (FastAPI + agent loop + sandbox client)
FROM python:3.12-slim

# No .pyc files, and print logs immediately instead of buffering them
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Docker CLI only (not the engine). The sandbox tool runs `docker run ...`,
# and this binary talks to the host's Docker daemon through the mounted socket.
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

# Dependencies first: this layer is cached, so rebuilds are fast unless
# requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code last, because it changes most often.
COPY main.py agent.py db.py sandbox.py web_tools.py ./

# Never run as root inside the container.
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

# 0.0.0.0 = listen on all interfaces INSIDE the container, so Docker can forward
# traffic to it. Who can reach it from outside is decided by compose (ports:).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]