"""
Finish bot for existing app 1527410590379675829 via Discord desktop UI.
Handles MFA by pausing for you to enter Discord password if prompted.
Then: #TechCrafters, .env, docker bridge.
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
APP_NAME = "AI Tutor TechCrafters"
CHANNEL = "TechCrafters"
DEBUG = "http://127.0.0.1:9222"
ENV_PATH = Path(r"W:\ai-tutor\.env")
AI_TUTOR = Path(r"W:\ai-tutor")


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


def get_user_token(page, browser) -> str | None:
    js = """(() => {
      const g = window.webpackChunkdiscord_app;
      if (!g) return null;
      let token = null;
      g.push([[Symbol()], {}, (e) => {
        for (const k of Object.keys(e.c || {})) {
          try {
            const m = e.c[k]?.exports;
            const cand = m?.default?.getToken?.() || m?.getToken?.();
            if (typeof cand === 'string' && cand.length > 20) { token = cand; break; }
          } catch (_) {}
        }
      }]);
      return token;
    })()"""
    for ctx in browser.contexts:
        for pg in ctx.pages:
            try:
                v = pg.evaluate(js)
                if isinstance(v, str) and v.count(".") >= 2:
                    return v.strip()
            except Exception:
                pass
    found = {"t": None}

    def on_req(req):
        if found["t"]:
            return
        if "discord.com/api" not in req.url:
            return
        auth = req.headers.get("authorization") or req.headers.get("Authorization")
        if auth and auth.count(".") >= 2 and not auth.lower().startswith("bot "):
            found["t"] = auth.strip()

    page.on("request", on_req)
    try:
        page.goto(
            f"https://discord.com/developers/applications/{APP_ID}/bot",
            wait_until="domcontentloaded",
            timeout=90000,
        )
        for _ in range(40):
            if found["t"]:
                break
            page.wait_for_timeout(300)
    finally:
        try:
            page.remove_listener("request", on_req)
        except Exception:
            pass
    return found["t"]


def main() -> int:
    print("=== Finish bot via Discord app UI (MFA-friendly) ===", flush=True)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(DEBUG)
        page = browser.contexts[0].pages[0]
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "discord.com" in (pg.url or ""):
                    page = pg

        user_token = get_user_token(page, browser)
        if not user_token:
            raise RuntimeError("No user session")

        me = api(user_token, "GET", "/users/@me")
        print("user:", me.get("username"), flush=True)

        # Capture bot token from network when Reset Token succeeds
        captured = {"bot": None}

        def on_resp(resp):
            try:
                url = resp.url
                if resp.status not in (200, 201):
                    return
                if "/bot/reset" in url or re.search(r"/applications/\d+/bot$", url):
                    data = resp.json()
                    if isinstance(data, dict) and data.get("token"):
                        captured["bot"] = data["token"]
                        print("Captured bot token from network", flush=True)
            except Exception:
                pass

        page.on("response", on_resp)

        page.goto(
            f"https://discord.com/developers/applications/{APP_ID}/bot",
            wait_until="domcontentloaded",
            timeout=90000,
        )
        time.sleep(3)

        # Add bot if button exists
        page.evaluate(
            """() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => /add bot|yes,? do it/i.test(x.textContent||''));
              if (b) b.click();
            }"""
        )
        time.sleep(2)

        # Enable Message Content Intent
        page.evaluate(
            """() => {
              const nodes = [...document.querySelectorAll('label,div,span')];
              for (const el of nodes) {
                if (/message content intent/i.test(el.textContent||'')) {
                  const row = el.closest('div') || el.parentElement;
                  const sw = row && row.querySelector(
                    'input[type=checkbox], button[role=switch], [role=switch]'
                  );
                  if (sw) sw.click();
                }
              }
              const save = [...document.querySelectorAll('button')]
                .find(x => /save changes/i.test(x.textContent||''));
              if (save && !save.disabled) save.click();
            }"""
        )
        time.sleep(1)

        # Reset Token
        print("Clicking Reset Token...", flush=True)
        page.evaluate(
            """() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => /reset token/i.test(x.textContent||''));
              if (b) b.click();
            }"""
        )
        time.sleep(1)
        page.evaluate(
            """() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => /yes,? do it|confirm|reset/i.test((x.textContent||'').trim()));
              if (b) b.click();
            }"""
        )

        banner(
            "PASSWORD / MFA IF SHOWN\n\n"
            "In the Discord app:\n"
            "  • Enter your Discord password if asked\n"
            "  • Confirm Reset Token\n"
            "  • Do not close the window\n\n"
            "Waiting up to 10 minutes for bot token..."
        )

        deadline = time.time() + 600
        n = 0
        while time.time() < deadline and not captured["bot"]:
            n += 1
            # scrape token from DOM if shown
            try:
                tok = page.evaluate(
                    """() => {
                      const els = [...document.querySelectorAll('input,code,span,div')];
                      for (const el of els) {
                        const v = (el.value || el.textContent || '').trim();
                        if (/^[A-Za-z0-9_\\-]{20,}\\.[A-Za-z0-9_\\-]{5,}\\.[A-Za-z0-9_\\-]{20,}$/.test(v)
                            && !v.startsWith('MT') === false) {
                          // bot tokens also look like user tokens
                          return v;
                        }
                      }
                      // copy field near Reset
                      const inp = document.querySelector('input[readonly], input[type=text]');
                      if (inp && inp.value && inp.value.includes('.')) return inp.value.trim();
                      return null;
                    }"""
                )
                # Prefer network capture; DOM may be user token — validate as bot later
                if tok and not captured["bot"]:
                    # store candidate
                    page_tok = tok
                else:
                    page_tok = None
            except Exception:
                page_tok = None

            if n % 5 == 0:
                print(f"[{n}] waiting for password confirm / token...", flush=True)
            time.sleep(2)

            if captured["bot"]:
                break

            # If DOM shows a token after reset, try it as bot
            if page_tok and page_tok.count(".") >= 2:
                try:
                    api(f"Bot {page_tok}", "GET", "/users/@me")
                    captured["bot"] = page_tok
                    print("Bot token validated from DOM", flush=True)
                    break
                except Exception:
                    pass

        bot_token = captured["bot"]
        if not bot_token:
            raise RuntimeError(
                "No bot token captured. In Discord app Bot page: Reset Token, "
                "enter password, Copy token, then paste to me."
            )

        # Validate bot
        bot_me = api(f"Bot {bot_token}", "GET", "/users/@me")
        print("Bot user:", bot_me.get("username"), bot_me.get("id"), flush=True)

        # Find TechCrafters
        guilds = api(user_token, "GET", "/users/@me/guilds")
        target_guild = target_channel = None
        want = "techcrafters"
        for g in guilds:
            try:
                channels = api(user_token, "GET", f"/guilds/{g['id']}/channels")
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
            bot_guilds = api(f"Bot {bot_token}", "GET", "/users/@me/guilds")
        except Exception:
            bot_guilds = []
        if not any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
            invite = (
                f"https://discord.com/api/oauth2/authorize?client_id={APP_ID}"
                f"&permissions=274877975552&scope=bot%20applications.commands"
                f"&guild_id={target_guild['id']}&disable_guild_select=true"
            )
            banner("AUTHORIZE BOT\n\nClick Authorize in the window that opens.\n" + invite)
            subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
            for i in range(90):
                try:
                    bot_guilds = api(f"Bot {bot_token}", "GET", "/users/@me/guilds")
                    if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                        print("Bot joined", flush=True)
                        break
                except Exception:
                    pass
                if i % 5 == 0:
                    print(f"waiting Authorize {i*2}s", flush=True)
                time.sleep(2)

        raw = ENV_PATH.read_text(encoding="utf-8")
        reps = {
            "DISCORD_BOT_TOKEN": bot_token,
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

    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )
    banner(
        "SUCCESS\n\n"
        f"In #{CHANNEL} type:\n  hello tutor\n\n"
        "docker logs -f tutor-discord"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
