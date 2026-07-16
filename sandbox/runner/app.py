"""
Code sandbox runner for the AI Tutor.

- Spawns one-shot Docker containers for student/AI code
- Resource limits + timeout
- Network enabled when SANDBOX_NETWORK_ENABLED=true (AI may use internet)
- Files isolated under /runs/<job_id> (host: W:\\ai-tutor\\sandbox\\runs)
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Literal

import docker
from docker.errors import ContainerError, ImageNotFound, APIError
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="AI Tutor Sandbox", version="1.0.0")

RUNS_PATH = Path(os.getenv("RUNS_PATH", "/runs"))
RUNS_HOST_PATH = os.getenv("RUNS_HOST_PATH", "W:/ai-tutor/sandbox/runs")
TIMEOUT_SEC = int(os.getenv("SANDBOX_TIMEOUT_SEC", "30"))
MEMORY_MB = int(os.getenv("SANDBOX_MEMORY_MB", "512"))
CPUS = float(os.getenv("SANDBOX_CPUS", "1"))
NETWORK_ENABLED = os.getenv("SANDBOX_NETWORK_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)

IMAGES: dict[str, dict[str, Any]] = {
    "python": {
        "image": "python:3.12-slim",
        "filename": "main.py",
        "command": ["python", "/work/main.py"],
    },
    "javascript": {
        "image": "node:20-slim",
        "filename": "main.js",
        "command": ["node", "/work/main.js"],
    },
    "js": {
        "image": "node:20-slim",
        "filename": "main.js",
        "command": ["node", "/work/main.js"],
    },
}


class ExecuteRequest(BaseModel):
    language: Literal["python", "javascript", "js"] = "python"
    code: str = Field(..., min_length=1, max_length=200_000)
    stdin: str | None = None
    timeout_sec: int | None = Field(default=None, ge=1, le=120)


class ExecuteResponse(BaseModel):
    ok: bool
    job_id: str
    language: str
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    network_enabled: bool
    error: str | None = None


def _client() -> docker.DockerClient:
    return docker.from_env()


@app.get("/health")
def health() -> dict[str, Any]:
    try:
        client = _client()
        client.ping()
        docker_ok = True
    except Exception as exc:  # noqa: BLE001
        docker_ok = False
        return {
            "status": "degraded",
            "docker": False,
            "error": str(exc),
            "network_enabled": NETWORK_ENABLED,
        }
    return {
        "status": "ok",
        "docker": docker_ok,
        "network_enabled": NETWORK_ENABLED,
        "timeout_sec": TIMEOUT_SEC,
        "memory_mb": MEMORY_MB,
        "languages": list(IMAGES.keys()),
    }


@app.post("/execute", response_model=ExecuteResponse)
def execute(req: ExecuteRequest) -> ExecuteResponse:
    lang = req.language
    if lang not in IMAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {lang}")

    meta = IMAGES[lang]
    job_id = uuid.uuid4().hex
    work_dir = RUNS_PATH / job_id
    work_dir.mkdir(parents=True, exist_ok=True)

    code_path = work_dir / meta["filename"]
    code_path.write_text(req.code, encoding="utf-8")

    if req.stdin is not None:
        (work_dir / "stdin.txt").write_text(req.stdin, encoding="utf-8")

    timeout = req.timeout_sec or TIMEOUT_SEC
    host_mount = f"{RUNS_HOST_PATH}/{job_id}".replace("\\", "/")

    network_mode = "bridge" if NETWORK_ENABLED else "none"
    mem_limit = f"{MEMORY_MB}m"
    nano_cpus = int(CPUS * 1e9)

    stdout = ""
    stderr = ""
    exit_code: int | None = None
    timed_out = False
    error: str | None = None
    ok = False

    client = _client()
    image = meta["image"]

    try:
        try:
            client.images.get(image)
        except ImageNotFound:
            client.images.pull(image)

        container = client.containers.run(
            image=image,
            command=meta["command"],
            volumes={host_mount: {"bind": "/work", "mode": "rw"}},
            working_dir="/work",
            network_mode=network_mode,
            mem_limit=mem_limit,
            nano_cpus=nano_cpus,
            pids_limit=256,
            detach=True,
            stdout=True,
            stderr=True,
            # Isolated container: not privileged; no docker socket mount
            privileged=False,
            environment={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
        )

        try:
            result = container.wait(timeout=timeout)
            exit_code = int(result.get("StatusCode", 1))
            logs = container.logs(stdout=True, stderr=True)
            # docker combines streams; split best-effort
            text = logs.decode("utf-8", errors="replace")
            stdout = text
            stderr = ""
            ok = exit_code == 0
        except Exception as wait_exc:  # noqa: BLE001
            # timeout or wait failure
            timed_out = "timeout" in str(wait_exc).lower() or "Read timed out" in str(
                wait_exc
            )
            error = f"wait_failed: {wait_exc}"
            try:
                container.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                logs = container.logs(stdout=True, stderr=True)
                stdout = logs.decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
            exit_code = 124 if timed_out else 1
            ok = False
        finally:
            try:
                container.remove(force=True)
            except Exception:  # noqa: BLE001
                pass

    except ContainerError as exc:
        exit_code = exc.exit_status
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
        error = "container_error"
        ok = False
    except APIError as exc:
        error = f"docker_api: {exc.explanation or exc}"
        exit_code = 1
        ok = False
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
        exit_code = 1
        ok = False
    finally:
        # cleanup job files
        try:
            shutil.rmtree(work_dir, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass

    # cap output size for n8n
    def _clip(s: str, n: int = 32_000) -> str:
        if len(s) <= n:
            return s
        return s[:n] + "\n...[truncated]..."

    return ExecuteResponse(
        ok=ok,
        job_id=job_id,
        language=lang,
        exit_code=exit_code,
        stdout=_clip(stdout),
        stderr=_clip(stderr),
        timed_out=timed_out,
        network_enabled=NETWORK_ENABLED,
        error=error,
    )
