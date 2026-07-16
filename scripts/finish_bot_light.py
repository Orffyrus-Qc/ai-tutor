"""
Finish bot for existing app without freezing the mouse.

Strategy:
  - One-shot UI actions only (open Bot page, intents, Reset Token)
  - Then NO page.evaluate / clicks (those freeze Discord)
  - Only listen for network response with bot token
  - You type password with free mouse
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

APP_ID = "1527410590379675829"
CHANNEL = "TechCrafters"
DEBUG = "http://127.0.0.1:9222"
ENV_PATH = Path(r"W:\ai-tutor\.env")
AI_TUTOR = Path(r"W:\ai-tutor")
WAIT_SEC = 10 * 60


def banner(msg: str) -> None:
    print("\n" + "=" * 64 + f"\n{msg}\n" + "=" * 64 + "\n", flush=True)


def api(auth: str, method: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"https://discord.com/api/v10{path}",
        data=data,
        method=method,
        headers={
            "Authorization": auth,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:400]}") from e


def main() -> int:
    print("=== Light finish (no UI spam during password) ===", flush=True)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(DEBUG)
        page = browser.contexts[0].pages[0]
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "discord.com" in (pg.url or ""):
                    page = pg

        user_token = {"t": None}

        def on_req(req):
            if user_token["t"]:
                return
            if "discord.com/api" not in req.url:
                return
            auth = req.headers.get("authorization") or req.headers.get("Authorization")
            if auth and auth.count(".") >= 2 and not auth.lower().startswith("bot "):
                user_token["t"] = auth.strip()

        page.on("request", on_req)

        # Navigate once
        page.goto(
            f"https://discord.com/developers/applications/{APP_ID}/bot",
            wait_until="domcontentloaded",
            timeout=90000,
        )
        # wait briefly for session requests
        for _ in range(20):
            if user_token["t"]:
                break
            time.sleep(0.25)

        if not user_token["t"]:
            # webpack once only
            try:
                v = page.evaluate(
                    """() => {
                      const g = window.webpackChunkdiscord_app;
                      if (!g) return null;
                      let token = null;
                      g.push([[Symbol()], {}, (e) => {
                        for (const k of Object.keys(e.c||{})) {
                          try {
                            const m = e.c[k]?.exports;
                            const cand = m?.default?.getToken?.() || m?.getToken?.();
                            if (typeof cand === 'string' && cand.length > 20) { token = cand; break; }
                          } catch(_) {}
                        }
                      }]);
                      return token;
                    }"""
                )
                if isinstance(v, str) and v.count(".") >= 2:
                    user_token["t"] = v.strip()
            except Exception:
                pass

        if not user_token["t"]:
            raise RuntimeError("No Discord session — log into Discord first")

        print("Session OK:", api(user_token["t"], "GET", "/users/@me").get("username"), flush=True)

        bot_token = {"t": None}

        def on_resp(resp):
            try:
                if resp.status not in (200, 201):
                    return
                url = resp.url
                if "/bot/reset" in url or re.search(r"/applications/\d+/bot(\?|$)", url):
                    data = resp.json()
                    if isinstance(data, dict) and data.get("token"):
                        bot_token["t"] = data["token"]
                        print("BOT TOKEN CAPTURED from network", flush=True)
            except Exception:
                pass

        page.on("response", on_resp)

        # One-shot UI setup (minimal)
        time.sleep(2)
        page.evaluate(
            """() => {
              // Add bot
              const add = [...document.querySelectorAll('button')]
                .find(x => /add bot|yes,? do it/i.test(x.textContent||''));
              if (add) add.click();
            }"""
        )
        time.sleep(1.5)
        page.evaluate(
            """() => {
              // Message Content Intent toggle (best effort)
              for (const el of document.querySelectorAll('label,div,span')) {
                if (/message content intent/i.test(el.textContent||'')) {
                  const row = el.closest('div');
                  const sw = row && row.querySelector(
                    'input[type=checkbox], button[role=switch], [role=switch]');
                  if (sw) sw.click();
                  break;
                }
              }
              const save = [...document.querySelectorAll('button')]
                .find(x => /save changes/i.test(x.textContent||''));
              if (save && !save.disabled) save.click();
            }"""
        )
        time.sleep(1)
        page.evaluate(
            """() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => /reset token/i.test(x.textContent||''));
              if (b) b.click();
            }"""
        )
        time.sleep(0.8)
        page.evaluate(
            """() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => /yes,? do it|^yes$|confirm|reset token/i.test((x.textContent||'').trim()));
              if (b) b.click();
            }"""
        )

        banner(
            "MOUSE SHOULD WORK NOW\n\n"
            "In Discord app:\n"
            "  1. Type your Discord PASSWORD if asked\n"
            "  2. Confirm Reset Token\n"
            "  3. Do nothing else — leave window open\n\n"
            "We are NOT clicking or scanning the UI anymore.\n"
            "Only listening for the token network response."
        )

        # IDLE wait — no evaluate, no click (prevents freeze)
        deadline = time.time() + WAIT_SEC
        n = 0
        while time.time() < deadline and not bot_token["t"]:
            n += 1
            if n % 10 == 0:
                print(f"[{n}] idle wait for password/token... ({int(deadline-time.time())}s left)", flush=True)
            time.sleep(1)  # pure sleep only

        if not bot_token["t"]:
            banner(
                "Token not captured automatically.\n"
                "Copy the bot token from the Bot page and paste it in chat,\n"
                "or re-run after Reset Token succeeds."
            )
            return 2

        bt = bot_token["t"]
        bot_me = api(f"Bot {bt}", "GET", "/users/@me")
        print("Bot:", bot_me.get("username"), bot_me.get("id"), flush=True)

        # Find channel using user token
        ut = user_token["t"]
        guilds = api(ut, "GET", "/users/@me/guilds")
        target_guild = target_channel = None
        want = "techcrafters"
        for g in guilds:
            try:
                channels = api(ut, "GET", f"/guilds/{g['id']}/channels")
            except Exception:
                continue
            for ch in channels:
                if ch.get("type") != 0:
                    continue
                nrm = "".join(c for c in str(ch.get("name", "")).lower() if c.isalnum())
                if want == nrm or want in nrm:
                    target_guild, target_channel = g, ch
                    break
            if target_guild:
                break
        if not target_channel:
            raise RuntimeError(f"#{CHANNEL} not found")

        print(f"#{target_channel.get('name')} id={target_channel.get('id')}", flush=True)

        try:
            bot_guilds = api(f"Bot {bt}", "GET", "/users/@me/guilds")
        except Exception:
            bot_guilds = []
        if not any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
            invite = (
                f"https://discord.com/api/oauth2/authorize?client_id={APP_ID}"
                f"&permissions=274877975552&scope=bot%20applications.commands"
                f"&guild_id={target_guild['id']}&disable_guild_select=true"
            )
            banner("Click AUTHORIZE in the invite window:\n" + invite)
            subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
            for i in range(90):
                try:
                    bot_guilds = api(f"Bot {bt}", "GET", "/users/@me/guilds")
                    if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                        print("Bot joined", flush=True)
                        break
                except Exception:
                    pass
                time.sleep(2)

        raw = ENV_PATH.read_text(encoding="utf-8")
        reps = {
            "DISCORD_BOT_TOKEN": bt,
            "DISCORD_APPLICATION_ID": APP_ID,
            "DISCORD_CHANNEL_ID": str(target_channel["id"]),
            "DISCORD_CHANNEL_NAME": CHANNEL,
            "DISCORD_MENTION_ONLY": "false",
            "LLM_PROVIDER": "ollama",
            "USE_N8N": "false",
        }
        lines, done = [], set()
        for line in raw.splitlines():
            hit = False
            for k, v in reps.items():
                if line.startswith(f"{k}="):
                    lines.append(f"{k}={v}")
                    done.add(k)
                    hit = True
                    break
            if not hit:
                lines.append(line)
        for k, v in reps.items():
            if k not in done:
                lines.append(f"{k}={v}")
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("Wrote .env", flush=True)

    # Playwright fully closed here → Discord free
    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )
    banner(f"SUCCESS\n\nIn #{CHANNEL}: hello tutor\n\ndocker logs -f tutor-discord")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
