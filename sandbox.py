"""Sandbox: runs untrusted, model-written Python inside a locked-down Docker container.

The agent never executes the model's code itself. It hands the code to run_python(),
which starts a throwaway container, feeds the code in over stdin, collects the
output, and destroys the container.

One-time setup:   docker pull python:3.12-slim
"""
import subprocess
import uuid

IMAGE = "python:3.12-slim"
TIMEOUT_SECONDS = 10
MAX_OUTPUT_CHARS = 4000


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n...[truncated, {len(text) - MAX_OUTPUT_CHARS} more characters]"


def run_python(code: str) -> str:
    name = f"agent-sbx-{uuid.uuid4().hex[:12]}"  # unique name so we can kill it on timeout

    cmd = [
        "docker", "run",
        "--rm",                          # delete the container when it exits
        "-i",                            # keep stdin open: the code arrives through it
        "--name", name,
        "--network", "none",             # no internet, no access to your local network
        "--memory", "256m",              # hard memory cap (exceeding it kills the process)
        "--memory-swap", "256m",         # no extra swap beyond the cap
        "--cpus", "0.5",                 # at most half a CPU core
        "--pids-limit", "64",            # stops fork bombs
        "--read-only",                   # root filesystem cannot be modified
        "--tmpfs", "/tmp:rw,size=16m,noexec,nosuid",  # tiny scratch space in RAM
        "--cap-drop", "ALL",             # drop all Linux privileges
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",         # run as 'nobody', not root
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        IMAGE,
        "python", "-I", "-",             # -I isolated mode, '-' means read code from stdin
    ]

    try:
        proc = subprocess.run(
            cmd,
            input=code,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        # Killing the docker CLI is not enough: the container may keep running.
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        return f"Error: code did not finish within {TIMEOUT_SECONDS}s and was killed."
    except FileNotFoundError:
        return "Error: docker is not installed or not on PATH."

    parts = [f"exit_code: {proc.returncode}"]  # 0 = success, 137 usually = killed (e.g. out of memory)
    if proc.stdout:
        parts.append("stdout:\n" + _clip(proc.stdout))
    if proc.stderr:
        parts.append("stderr:\n" + _clip(proc.stderr))
    return "\n".join(parts)