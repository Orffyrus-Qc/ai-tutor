"""
Discord bridge for AI Tutor → TechCrafters (or any channel).
Finds channel by name if ID not set. Calls tutor-core (or n8n webhook).
"""

from __future__ import annotations

import logging
import os
import re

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

if not TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN is required")

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True

client = discord.Client(intents=intents)
resolved_channel_ids: set[str] = set()


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


async def _resolve_channels() -> None:
    """Resolve TechCrafters (or DISCORD_CHANNEL_NAME) across all guilds."""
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
        # list channels to help debugging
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
    # In TechCrafters: respond to all human messages (or prefix/mention still works)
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


@client.event
async def on_ready() -> None:
    log.info("Logged in as %s (id=%s)", client.user, client.user and client.user.id)
    await _resolve_channels()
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
async def on_message(message: discord.Message) -> None:
    if not _should_handle(message):
        return

    text = _clean_content(message)
    if not text:
        await message.reply(
            "Send a question (e.g. `explain loops` or `!tutor explain loops`)."
        )
        return

    async with message.channel.typing():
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
            url = N8N_WEBHOOK_URL if USE_N8N else TUTOR_CORE_URL
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as http:
                resp = await http.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json() if resp.content else {}
        except Exception as exc:  # noqa: BLE001
            log.exception("backend call failed")
            await message.reply(f"Tutor backend error: `{exc}`")
            return

        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            data = {"reply": str(data)}

        reply = (
            data.get("reply")
            or data.get("text")
            or data.get("output")
            or data.get("message")
            or ""
        ).strip()
        if not reply:
            reply = "Empty response from tutor. Check tutor-core logs."

        chunks = _chunk(reply, 1900)
        first = True
        for chunk in chunks:
            if first:
                await message.reply(chunk)
                first = False
            else:
                await message.channel.send(chunk)


def _chunk(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]


def main() -> None:
    client.run(TOKEN)


if __name__ == "__main__":
    main()
