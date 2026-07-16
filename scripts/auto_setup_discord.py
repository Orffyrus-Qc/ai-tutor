"""
Automate Discord bot creation using an existing Discord desktop session (CDP),
then write .env and start the tutor discord-bridge.

Requires Discord desktop. Will restart Discord once with --remote-debugging-port.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

AI_TUTOR = Path(r"W:\ai-tutor")
ENV_PATH = AI_TUTOR / ".env"
DEBUG_PORT = 9222
APP_NAME = "AI Tutor TechCrafters"
CHANNEL_NAME = "TechCrafters"
BOT_PERMS = 274877975552  # ViewChannel+Send+Embed+Attach+ReadHistory-ish set


def api(method: str, path: str, token: str, body: dict | None = None) -> dict | list:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"https://discord.com/api/v10{path}",
        data=data,
        method=method,
        headers={
            "Authorization": token,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AITutorSetup/1.0",
            "X-Debug-Options": "bugReporterEnabled",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        err = e.read().decode(errors="replace")
        raise RuntimeError(f"Discord API {method} {path} -> {e.code}: {err}") from e


def find_discord_exe() -> Path:
    base = Path(os.environ["LOCALAPPDATA"]) / "Discord"
    apps = sorted(base.glob("app-*/Discord.exe"), reverse=True)
    if not apps:
        raise RuntimeError("Discord.exe not found under %LOCALAPPDATA%\\Discord")
    return apps[0]


def restart_discord_with_cdp() -> None:
    print("Stopping Discord...")
    subprocess.run(
        ["taskkill", "/F", "/IM", "Discord.exe", "/T"],
        capture_output=True,
        text=True,
    )
    time.sleep(2)
    exe = find_discord_exe()
    print(f"Starting Discord with CDP on {DEBUG_PORT}: {exe}")
    # Launch via Discord's Update.exe when available so it behaves normally
    update = Path(os.environ["LOCALAPPDATA"]) / "Discord" / "Update.exe"
    if update.exists():
        subprocess.Popen(
            [
                str(update),
                "--processStart",
                "Discord.exe",
                "--process-start-args",
                f"--remote-debugging-port={DEBUG_PORT}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.Popen(
            [str(exe), f"--remote-debugging-port={DEBUG_PORT}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # Wait for CDP
    for i in range(60):
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{DEBUG_PORT}/json/version", timeout=2
            ) as r:
                print("CDP ready:", r.read()[:80])
                return
        except Exception:
            time.sleep(1)
    raise RuntimeError("Discord CDP port never became ready")


TOKEN_JS_CANDIDATES = [
    # classic webpack token helpers
    """(() => {
      try {
        const m = webpackChunkdiscord_app;
        let token = null;
        m.push([[Symbol()], {}, (e) => {
          for (const k of Object.keys(e.c)) {
            const mod = e.c[k]?.exports;
            const t = mod?.default?.getToken?.() || mod?.getToken?.();
            if (t) { token = t; break; }
          }
        }]);
        return token;
      } catch (e) { return null; }
    })()""",
    """(() => {
      try {
        let token = null;
        webpackChunkdiscord_app.push([
          [Math.random()],
          {},
          (req) => {
            for (const id in req.c) {
              const m = req.c[id]?.exports;
              if (!m) continue;
              if (m.default?.getToken) { token = m.default.getToken(); break; }
              if (m.getToken) { token = m.getToken(); break; }
            }
          },
        ]);
        return token;
      } catch (e) { return String(e); }
    })()""",
    # iframe localStorage (sometimes)
    """(() => localStorage.getItem('token') || sessionStorage.getItem('token'))()""",
]


def extract_user_token() -> str:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}")
        # Prefer Discord app contexts
        contexts = browser.contexts
        if not contexts:
            raise RuntimeError("No browser contexts on Discord CDP")
        token = None
        for ctx in contexts:
            for page in ctx.pages:
                url = page.url or ""
                print("page:", url[:120])
                for js in TOKEN_JS_CANDIDATES:
                    try:
                        val = page.evaluate(js)
                    except Exception as e:
                        continue
                    if isinstance(val, str) and val.count(".") == 2 and len(val) > 40:
                        token = val.strip().strip('"')
                        print("Token extracted from page", url[:60])
                        break
                if token:
                    break
            if token:
                break

        if not token:
            # open discord.com in same context and try
            page = contexts[0].new_page()
            page.goto("https://discord.com/channels/@me", wait_until="domcontentloaded", timeout=120000)
            time.sleep(5)
            for js in TOKEN_JS_CANDIDATES:
                try:
                    val = page.evaluate(js)
                except Exception:
                    continue
                if isinstance(val, str) and val.count(".") == 2 and len(val) > 40:
                    token = val.strip().strip('"')
                    break

        if not token:
            raise RuntimeError(
                "Could not extract Discord session token via CDP. "
                "Log into Discord desktop fully, then re-run."
            )
        return token


def ensure_bot(user_token: str) -> tuple[str, str, str]:
    """Return application_id, bot_token, bot_user_id"""
    me = api("GET", "/users/@me", user_token)
    print("Logged in as", me.get("username"), me.get("id"))

    apps = api("GET", "/applications?with_team_applications=true", user_token)
    app = None
    if isinstance(apps, list):
        for a in apps:
            if a.get("name") == APP_NAME:
                app = a
                break
    if not app:
        print("Creating application", APP_NAME)
        app = api("POST", "/applications", user_token, {"name": APP_NAME})
    app_id = str(app["id"])
    print("Application id", app_id)

    # Ensure bot user exists / reset token
    try:
        bot = api("POST", f"/applications/{app_id}/bot", user_token, {})
    except Exception as e:
        print("bot create note:", e)
        bot = {}

    # Reset token to get a usable bot token
    reset = api("POST", f"/applications/{app_id}/bot/reset", user_token, {})
    bot_token = reset.get("token")
    if not bot_token:
        raise RuntimeError(f"No bot token in reset response: {reset}")
    bot_id = str(reset.get("id") or bot.get("id") or "")
    print("Bot token acquired, bot id", bot_id)

    # Enable message content intent (flag 1<<18 = 262144)
    flags = int(app.get("flags") or 0) | 262144
    try:
        api("PATCH", f"/applications/{app_id}", user_token, {"flags": flags})
        print("Enabled GATEWAY_MESSAGE_CONTENT flag")
    except Exception as e:
        print("Flag patch warning:", e)

    return app_id, bot_token, bot_id


def find_channel(bot_token: str, channel_name: str) -> tuple[str, str, str]:
    headers_token = bot_token
    # bot auth uses "Bot <token>"
    def bapi(method: str, path: str) -> dict | list:
        return api(method, path, f"Bot {headers_token}")

    guilds = bapi("GET", "/users/@me/guilds")
    if not guilds:
        raise RuntimeError("Bot is not in any guild yet")
    target = "".join(ch for ch in channel_name.lower() if ch.isalnum())
    for g in guilds:
        channels = bapi("GET", f"/guilds/{g['id']}/channels")
        for ch in channels:
            if ch.get("type") != 0:
                continue
            n = "".join(c for c in str(ch.get("name", "")).lower() if c.isalnum())
            if n == target or target in n:
                return str(g["id"]), str(ch["id"]), str(ch["name"])
    raise RuntimeError(f"Channel #{channel_name} not found in bot guilds: {guilds}")


def invite_bot_if_needed(user_token: str, app_id: str, bot_token: str) -> None:
    try:
        guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
        if guilds:
            print("Bot already in guilds:", [g.get("name") for g in guilds])
            return
    except Exception:
        pass

    # Find a guild the USER is in that likely has TechCrafters
    user_guilds = api("GET", "/users/@me/guilds", user_token)
    print("User guilds:", [g.get("name") for g in user_guilds])

    # Try to locate TechCrafters channel as the user to pick guild
    target_guild = None
    target = "techcrafters"
    for g in user_guilds:
        try:
            channels = api("GET", f"/guilds/{g['id']}/channels", user_token)
        except Exception:
            continue
        for ch in channels:
            if ch.get("type") != 0:
                continue
            n = "".join(c for c in str(ch.get("name", "")).lower() if c.isalnum())
            if target == n or target in n:
                target_guild = g
                print(f"Found #{ch.get('name')} in guild {g.get('name')}")
                break
        if target_guild:
            break

    if not target_guild:
        # fall back first guild
        if not user_guilds:
            raise RuntimeError("User is in no guilds")
        target_guild = user_guilds[0]
        print("No TechCrafters found while scanning as user; using", target_guild.get("name"))

    # Create invite via OAuth2 authorize URL opened in system browser — still needs click.
    # Prefer API: add guild member bot requires OAuth2 with bot scope and guilds.join via URL.
    invite_url = (
        f"https://discord.com/api/oauth2/authorize?client_id={app_id}"
        f"&permissions={BOT_PERMS}&scope=bot%20applications.commands"
        f"&guild_id={target_guild['id']}&disable_guild_select=true"
    )
    print("Opening invite URL (confirm with one click if Discord asks)...")
    print(invite_url)
    subprocess.Popen(["cmd", "/c", "start", "", invite_url], shell=False)

    # Wait until bot appears in a guild
    for i in range(90):
        try:
            guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
            if guilds:
                print("Bot joined:", [g.get("name") for g in guilds])
                return
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError(
        "Bot was not added to a server in time. Authorize the invite window, then re-run."
    )


def update_env(bot_token: str, app_id: str, channel_id: str) -> None:
    raw = ENV_PATH.read_text(encoding="utf-8")
    replacements = {
        "DISCORD_BOT_TOKEN": bot_token,
        "DISCORD_APPLICATION_ID": app_id,
        "DISCORD_CHANNEL_ID": channel_id,
        "DISCORD_CHANNEL_NAME": CHANNEL_NAME,
        "DISCORD_MENTION_ONLY": "false",
        "LLM_PROVIDER": "ollama",
        "OLLAMA_MODEL": "qwen2.5:14b",
        "USE_N8N": "false",
    }
    for key, val in replacements.items():
        if f"{key}=" in raw:
            lines = []
            for line in raw.splitlines():
                if line.startswith(f"{key}="):
                    lines.append(f"{key}={val}")
                else:
                    lines.append(line)
            raw = "\n".join(lines) + ("\n" if raw.endswith("\n") else "")
        else:
            raw += f"\n{key}={val}\n"
    ENV_PATH.write_text(raw, encoding="utf-8")
    print("Updated", ENV_PATH)


def start_bridge() -> None:
    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )


def main() -> int:
    print("=== AI Tutor Discord auto-setup ===")
    restart_discord_with_cdp()
    print("Waiting for Discord UI to settle...")
    time.sleep(8)
    user_token = extract_user_token()
    # never print full token
    print("User session OK:", user_token[:12] + "..." + user_token[-6:])

    app_id, bot_token, bot_id = ensure_bot(user_token)
    invite_bot_if_needed(user_token, app_id, bot_token)
    guild_id, channel_id, channel_name = find_channel(bot_token, CHANNEL_NAME)
    print(f"Target channel #{channel_name} id={channel_id} guild={guild_id}")
    update_env(bot_token, app_id, channel_id)
    start_bridge()
    print("\nDONE. In Discord #TechCrafters send: hello tutor")
    print("Logs: docker logs -f tutor-discord")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("FAILED:", e, file=sys.stderr)
        raise
