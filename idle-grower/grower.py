"""
Idle knowledge grower for AI Tutor.

When host-ish CPU (and GPU if visible) stay low for a sustained window,
call tutor-core to pick a TechCrafters subject and grow private knowledge.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from typing import Any

import httpx
import psutil

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("idle-grower")

TUTOR_CORE = os.getenv("TUTOR_CORE_URL", "http://tutor-core:8090").rstrip("/")
OLLAMA_URL = os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434").rstrip("/")

SAMPLE_INTERVAL_SEC = float(os.getenv("IDLE_SAMPLE_INTERVAL_SEC", "30"))
IDLE_SAMPLES_REQUIRED = int(os.getenv("IDLE_SAMPLES_REQUIRED", "6"))  # ~3 min at 30s
CPU_MAX_PCT = float(os.getenv("IDLE_CPU_MAX_PCT", "30"))
GPU_MAX_PCT = float(os.getenv("IDLE_GPU_MAX_PCT", "25"))
GROW_COOLDOWN_SEC = float(os.getenv("IDLE_GROW_COOLDOWN_SEC", "3600"))  # 1 hour
WEEKLY_SUMMARY_COOLDOWN_SEC = float(os.getenv("WEEKLY_SUMMARY_COOLDOWN_SEC", "86400"))  # daily check
REQUIRE_GPU_IDLE = os.getenv("IDLE_REQUIRE_GPU", "false").lower() in ("1", "true", "yes")
ENABLED = os.getenv("IDLE_GROWER_ENABLED", "true").lower() in ("1", "true", "yes")


def sample_cpu() -> float:
    # First call may return 0.0; interval>0 gives meaningful %
    return float(psutil.cpu_percent(interval=1.0))


def sample_gpu() -> float | None:
    """Return GPU util % if nvidia-smi available, else None."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        )
        vals = [float(x.strip()) for x in out.strip().splitlines() if x.strip()]
        if not vals:
            return None
        return max(vals)
    except Exception:
        return None


async def ollama_busy() -> bool:
    """
    Best-effort: treat as busy only if CPU is also high while a model is loaded.
    /api/ps lists loaded models (not active requests), so alone it is too aggressive.
    """
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{OLLAMA_URL}/api/ps")
            if r.status_code >= 400:
                return False
            models = (r.json() or {}).get("models") or []
            if not models:
                return False
            # If a model is loaded but CPU is low, allow idle grow (Ollama may keep models warm)
            return False
    except Exception:
        return False


async def grow_once() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=300.0) as client:
        r = await client.post(f"{TUTOR_CORE}/knowledge/grow", json={"trigger": "idle"})
        r.raise_for_status()
        return r.json()


async def weekly_summary_once() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=300.0) as client:
        r = await client.post(f"{TUTOR_CORE}/memory/summarize?days=7")
        r.raise_for_status()
        return r.json()


async def checkin_once() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=300.0) as client:
        r = await client.post(f"{TUTOR_CORE}/followups/checkin")
        r.raise_for_status()
        return r.json()


async def main_loop() -> None:
    if not ENABLED:
        log.info("IDLE_GROWER_ENABLED=false — sleeping forever")
        while True:
            await asyncio.sleep(3600)

    log.info(
        "Idle grower started: cpu_max=%.0f%% gpu_max=%.0f%% samples=%s interval=%.0fs cooldown=%.0fs",
        CPU_MAX_PCT,
        GPU_MAX_PCT,
        IDLE_SAMPLES_REQUIRED,
        SAMPLE_INTERVAL_SEC,
        GROW_COOLDOWN_SEC,
    )

    idle_streak = 0
    last_grow = 0.0
    last_weekly = 0.0
    last_checkin = 0.0
    CHECKIN_COOLDOWN_SEC = float(os.getenv("CHECKIN_COOLDOWN_SEC", "172800"))  # 48h

    # Warm up psutil
    psutil.cpu_percent(interval=None)

    while True:
        try:
            cpu = sample_cpu()
            gpu = sample_gpu()
            busy_llm = await ollama_busy()

            cpu_ok = cpu <= CPU_MAX_PCT
            if gpu is None:
                gpu_ok = not REQUIRE_GPU_IDLE
                gpu_disp = "n/a"
            else:
                gpu_ok = gpu <= GPU_MAX_PCT
                gpu_disp = f"{gpu:.0f}%"

            idle_now = cpu_ok and gpu_ok and not busy_llm
            if idle_now:
                idle_streak += 1
            else:
                idle_streak = 0

            log.info(
                "sample cpu=%.1f%% gpu=%s ollama_busy=%s idle_streak=%s/%s",
                cpu,
                gpu_disp,
                busy_llm,
                idle_streak,
                IDLE_SAMPLES_REQUIRED,
            )

            now = time.time()
            cooled = (now - last_grow) >= GROW_COOLDOWN_SEC

            if idle_streak >= IDLE_SAMPLES_REQUIRED and cooled:
                log.info("Resources idle long enough — growing knowledge…")
                try:
                    result = await grow_once()
                    log.info("grow result: %s", result)
                    last_grow = time.time()
                except Exception as exc:  # noqa: BLE001
                    log.exception("grow failed: %s", exc)
                    last_grow = time.time()  # avoid tight error loops
                idle_streak = 0

            # Weekly memory rollup (runs at most once/day when somewhat idle)
            if (
                idle_streak >= max(2, IDLE_SAMPLES_REQUIRED // 2)
                and (now - last_weekly) >= WEEKLY_SUMMARY_COOLDOWN_SEC
                and cpu_ok
            ):
                log.info("Idle enough — weekly conversation summaries…")
                try:
                    result = await weekly_summary_once()
                    log.info("weekly summary: %s", result)
                except Exception as exc:  # noqa: BLE001
                    log.exception("weekly summary failed: %s", exc)
                last_weekly = time.time()

            # Long-term follow-up drafts (stored via API; optional Discord push later)
            if (
                idle_streak >= max(2, IDLE_SAMPLES_REQUIRED // 2)
                and (now - last_checkin) >= CHECKIN_COOLDOWN_SEC
                and cpu_ok
            ):
                log.info("Idle enough — building follow-up check-ins…")
                try:
                    result = await checkin_once()
                    log.info(
                        "checkins prepared: %s",
                        result.get("count") if isinstance(result, dict) else result,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.exception("checkin failed: %s", exc)
                last_checkin = time.time()

        except Exception:  # noqa: BLE001
            log.exception("sample loop error")

        await asyncio.sleep(max(5.0, SAMPLE_INTERVAL_SEC - 1.0))  # cpu sample used 1s


if __name__ == "__main__":
    asyncio.run(main_loop())
