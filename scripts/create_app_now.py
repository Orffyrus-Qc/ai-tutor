"""
Discord Developer Portal — fill #appname then Create.
Root cause of freeze: Create is disabled when name is empty.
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

APP = "AI Tutor TechCrafters"
DEBUG = "http://127.0.0.1:9222"
ENV_PATH = Path(r"W:\ai-tutor\.env")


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
        raise RuntimeError(f"{method} {path} {e.code}: {e.read().decode()[:400]}") from e


def get_token(page, browser=None) -> str | None:
    """Token from webpack (app) or Authorization header capture (developer portal)."""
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
    pages = [page]
    if browser:
        for ctx in browser.contexts:
            pages.extend(ctx.pages)
    for pg in pages:
        try:
            v = pg.evaluate(js)
            if isinstance(v, str) and v.count(".") >= 2:
                return v.strip()
        except Exception:
            pass

    # Capture Authorization from any Discord API request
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
        page.reload(wait_until="domcontentloaded", timeout=60000)
    except Exception:
        try:
            page.goto(
                "https://discord.com/developers/applications",
                wait_until="domcontentloaded",
                timeout=60000,
            )
        except Exception:
            pass
    for _ in range(20):
        if found["t"]:
            break
        page.wait_for_timeout(500)
    try:
        page.remove_listener("request", on_req)
    except Exception:
        pass
    return found["t"]


def fill_appname(page, name: str) -> bool:
    """Target the real field: input#appname / input[name=name]."""
    print(f"Filling #appname with {name!r}", flush=True)

    # Wait for field
    for sel in ["#appname", 'input[name="name"]', 'input.input__250fd', 'label[for="appname"]']:
        try:
            page.locator(sel).first.wait_for(state="visible", timeout=8000)
            break
        except Exception:
            continue

    # Playwright fill #appname
    for sel in ["#appname", 'input[name="name"]']:
        try:
            loc = page.locator(sel).first
            loc.click(timeout=5000)
            loc.fill("")
            loc.press_sequentially(name, delay=20)
            val = loc.input_value()
            print(f"{sel} value after type: {val!r}", flush=True)
            if val.strip() == name:
                return True
        except Exception as e:
            print(f"{sel} type err: {e}", flush=True)

    # React-native value setter on #appname
    res = page.evaluate(
        """(name) => {
          const inp = document.querySelector('#appname')
                   || document.querySelector('input[name="name"]')
                   || document.querySelector('input.input__250fd');
          if (!inp) return {ok:false, reason:'missing #appname'};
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
            bubbles: true, data: name, inputType: 'insertText'
          }));
          inp.dispatchEvent(new Event('change', {bubbles:true}));
          // also blur to validate
          inp.blur();
          inp.focus();
          return {ok: inp.value === name, value: inp.value, id: inp.id, nameAttr: inp.name};
        }""",
        name,
    )
    print("react set:", res, flush=True)
    return bool(isinstance(res, dict) and res.get("ok"))


def create_enabled(page) -> bool:
    return bool(
        page.evaluate(
            """() => {
              const dialog = document.querySelector('[role=dialog]') || document;
              const b = [...dialog.querySelectorAll('button')]
                .find(x => /^\\s*create\\s*$/i.test((x.textContent||'').trim()));
              return b ? !b.disabled : false;
            }"""
        )
    )


def click_create(page) -> bool:
    return bool(
        page.evaluate(
            """() => {
              const dialog = document.querySelector('[role=dialog]') || document;
              const b = [...dialog.querySelectorAll('button')]
                .find(x => /^\\s*create\\s*$/i.test((x.textContent||'').trim()));
              if (!b) return false;
              if (b.disabled) return false;
              b.click();
              return true;
            }"""
        )
    )


def finish_bot(user_token: str, app_id: str) -> int:
    print("Finishing bot for app", app_id, flush=True)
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
    print("Bot token obtained", flush=True)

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
        raise RuntimeError(f"#TechCrafters not found: {[g.get('name') for g in guilds]}")
    print(f"#{target_channel.get('name')} id={target_channel.get('id')}", flush=True)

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
        print("AUTHORIZE BOT:\n", invite, flush=True)
        subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
        for i in range(90):
            try:
                bot_guilds = api(f"Bot {bot_token}", "GET", "/users/@me/guilds")
                if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                    print("Bot joined guild", flush=True)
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
        "DISCORD_CHANNEL_NAME": "TechCrafters",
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
        cwd=r"W:\ai-tutor",
        check=False,
    )
    print("\nDONE → #TechCrafters: hello tutor", flush=True)
    print("docker logs -f tutor-discord", flush=True)
    return 0


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(DEBUG)
        page = browser.contexts[0].pages[0]
        for ctx in browser.contexts:
            for pg in ctx.pages:
                print("page:", pg.url)
                if "developers" in (pg.url or ""):
                    page = pg

        if "developers/applications" not in (page.url or ""):
            page.goto(
                "https://discord.com/developers/applications",
                wait_until="domcontentloaded",
                timeout=120000,
            )
            time.sleep(2)

        token = get_token(page, browser)
        if not token:
            # last try: open channels then portal
            try:
                page.goto(
                    "https://discord.com/channels/@me",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                time.sleep(3)
                token = get_token(page, browser)
                page.goto(
                    "https://discord.com/developers/applications",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                time.sleep(2)
            except Exception as e:
                print("token recovery note:", e, flush=True)
        if not token:
            raise RuntimeError("No Discord session token")
        me = api(token, "GET", "/users/@me")
        print("user:", me.get("username"), flush=True)

        apps = api(token, "GET", "/applications?with_team_applications=true")
        if isinstance(apps, list):
            print("apps:", [a.get("name") for a in apps], flush=True)
            for a in apps:
                if a.get("name") == APP:
                    print("App already exists", a.get("id"), flush=True)
                    return finish_bot(token, str(a["id"]))

        # Ensure modal open with Name field
        has_appname = page.evaluate("() => !!document.querySelector('#appname')")
        if not has_appname:
            page.keyboard.press("Escape")
            time.sleep(0.4)
            page.evaluate(
                """() => {
                  const el = [...document.querySelectorAll('button,a')]
                    .find(x => /new application/i.test(x.textContent||''));
                  if (el) el.click();
                }"""
            )
            time.sleep(1.5)

        # If "Create blank app" appears, click it first
        page.evaluate(
            """() => {
              const el = [...document.querySelectorAll('button,span')]
                .find(x => /create blank app/i.test(x.textContent||''));
              if (el) (el.closest('button')||el).click();
            }"""
        )
        time.sleep(1)

        if not page.evaluate("() => !!document.querySelector('#appname')"):
            # dump for debug
            text = page.evaluate(
                "() => (document.querySelector('[role=dialog]')||document.body).innerText.slice(0,500)"
            )
            print("No #appname yet. dialog text:", text, flush=True)
            raise RuntimeError("Name field #appname not found — open New Application modal")

        if not fill_appname(page, APP):
            raise RuntimeError("Failed to set application name in #appname")

        # Check ToS checkbox
        page.evaluate(
            """() => {
              document.querySelectorAll('input[type=checkbox]').forEach(c => {
                if (!c.checked) c.click();
              });
            }"""
        )
        time.sleep(0.5)

        # Create must become enabled after name
        for i in range(20):
            if create_enabled(page):
                print("Create button is ENABLED", flush=True)
                break
            print(f"Create still disabled, re-fill name... ({i})", flush=True)
            fill_appname(page, APP)
            time.sleep(0.3)
        else:
            val = page.evaluate("() => document.querySelector('#appname')?.value")
            raise RuntimeError(f"Create stayed disabled. #appname={val!r}")

        if not click_create(page):
            raise RuntimeError("Could not click Create")
        print("Clicked Create", flush=True)
        time.sleep(2)

        captcha = page.evaluate(
            """() => !!(document.querySelector(
              'iframe[src*="hcaptcha"], iframe[src*="captcha"]'
            ))"""
        )
        print("captcha:", captcha, flush=True)
        if captcha:
            print(
                "\n*** SOLVE CAPTCHA IN DISCORD WINDOW NOW ***\n"
                "Script waits up to 10 minutes for the app.\n",
                flush=True,
            )

        for i in range(150):
            apps = api(token, "GET", "/applications?with_team_applications=true")
            if isinstance(apps, list):
                hit = next((a for a in apps if a.get("name") == APP), None)
                if hit:
                    print("App created:", hit.get("id"), flush=True)
                    return finish_bot(token, str(hit["id"]))
            m = re.search(r"/developers/applications/(\d+)", page.url or "")
            if m:
                print("On app page", m.group(1), flush=True)
                return finish_bot(token, m.group(1))
            if i % 5 == 0:
                print(f"waiting... {i*2}s url={page.url}", flush=True)
            time.sleep(2)

        raise RuntimeError("Timed out waiting for app after Create/captcha")


if __name__ == "__main__":
    raise SystemExit(main())
