"""Continue Discord bot setup assuming CDP already on port 9222."""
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
BOT_PERMS = 274877975552


def api(method: str, path: str, auth: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"https://discord.com/api/v10{path}",
        data=data,
        method=method,
        headers={
            "Authorization": auth,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/138.0.0.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        err = e.read().decode(errors="replace")
        raise RuntimeError(f"{method} {path} -> {e.code}: {err}") from e


def wait_main_page(timeout_s: int = 120):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=3
            ) as r:
                targets = json.loads(r.read().decode())
        except Exception:
            time.sleep(2)
            continue
        print("targets:")
        for t in targets:
            print(" ", t.get("type"), t.get("url"))
        # Discord main is often blank url or discord.com
        pages = [t for t in targets if t.get("type") == "page"]
        non_splash = [
            t
            for t in pages
            if "splash" not in (t.get("url") or "")
            and (t.get("url") or "") != "about:blank"
        ]
        if non_splash or len(pages) >= 1:
            # even blank main frame can work after load
            time.sleep(5)
            return targets
        time.sleep(2)
    raise RuntimeError("Main Discord page never appeared on CDP")


TOKEN_JS = [
    """(() => {
      const g = window.webpackChunkdiscord_app;
      if (!g) return 'NO_WEBPACK';
      let token = null;
      g.push([[Symbol('t')], {}, (e) => {
        for (const k of Object.keys(e.c || {})) {
          try {
            const m = e.c[k]?.exports;
            const cand = m?.default?.getToken?.() || m?.getToken?.() || m?.default?.default?.getToken?.();
            if (typeof cand === 'string' && cand.length > 20) { token = cand; break; }
          } catch (_) {}
        }
      }]);
      return token;
    })()""",
    """(() => {
      try {
        for (const k of Object.keys(window.localStorage || {})) {
          const v = localStorage.getItem(k);
          if (v && v.includes('.') && v.length > 50 && !v.includes('{')) return v.replaceAll('\"','');
        }
      } catch(e) {}
      return null;
    })()""",
]


def extract_token() -> str:
    wait_main_page()
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}")
        token = None
        for ctx in browser.contexts:
            pages = list(ctx.pages)
            print(f"context pages={len(pages)}")
            for page in pages:
                url = page.url or ""
                print("eval page:", url[:100])
                # wait a bit for webpack
                try:
                    page.wait_for_timeout(2000)
                except Exception:
                    pass
                for js in TOKEN_JS:
                    try:
                        val = page.evaluate(js)
                    except Exception as e:
                        print("  js err", e)
                        continue
                    print("  js result type", type(val), str(val)[:40] if val else val)
                    if isinstance(val, str) and val.count(".") >= 2 and len(val) > 40 and "NO_WEBPACK" not in val:
                        token = val.strip().strip('"').strip("'")
                        break
                if token:
                    break
            if token:
                break

        if not token:
            # Request interception: navigate existing page if possible
            page = browser.contexts[0].pages[0]
            # Listen for API authorization headers
            found = {"t": None}

            def on_request(req):
                auth = req.headers.get("authorization") or req.headers.get("Authorization")
                if auth and auth.count(".") >= 2 and not auth.lower().startswith("bot "):
                    found["t"] = auth
                    print("captured Authorization header")

            page.on("request", on_request)
            try:
                page.goto("https://discord.com/channels/@me", timeout=60000)
            except Exception as e:
                print("goto note", e)
            for _ in range(30):
                if found["t"]:
                    break
                page.wait_for_timeout(1000)
            token = found["t"]

        if not token:
            raise RuntimeError("Could not extract user session token")
        return token


def ensure_bot(user_token: str):
    me = api("GET", "/users/@me", user_token)
    print("User:", me.get("username"), me.get("id"))
    apps = api("GET", "/applications?with_team_applications=true", user_token)
    app = None
    if isinstance(apps, list):
        for a in apps:
            if a.get("name") == APP_NAME:
                app = a
                break
    if not app:
        print("Creating app", APP_NAME)
        app = api("POST", "/applications", user_token, {"name": APP_NAME})
    app_id = str(app["id"])
    print("App id", app_id)
    try:
        api("POST", f"/applications/{app_id}/bot", user_token, {})
    except Exception as e:
        print("bot ensure:", e)
    reset = api("POST", f"/applications/{app_id}/bot/reset", user_token, {})
    bot_token = reset.get("token")
    if not bot_token:
        raise RuntimeError(f"No bot token: {reset}")
    print("Bot token OK, id", reset.get("id"))
    flags = int(app.get("flags") or 0) | 262144  # MESSAGE_CONTENT
    try:
        api("PATCH", f"/applications/{app_id}", user_token, {"flags": flags})
        print("Message Content intent flag set")
    except Exception as e:
        print("flag warn", e)
    return app_id, bot_token


def invite_and_find(user_token: str, app_id: str, bot_token: str):
    # locate TechCrafters as user
    guilds = api("GET", "/users/@me/guilds", user_token)
    target_guild = None
    target_channel = None
    want = "techcrafters"
    for g in guilds:
        try:
            channels = api("GET", f"/guilds/{g['id']}/channels", user_token)
        except Exception:
            continue
        for ch in channels:
            if ch.get("type") != 0:
                continue
            n = "".join(c for c in str(ch.get("name", "")).lower() if c.isalnum())
            if want == n or want in n:
                target_guild = g
                target_channel = ch
                break
        if target_guild:
            break
    if not target_guild:
        raise RuntimeError(
            f"Could not find #TechCrafters in your guilds: {[g.get('name') for g in guilds]}"
        )
    print(f"Found #{target_channel.get('name')} in {target_guild.get('name')}")

    # Check if bot already in guild
    try:
        bot_guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
    except Exception:
        bot_guilds = []
    in_guild = any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds)
    if not in_guild:
        invite = (
            f"https://discord.com/api/oauth2/authorize?client_id={app_id}"
            f"&permissions={BOT_PERMS}&scope=bot%20applications.commands"
            f"&guild_id={target_guild['id']}&disable_guild_select=true"
        )
        print("Opening bot invite — click Authorize once if a window appears")
        print(invite)
        subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
        for i in range(90):
            try:
                bot_guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
                if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                    print("Bot joined guild")
                    break
            except Exception:
                pass
            time.sleep(2)
        else:
            raise RuntimeError("Authorize the invite in the browser, then re-run this script")
    return str(target_channel["id"]), str(target_channel["name"]), str(target_guild["id"])


def update_env(bot_token: str, app_id: str, channel_id: str):
    raw = ENV_PATH.read_text(encoding="utf-8")
    reps = {
        "DISCORD_BOT_TOKEN": bot_token,
        "DISCORD_APPLICATION_ID": app_id,
        "DISCORD_CHANNEL_ID": channel_id,
        "DISCORD_CHANNEL_NAME": CHANNEL_NAME,
        "DISCORD_MENTION_ONLY": "false",
        "LLM_PROVIDER": "ollama",
        "USE_N8N": "false",
    }
    lines = raw.splitlines()
    keys_done = set()
    out = []
    for line in lines:
        replaced = False
        for k, v in reps.items():
            if line.startswith(f"{k}="):
                out.append(f"{k}={v}")
                keys_done.add(k)
                replaced = True
                break
        if not replaced:
            out.append(line)
    for k, v in reps.items():
        if k not in keys_done:
            out.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("Wrote", ENV_PATH)


def start_stack():
    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )


def main():
    print("=== Discord auto-setup (CDP assumed) ===")
    user_token = extract_token()
    print("Session token captured:", user_token[:10] + "..." + user_token[-4:])
    app_id, bot_token = ensure_bot(user_token)
    channel_id, channel_name, guild_id = invite_and_find(user_token, app_id, bot_token)
    print(f"Channel #{channel_name} ({channel_id}) guild={guild_id}")
    update_env(bot_token, app_id, channel_id)
    start_stack()
    print("\nSUCCESS. In #TechCrafters type: hello tutor")
    print("docker logs -f tutor-discord")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("FAILED:", e, file=sys.stderr)
        raise
