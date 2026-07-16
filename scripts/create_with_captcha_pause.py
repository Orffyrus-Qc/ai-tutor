"""
Automate Discord desktop Developer Portal, then PAUSE for captcha.

Rules during captcha:
  - Do NOT click, type, reload, or touch the form
  - Only poll Discord REST API until the app appears

After captcha/create succeeds:
  bot token, Message Content intent, #TechCrafters, .env, docker bridge
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

APP = "AI Tutor TechCrafters"
CHANNEL = "TechCrafters"
DEBUG = "http://127.0.0.1:9222"
ENV_PATH = Path(r"W:\ai-tutor\.env")
AI_TUTOR = Path(r"W:\ai-tutor")
CAPTCHA_WAIT_MIN = 15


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
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/138.0.0.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        err = e.read().decode(errors="replace")
        raise RuntimeError(f"{method} {path} -> {e.code}: {err[:500]}") from e


def get_token(page, browser) -> str | None:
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
        # Prefer app home for webpack token
        page.goto(
            "https://discord.com/channels/@me",
            wait_until="domcontentloaded",
            timeout=90000,
        )
        time.sleep(3)
        for ctx in browser.contexts:
            for pg in ctx.pages:
                try:
                    v = pg.evaluate(js)
                    if isinstance(v, str) and v.count(".") >= 2:
                        found["t"] = v.strip()
                        break
                except Exception:
                    pass
            if found["t"]:
                break
        if not found["t"]:
            page.goto(
                "https://discord.com/developers/applications",
                wait_until="domcontentloaded",
                timeout=90000,
            )
            for _ in range(30):
                if found["t"]:
                    break
                page.wait_for_timeout(400)
    finally:
        try:
            page.remove_listener("request", on_req)
        except Exception:
            pass
    return found["t"]


def find_app(token: str) -> dict | None:
    apps = api(token, "GET", "/applications?with_team_applications=true")
    if not isinstance(apps, list):
        return None
    for a in apps:
        if a.get("name") == APP:
            return a
    return None


def fill_appname(page, name: str) -> bool:
    # Wait for real field
    for _ in range(30):
        if page.evaluate("() => !!document.querySelector('#appname, input[name=\"name\"]')"):
            break
        time.sleep(0.2)
    else:
        return False

    for sel in ["#appname", 'input[name="name"]']:
        try:
            loc = page.locator(sel).first
            loc.click(timeout=5000)
            loc.fill("")
            loc.press_sequentially(name, delay=15)
            if loc.input_value().strip() == name:
                print(f"Name set via {sel}", flush=True)
                return True
        except Exception as e:
            print(f"{sel} note: {e}", flush=True)

    res = page.evaluate(
        """(name) => {
          const inp = document.querySelector('#appname')
                   || document.querySelector('input[name="name"]');
          if (!inp) return {ok:false};
          inp.focus();
          const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
          const tracker = inp._valueTracker;
          if (tracker) tracker.setValue(inp.value || '');
          setter.call(inp, '');
          inp.dispatchEvent(new Event('input', {bubbles:true}));
          if (tracker) tracker.setValue('');
          setter.call(inp, name);
          inp.dispatchEvent(new InputEvent('input', {
            bubbles:true, data:name, inputType:'insertText'
          }));
          inp.dispatchEvent(new Event('change', {bubbles:true}));
          return {ok: inp.value === name, value: inp.value};
        }""",
        name,
    )
    print("react name:", res, flush=True)
    return bool(isinstance(res, dict) and res.get("ok"))


def create_enabled(page) -> bool:
    return bool(
        page.evaluate(
            """() => {
              const root = document.querySelector('[role=dialog]') || document;
              const b = [...root.querySelectorAll('button')]
                .find(x => /^\\s*create\\s*$/i.test((x.textContent||'').trim()));
              return !!(b && !b.disabled);
            }"""
        )
    )


def click_create(page) -> bool:
    return bool(
        page.evaluate(
            """() => {
              const root = document.querySelector('[role=dialog]') || document;
              const b = [...root.querySelectorAll('button')]
                .find(x => /^\\s*create\\s*$/i.test((x.textContent||'').trim()));
              if (!b || b.disabled) return false;
              b.click();
              return true;
            }"""
        )
    )


def open_new_app_modal(page) -> None:
    page.keyboard.press("Escape")
    time.sleep(0.4)
    page.goto(
        "https://discord.com/developers/applications",
        wait_until="domcontentloaded",
        timeout=90000,
    )
    time.sleep(2)

    # Dismiss survey if present
    page.evaluate(
        """() => {
          const skip = [...document.querySelectorAll('button')]
            .find(b => /^\\s*skip\\s*$/i.test((b.textContent||'').trim())
                    || /just browsing/i.test(b.textContent||''));
          if (skip) skip.click();
        }"""
    )
    time.sleep(0.5)

    # New Application
    page.evaluate(
        """() => {
          const el = [...document.querySelectorAll('button,a')]
            .find(x => /new application/i.test(x.textContent||''));
          if (el) el.click();
        }"""
    )
    time.sleep(1.2)

    # Optional intermediate "Create blank app"
    page.evaluate(
        """() => {
          const el = [...document.querySelectorAll('button,span')]
            .find(x => /create blank app/i.test(x.textContent||''));
          if (el) (el.closest('button') || el).click();
        }"""
    )
    time.sleep(1.0)


def wait_for_app_after_captcha(token: str) -> dict:
    banner(
        "CAPTCHA — YOUR TURN\n\n"
        "In the DISCORD APP window:\n"
        "  1. Solve the captcha\n"
        "  2. Click Create again if needed\n"
        "  3. Do not close the window\n\n"
        "Automation is PAUSED (no clicking).\n"
        f"Waiting up to {CAPTCHA_WAIT_MIN} minutes for app: {APP}"
    )
    deadline = time.time() + CAPTCHA_WAIT_MIN * 60
    n = 0
    while time.time() < deadline:
        n += 1
        app = find_app(token)
        if app:
            print(f"[{n}] App detected: {app.get('id')}", flush=True)
            return app
        if n % 5 == 0:
            print(f"[{n}] still waiting for captcha/Create...", flush=True)
        time.sleep(3)
    raise RuntimeError("Timed out waiting for captcha/Create")


def finish_bot(user_token: str, app_id: str) -> int:
    print("Finishing bot setup...", flush=True)
    try:
        api(user_token, "POST", f"/applications/{app_id}/bot", {})
    except Exception as e:
        print("bot ensure:", e, flush=True)
    try:
        app = api(user_token, "GET", f"/applications/{app_id}")
        flags = int(app.get("flags") or 0) | 262144
        api(user_token, "PATCH", f"/applications/{app_id}", {"flags": flags})
        print("Message Content intent ON", flush=True)
    except Exception as e:
        print("flag note:", e, flush=True)

    reset = api(user_token, "POST", f"/applications/{app_id}/bot/reset", {})
    bot_token = reset.get("token")
    if not bot_token:
        raise RuntimeError(f"No bot token: {reset}")
    print("Bot token OK", flush=True)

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
            n = "".join(c for c in str(ch.get("name", "")).lower() if c.isalnum())
            if want == n or want in n:
                target_guild, target_channel = g, ch
                break
        if target_guild:
            break
    if not target_channel:
        raise RuntimeError(f"#{CHANNEL} not found in {[g.get('name') for g in guilds]}")
    print(f"Found #{target_channel.get('name')} ({target_channel.get('id')})", flush=True)

    try:
        bot_guilds = api(f"Bot {bot_token}", "GET", "/users/@me/guilds")
    except Exception:
        bot_guilds = []
    if not any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
        invite = (
            f"https://discord.com/api/oauth2/authorize?client_id={app_id}"
            f"&permissions=274877975552&scope=bot%20applications.commands"
            f"&guild_id={target_guild['id']}&disable_guild_select=true"
        )
        banner(
            "BOT INVITE — one click\n\n"
            "A window will open. Click Authorize.\n"
            f"{invite}"
        )
        subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
        for i in range(90):
            try:
                bot_guilds = api(f"Bot {bot_token}", "GET", "/users/@me/guilds")
                if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                    print("Bot joined server", flush=True)
                    break
            except Exception:
                pass
            if i % 5 == 0:
                print(f"waiting Authorize... {i*2}s", flush=True)
            time.sleep(2)

    raw = ENV_PATH.read_text(encoding="utf-8")
    reps = {
        "DISCORD_BOT_TOKEN": bot_token,
        "DISCORD_APPLICATION_ID": app_id,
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
        "Logs: docker logs -f tutor-discord"
    )
    return 0


def main() -> int:
    print("=== Auto create app (captcha pause) ===", flush=True)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(DEBUG)
        if not browser.contexts or not browser.contexts[0].pages:
            raise RuntimeError("No Discord pages on CDP")
        page = browser.contexts[0].pages[0]
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "discord.com" in (pg.url or ""):
                    page = pg

        token = get_token(page, browser)
        if not token:
            raise RuntimeError("Could not get Discord session — log into Discord app first")
        me = api(token, "GET", "/users/@me")
        print(f"Logged in as {me.get('username')}", flush=True)

        existing = find_app(token)
        if existing:
            print("App already exists:", existing.get("id"), flush=True)
            return finish_bot(token, str(existing["id"]))

        # Ensure we're on a portal page after token grab
        open_new_app_modal(page)

        # Fill name (critical — Create stays disabled otherwise)
        if not fill_appname(page, APP):
            raise RuntimeError("Could not fill #appname")

        # ToS
        page.evaluate(
            """() => {
              document.querySelectorAll('input[type=checkbox]').forEach(c => {
                if (!c.checked) c.click();
              });
            }"""
        )
        time.sleep(0.4)

        for i in range(15):
            if create_enabled(page):
                break
            print(f"Create disabled, re-fill name ({i})", flush=True)
            fill_appname(page, APP)
            time.sleep(0.3)
        else:
            val = page.evaluate(
                "() => document.querySelector('#appname')?.value || null"
            )
            raise RuntimeError(f"Create stayed disabled; #appname={val!r}")

        if not click_create(page):
            raise RuntimeError("Failed to click Create")
        print("Create clicked once — pausing UI automation", flush=True)

        # CRITICAL: do not touch the page during captcha
        app = wait_for_app_after_captcha(token)
        return finish_bot(token, str(app["id"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("FAILED:", e, file=sys.stderr, flush=True)
        raise
