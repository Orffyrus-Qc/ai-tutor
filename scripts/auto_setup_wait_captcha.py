"""
Discord bot setup that PAUSES for you to solve captcha.

Flow:
1. Connect to Discord desktop (CDP :9222)
2. Open Developer Portal in that window
3. Start "New Application"
4. WAIT — you solve captcha / finish Create in the UI
5. Then: Bot tab, intents, reset token, invite, #TechCrafters, docker

Run only when Discord was started with:
  Discord.exe --remote-debugging-port=9222 --remote-allow-origins=*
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

AI_TUTOR = Path(r"W:\ai-tutor")
ENV_PATH = AI_TUTOR / ".env"
DEBUG_PORT = 9222
APP_NAME = "AI Tutor TechCrafters"
CHANNEL_NAME = "TechCrafters"
BOT_PERMS = 274877975552
CAPTCHA_WAIT_SEC = 15 * 60  # 15 minutes for you to solve captcha


def banner(msg: str) -> None:
    line = "=" * 60
    print(f"\n{line}\n{msg}\n{line}\n", flush=True)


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


def get_token(page) -> str | None:
    js = """(() => {
      const g = window.webpackChunkdiscord_app;
      if (!g) return null;
      let token = null;
      g.push([[Symbol('t')], {}, (e) => {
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
    try:
        val = page.evaluate(js)
        if isinstance(val, str) and val.count(".") >= 2:
            return val.strip()
    except Exception:
        return None
    return None


def find_app(user_token: str) -> dict | None:
    apps = api("GET", "/applications?with_team_applications=true", user_token)
    if not isinstance(apps, list):
        return None
    for a in apps:
        if a.get("name") == APP_NAME:
            return a
    return None


def wait_for_app(user_token: str, page, timeout: int = CAPTCHA_WAIT_SEC) -> dict:
    """Poll until application exists (you finish captcha + Create)."""
    banner(
        "ACTION NEEDED — CAPTCHA / CREATE APP\n\n"
        "In the Discord/Developer window:\n"
        f"  1. If captcha appears → solve it\n"
        f"  2. App name should be: {APP_NAME}\n"
        "  3. Check any ToS box → click Create\n"
        "  4. Wait until you land on the app page\n\n"
        f"This script waits up to {timeout // 60} minutes and continues automatically."
    )
    deadline = time.time() + timeout
    n = 0
    while time.time() < deadline:
        n += 1
        # URL has app id?
        m = re.search(r"/developers/applications/(\d+)", page.url or "")
        if m:
            app_id = m.group(1)
            print(f"[{n}] Detected app id in URL: {app_id}", flush=True)
            # fetch full app
            try:
                app = api("GET", f"/applications/{app_id}", user_token)
                if app.get("id"):
                    return app
            except Exception as e:
                print(f"[{n}] URL id fetch note: {e}", flush=True)

        app = find_app(user_token)
        if app:
            print(f"[{n}] Found app via API: {app.get('id')}", flush=True)
            return app

        if n % 5 == 0:
            print(
                f"[{n}] Still waiting for you to finish captcha/Create... "
                f"url={page.url!r}",
                flush=True,
            )
        time.sleep(3)
    raise RuntimeError("Timed out waiting for app creation (captcha/Create not finished)")


def update_env(bot_token: str, app_id: str, channel_id: str) -> None:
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
    lines = []
    done = set()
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


def click_text(page, patterns: list[str], timeout: int = 4000) -> bool:
    for pat in patterns:
        try:
            page.get_by_text(pat, exact=False).first.click(timeout=timeout)
            return True
        except Exception:
            pass
        try:
            page.locator(f"button:has-text('{pat}')").first.click(timeout=timeout)
            return True
        except Exception:
            pass
    return False


def fill_app_name(page, name: str) -> bool:
    """
    Discord Developer Portal uses React controlled inputs.
    Must set value in a way React sees, or Create stays disabled / freezes.
    """
    print(f"Filling application name: {name!r}", flush=True)

    # Wait for modal / name field
    selectors = [
        'input[placeholder*="name" i]',
        'input[placeholder*="Name" i]',
        'input[aria-label*="name" i]',
        'input[name*="name" i]',
        'div[role="dialog"] input[type="text"]',
        'div[role="dialog"] input:not([type])',
        'form input[type="text"]',
        'input[type="text"]',
        "input:not([type=checkbox]):not([type=hidden]):not([type=radio])",
    ]

    # Playwright-native: get_by_placeholder / label
    for attempt in range(3):
        try:
            loc = page.get_by_placeholder(re.compile(r"name", re.I)).first
            if loc.count() > 0:
                loc.click(timeout=3000)
                loc.fill("")
                loc.fill(name)
                loc.press("Tab")
                val = loc.input_value(timeout=2000)
                if val.strip() == name:
                    print("Name set via placeholder locator", flush=True)
                    return True
        except Exception as e:
            print(f"placeholder fill attempt {attempt}: {e}", flush=True)
        time.sleep(0.5)

    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=5000)
            loc.click(timeout=3000)
            # Clear then type (React-friendly)
            loc.fill("")
            loc.type(name, delay=25)
            loc.press("Tab")
            val = loc.input_value(timeout=2000)
            print(f"selector {sel!r} value={val!r}", flush=True)
            if val.strip() == name:
                return True
            # Force React onChange
            page.evaluate(
                """([selector, value]) => {
                  const inp = document.querySelector(selector);
                  if (!inp) return false;
                  const proto = window.HTMLInputElement.prototype;
                  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                  desc.set.call(inp, value);
                  inp.dispatchEvent(new Event('input', { bubbles: true }));
                  inp.dispatchEvent(new Event('change', { bubbles: true }));
                  inp.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
                  return inp.value === value;
                }""",
                [sel, name],
            )
            val2 = loc.input_value(timeout=2000)
            print(f"after react set value={val2!r}", flush=True)
            if val2.strip() == name:
                return True
        except Exception as e:
            print(f"sel {sel} skip: {e}", flush=True)
            continue

    # Last resort: any visible text input in dialog
    ok = page.evaluate(
        """(value) => {
          const inputs = [...document.querySelectorAll('input')].filter(i => {
            const t = (i.type || 'text').toLowerCase();
            if (['checkbox','hidden','radio','submit','button','file'].includes(t)) return false;
            const r = i.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          });
          // Prefer the one in a dialog / modal
          const inp = inputs.find(i => i.closest('[role=dialog], [class*=modal], [class*=Modal]'))
                    || inputs[0];
          if (!inp) return { ok: false, reason: 'no-input', count: inputs.length };
          inp.focus();
          const proto = window.HTMLInputElement.prototype;
          const desc = Object.getOwnPropertyDescriptor(proto, 'value');
          desc.set.call(inp, '');
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          desc.set.call(inp, value);
          inp.dispatchEvent(new InputEvent('input', { bubbles: true, data: value, inputType: 'insertText' }));
          inp.dispatchEvent(new Event('change', { bubbles: true }));
          // nativeInputValueSetter pattern used by React
          const tracker = inp._valueTracker;
          if (tracker) tracker.setValue('');
          desc.set.call(inp, value);
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          return { ok: inp.value === value, value: inp.value, count: inputs.length };
        }""",
        name,
    )
    print(f"last-resort fill result: {ok}", flush=True)
    return bool(isinstance(ok, dict) and ok.get("ok"))


def name_is_filled(page, name: str) -> bool:
    try:
        vals = page.evaluate(
            """() => [...document.querySelectorAll('input')]
              .filter(i => {
                const t = (i.type||'text').toLowerCase();
                return !['checkbox','hidden','radio','submit','button'].includes(t);
              })
              .map(i => i.value)"""
        )
        print(f"current input values: {vals}", flush=True)
        return any((v or "").strip() == name for v in (vals or []))
    except Exception as e:
        print(f"name check err: {e}", flush=True)
        return False


def main() -> int:
    print("=== Discord setup (waits for YOUR captcha) ===", flush=True)

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}")
        except Exception as e:
            print("Cannot connect CDP on 9222:", e, flush=True)
            print(
                "Start Discord with:\n"
                '  Discord.exe --remote-debugging-port=9222 --remote-allow-origins=*',
                flush=True,
            )
            return 2

        if not browser.contexts or not browser.contexts[0].pages:
            raise RuntimeError("No Discord pages on CDP")

        # Find main discord page for session token
        pages = list(browser.contexts[0].pages)
        user_token = None
        main_page = pages[0]
        for page in pages:
            if "discord.com" in (page.url or ""):
                main_page = page
                user_token = get_token(page)
                if user_token:
                    break
        if not user_token:
            user_token = get_token(main_page)
        if not user_token:
            raise RuntimeError("Could not read Discord session — fully log into Discord first")

        me = api("GET", "/users/@me", user_token)
        print(f"Logged in as {me.get('username')} ({me.get('id')})", flush=True)

        # Already have app?
        app = find_app(user_token)
        if app:
            print(f"App already exists: {app.get('id')}", flush=True)
        else:
            banner(
                "Opening Developer Portal.\n"
                "If Discord freezes, use the browser window that opens, or wait —\n"
                "when captcha appears, solve it there."
            )
            # Prefer navigating the existing page (same session)
            portal = main_page
            portal.goto(
                "https://discord.com/developers/applications",
                wait_until="domcontentloaded",
                timeout=120000,
            )
            time.sleep(3)

            # New Application
            if not click_text(portal, ["New Application", "New application"]):
                portal.evaluate(
                    """() => {
                    const el = [...document.querySelectorAll('button,a')]
                      .find(x => /new application/i.test(x.textContent||''));
                    if (el) el.click();
                }"""
                )
            # Wait for modal
            time.sleep(2)
            try:
                portal.locator('div[role="dialog"], [class*="modal"], [class*="Modal"]').first.wait_for(
                    state="visible", timeout=10000
                )
            except Exception:
                print("Modal wait soft-fail; continuing to find name input", flush=True)
            time.sleep(1)

            # CRITICAL: name must be filled or Create freezes / stays disabled
            filled = fill_app_name(portal, APP_NAME)
            if not filled:
                # One more hard try with keyboard
                try:
                    portal.keyboard.press("Tab")
                    portal.keyboard.type(APP_NAME, delay=30)
                    filled = name_is_filled(portal, APP_NAME)
                except Exception as e:
                    print(f"keyboard type err: {e}", flush=True)

            if not name_is_filled(portal, APP_NAME):
                banner(
                    "NAME FIELD STILL EMPTY\n\n"
                    f"Type this exact name in the modal now:\n  {APP_NAME}\n\n"
                    "Then check ToS and click Create / solve captcha.\n"
                    "I will wait for the app to appear."
                )
            else:
                print(f"Verified name field = {APP_NAME!r}", flush=True)

            # Check ToS
            portal.evaluate(
                """() => {
                document.querySelectorAll('input[type=checkbox]').forEach(c => {
                  if (!c.checked) c.click();
                });
            }"""
            )
            time.sleep(0.5)

            # Only click Create if name is present (or user was asked to type it)
            if name_is_filled(portal, APP_NAME):
                # Prefer enabled Create button
                try:
                    portal.locator("button:has-text('Create'):not([disabled])").first.click(timeout=5000)
                    print("Clicked enabled Create button", flush=True)
                except Exception:
                    click_text(portal, ["Create", "Create Application"])
            else:
                print("Skipping auto-Create until name is set (you can click Create)", flush=True)

            time.sleep(2)

            banner(
                ">>> CAPTCHA / CONFIRM <<<\n\n"
                "In the Discord window:\n"
                f"  • Name must be: {APP_NAME}\n"
                "  • Solve captcha if shown\n"
                "  • Click Create if not done yet\n\n"
                "I wait up to 15 minutes and continue when the app exists."
            )
            app = wait_for_app(user_token, portal)

        app_id = str(app["id"])
        print(f"Using application id={app_id}", flush=True)

        # Bot token via API reset (usually no captcha after app exists)
        try:
            api("POST", f"/applications/{app_id}/bot", user_token, {})
        except Exception as e:
            print("bot ensure note:", e, flush=True)

        # Enable message content intent flag
        try:
            flags = int(app.get("flags") or 0) | 262144
            api("PATCH", f"/applications/{app_id}", user_token, {"flags": flags})
            print("Message Content intent flag set", flush=True)
        except Exception as e:
            print("flag note:", e, flush=True)
            banner(
                "If Message Content Intent is off:\n"
                f"Open https://discord.com/developers/applications/{app_id}/bot\n"
                "Enable Message Content Intent → Save Changes"
            )

        reset = api("POST", f"/applications/{app_id}/bot/reset", user_token, {})
        bot_token = reset.get("token")
        if not bot_token:
            raise RuntimeError(f"No bot token from reset: {reset}")
        print("Bot token obtained", flush=True)

        # Find TechCrafters as user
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
                f"#TechCrafters not found. Your guilds: {[g.get('name') for g in guilds]}"
            )
        print(
            f"Found #{target_channel.get('name')} in {target_guild.get('name')}",
            flush=True,
        )
        channel_id = str(target_channel["id"])

        # Invite bot
        try:
            bot_guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
        except Exception:
            bot_guilds = []
        if not any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
            invite = (
                f"https://discord.com/api/oauth2/authorize?client_id={app_id}"
                f"&permissions={BOT_PERMS}&scope=bot%20applications.commands"
                f"&guild_id={target_guild['id']}&disable_guild_select=true"
            )
            banner(
                "BOT INVITE — one more click\n\n"
                "A browser window will open.\n"
                "Click Authorize to add the bot to your server.\n"
                f"URL:\n{invite}"
            )
            subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
            for i in range(120):
                try:
                    bot_guilds = api("GET", "/users/@me/guilds", f"Bot {bot_token}")
                    if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                        print("Bot joined server", flush=True)
                        break
                except Exception:
                    pass
                if i % 5 == 0:
                    print(f"Waiting for Authorize... ({i*2}s)", flush=True)
                time.sleep(2)
            else:
                raise RuntimeError("Authorize the invite, then re-run this script")

        update_env(bot_token, app_id, channel_id)

    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )
    banner(
        "SUCCESS\n\n"
        "In #TechCrafters type:\n"
        "  hello tutor\n\n"
        "Logs: docker logs -f tutor-discord"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("FAILED:", e, file=sys.stderr, flush=True)
        raise
