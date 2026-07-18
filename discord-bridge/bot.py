"""
Discord bridge for AI Tutor.

Resilient by design:
- Typing indicator is optional (Discord 5xx must never abort a reply)
- All Discord sends retry with backoff
- Backend calls retry on transient failures
- Top-level handlers never crash the bot process
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

import discord
import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tutor-discord")

TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
CHANNEL_ID = os.environ.get("DISCORD_CHANNEL_ID", "").strip()
CHANNEL_NAME = os.environ.get("DISCORD_CHANNEL_NAME", "TechCrafters").strip()
MENTION_ONLY = os.environ.get("DISCORD_MENTION_ONLY", "false").lower() in (
    "1",
    "true",
    "yes",
)
PREFIX = os.environ.get("DISCORD_COMMAND_PREFIX", "!tutor").strip()
USE_N8N = os.environ.get("USE_N8N", "false").lower() in ("1", "true", "yes")
N8N_WEBHOOK_URL = os.environ.get(
    "N8N_WEBHOOK_URL", "http://n8n:5678/webhook/tutor-chat"
).strip()
TUTOR_CORE_URL = os.environ.get("TUTOR_CORE_URL", "http://tutor-core:8090/chat").strip()
REQUEST_TIMEOUT = float(os.environ.get("N8N_TIMEOUT_SEC", "300"))
SEND_RETRIES = int(os.environ.get("DISCORD_SEND_RETRIES", "4"))
BACKEND_RETRIES = int(os.environ.get("BACKEND_RETRIES", "3"))

if not TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN is required")

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True

client = discord.Client(intents=intents)
resolved_channel_ids: set[str] = set()


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _is_transient_discord_error(exc: BaseException) -> bool:
    if isinstance(exc, (discord.DiscordServerError, discord.GatewayNotFound)):
        return True
    if isinstance(exc, discord.HTTPException):
        # 429 rate limit, 5xx server errors
        return exc.status == 429 or exc.status >= 500
    if isinstance(exc, (asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    return False


async def _retry(
    label: str,
    fn,
    *,
    retries: int = 3,
    base_delay: float = 0.6,
) -> Any:
    """Run async fn with retries on transient failures."""
    last: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            return await fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt >= retries or not _is_transient_discord_error(exc):
                # Also retry httpx network blips for backend
                if not (
                    isinstance(exc, (httpx.TransportError, httpx.TimeoutException))
                    and attempt < retries
                ):
                    if not _is_transient_discord_error(exc) and not isinstance(
                        exc, (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError)
                    ):
                        raise
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                        raise
            delay = base_delay * (2 ** (attempt - 1))
            log.warning(
                "%s failed attempt %s/%s: %s — retry in %.1fs",
                label,
                attempt,
                retries,
                exc,
                delay,
            )
            await asyncio.sleep(delay)
    assert last is not None
    raise last


async def _safe_typing(channel: discord.abc.Messageable) -> None:
    try:
        await channel.typing()
    except Exception as exc:  # noqa: BLE001
        log.warning("typing ignored: %s", exc)


async def _safe_send(
    message: discord.Message,
    content: str,
    *,
    prefer_reply: bool = True,
) -> None:
    """Send a message with retries; fall back reply → channel.send."""

    async def _reply():
        return await message.reply(content)

    async def _channel_send():
        return await message.channel.send(content)

    if prefer_reply:
        try:
            await _retry("discord.reply", _reply, retries=SEND_RETRIES)
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("reply failed, falling back to channel.send: %s", exc)

    await _retry("discord.channel.send", _channel_send, retries=SEND_RETRIES)


async def _call_backend(payload: dict[str, Any]) -> dict[str, Any]:
    url = N8N_WEBHOOK_URL if USE_N8N else TUTOR_CORE_URL

    async def _post():
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as http:
            resp = await http.post(url, json=payload)
            # retry 502/503/504
            if resp.status_code in (502, 503, 504):
                resp.raise_for_status()
            if resp.status_code >= 400:
                # non-retryable client errors still raise
                resp.raise_for_status()
            return resp.json() if resp.content else {}

    data = await _retry("backend", _post, retries=BACKEND_RETRIES, base_delay=1.0)
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        return {"reply": str(data)}
    return data


async def _resolve_channels() -> None:
    resolved_channel_ids.clear()
    if CHANNEL_ID:
        resolved_channel_ids.add(str(CHANNEL_ID))
        log.info("Using fixed channel id %s", CHANNEL_ID)
        return

    target = _normalize_name(CHANNEL_NAME or "techcrafters")
    for guild in client.guilds:
        for ch in guild.text_channels:
            if _normalize_name(ch.name) == target or target in _normalize_name(ch.name):
                resolved_channel_ids.add(str(ch.id))
                log.info(
                    "Matched channel #%s (%s) in guild %s",
                    ch.name,
                    ch.id,
                    guild.name,
                )
    if not resolved_channel_ids:
        log.warning(
            "No channel matched name '%s'. Bot will ignore all channels until fixed. "
            "Guilds: %s",
            CHANNEL_NAME,
            [g.name for g in client.guilds],
        )
        for guild in client.guilds:
            names = [c.name for c in guild.text_channels]
            log.info("Guild %s channels: %s", guild.name, names)


def _should_handle(message: discord.Message) -> bool:
    if message.author.bot:
        return False
    if resolved_channel_ids and str(message.channel.id) not in resolved_channel_ids:
        return False

    content = message.content or ""
    mentioned = client.user is not None and client.user.mentioned_in(message)
    has_prefix = bool(PREFIX) and content.startswith(PREFIX)

    if MENTION_ONLY:
        return mentioned or has_prefix
    return True


def _clean_content(message: discord.Message) -> str:
    content = message.content or ""
    if client.user:
        content = content.replace(f"<@{client.user.id}>", " ").replace(
            f"<@!{client.user.id}>", " "
        )
    if PREFIX and content.startswith(PREFIX):
        content = content[len(PREFIX) :]
    return content.strip()


def _chunk(text: str, size: int = 1900) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]


@client.event
async def on_ready() -> None:
    log.info("Logged in as %s (id=%s)", client.user, client.user and client.user.id)
    try:
        await _resolve_channels()
    except Exception:  # noqa: BLE001
        log.exception("channel resolve failed (will retry on guild events)")
    backend = N8N_WEBHOOK_URL if USE_N8N else TUTOR_CORE_URL
    log.info("Backend: %s (use_n8n=%s)", backend, USE_N8N)
    log.info(
        "Channel filter ids=%s name=%s mention_only=%s prefix=%s",
        resolved_channel_ids or "(any if empty)",
        CHANNEL_NAME,
        MENTION_ONLY,
        PREFIX,
    )


@client.event
async def on_guild_join(guild: discord.Guild) -> None:
    log.info("Joined guild %s — re-resolving channels", guild.name)
    try:
        await _resolve_channels()
    except Exception:  # noqa: BLE001
        log.exception("channel resolve after guild_join failed")


@client.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel) -> None:
    try:
        await _resolve_channels()
    except Exception:  # noqa: BLE001
        log.exception("channel resolve after channel_create failed")


@client.event
async def on_error(event_method: str, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
    # Prevent unhandled event exceptions from being silent / scary
    log.exception("Unhandled error in event %s", event_method)


@client.event
async def on_message(message: discord.Message) -> None:
    # Outer shield: nothing in here should crash the client loop
    try:
        await _handle_message(message)
    except Exception:  # noqa: BLE001
        log.exception("on_message failed (swallowed to keep bot alive)")
        try:
            await _safe_send(
                message,
                "Sorry — I hit a temporary error. Please try again in a moment.",
                prefer_reply=True,
            )
        except Exception:  # noqa: BLE001
            log.exception("could not send fallback error message")


async def _handle_message(message: discord.Message) -> None:
    if not _should_handle(message):
        return

    text = _clean_content(message)
    if not text:
        await _safe_send(
            message,
            "Send a question (e.g. `explain loops` or `!tutor explain loops`).",
        )
        return

    await _safe_typing(message.channel)

    payload = {
        "platform": "discord",
        "user_id": str(message.author.id),
        "username": str(message.author.display_name),
        "channel_id": str(message.channel.id),
        "message_id": str(message.id),
        "message": text,
        "session_id": str(message.channel.id),
        "attachments": [
            {"url": a.url, "filename": a.filename, "content_type": a.content_type}
            for a in message.attachments
        ],
    }

    try:
        data = await _call_backend(payload)
    except Exception as exc:  # noqa: BLE001
        log.exception("backend call failed")
        await _safe_send(
            message,
            f"Tutor backend is temporarily unavailable. Please try again. (`{type(exc).__name__}`)",
        )
        return

    reply = (
        data.get("reply")
        or data.get("text")
        or data.get("output")
        or data.get("message")
        or ""
    ).strip()
    if not reply:
        reply = "I got an empty response. Please try again."

    for i, chunk in enumerate(_chunk(reply, 1900)):
        await _safe_send(message, chunk, prefer_reply=(i == 0))


def main() -> None:
    # reconnect=True is default; keep process alive across gateway hiccups
    client.run(TOKEN, reconnect=True, log_handler=None)


if __name__ == "__main__":
    main()
