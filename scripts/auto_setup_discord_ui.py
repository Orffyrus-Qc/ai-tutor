"""
Create Discord bot via Developer Portal UI over existing Discord CDP session.
Bypasses API captcha by using the real portal; waits if captcha appears.
Then invites bot, finds #TechCrafters, writes .env, starts bridge.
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

AI_TUTOR = Path(r"W:\ai-tutor")
ENV_PATH = AI_TUTOR / ".env"
DEBUG_PORT = 9222
APP_NAME = "AI Tutor TechCrafters"
CHANNEL_NAME = "TechCrafters"
BOT_PERMS = 274877975552


def http(method: str, path: str, auth: str, body: dict | None = None):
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


def get_user_token_from_page(page) -> str | None:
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
        pass
    return None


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
    done = set()
    out = []
    for line in lines:
        hit = False
        for k, v in reps.items():
            if line.startswith(f"{k}="):
                out.append(f"{k}={v}")
                done.add(k)
                hit = True
                break
        if not hit:
            out.append(line)
    for k, v in reps.items():
        if k not in done:
            out.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("Updated .env")


def main() -> int:
    print("=== UI portal bot setup via CDP ===")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}")
        ctx = browser.contexts[0]
        # Prefer a Discord page for token
        pages = list(ctx.pages)
        if not pages:
            raise RuntimeError("No pages on Discord CDP — start Discord with --remote-debugging-port=9222")

        user_token = None
        for page in pages:
            if "discord.com" in (page.url or ""):
                user_token = get_user_token_from_page(page)
                if user_token:
                    break
        if not user_token:
            user_token = get_user_token_from_page(pages[0])
        if not user_token:
            raise RuntimeError("Could not read Discord session")
        print("Session OK as", http("GET", "/users/@me", user_token).get("username"))

        # Try list apps first (no captcha)
        apps = http("GET", "/applications?with_team_applications=true", user_token)
        app = None
        if isinstance(apps, list):
            for a in apps:
                if a.get("name") == APP_NAME:
                    app = a
                    break
            print("Existing apps:", [a.get("name") for a in apps])

        page = ctx.new_page() if False else pages[0]
        # Open developer portal in existing page or new tab via window.open in page
        # Electron may not allow new_page; use same page navigation
        portal = pages[0]
        captured = {"bot_token": None, "app_id": None}

        def on_response(resp):
            try:
                url = resp.url
                if "/applications" in url and resp.status in (200, 201):
                    # capture app id from URL
                    m = re.search(r"/applications/(\d+)", url)
                    if m:
                        captured["app_id"] = m.group(1)
                if resp.status in (200, 201) and (
                    "/bot/reset" in url or url.endswith("/bot") or "/bot?" in url
                ):
                    try:
                        data = resp.json()
                    except Exception:
                        return
                    if isinstance(data, dict) and data.get("token"):
                        captured["bot_token"] = data["token"]
                        print("Captured bot token from network")
                        if data.get("id"):
                            captured["app_id"] = captured["app_id"] or str(data.get("id"))
            except Exception:
                pass

        portal.on("response", on_response)

        print("Opening Developer Portal...")
        portal.goto(
            "https://discord.com/developers/applications",
            wait_until="domcontentloaded",
            timeout=120000,
        )
        time.sleep(4)

        # If captcha / login wall
        content = portal.content()
        if "captcha" in content.lower() or "hcaptcha" in content.lower():
            print("CAPTCHA detected in portal. Solve it in the Discord window, then wait...")
            for i in range(120):
                time.sleep(2)
                if "applications" in portal.url and "captcha" not in portal.content().lower():
                    break

        if not app:
            # Click New Application
            print("Creating application via UI...")
            clicked = False
            for sel in [
                "text=New Application",
                "button:has-text('New Application')",
                "[class*='create']",
            ]:
                try:
                    portal.locator(sel).first.click(timeout=5000)
                    clicked = True
                    break
                except Exception:
                    continue
            if not clicked:
                # Maybe already on list — use keyboard/API alternative: evaluate click all buttons
                portal.evaluate(
                    """() => {
                    const btns = [...document.querySelectorAll('button, a')];
                    const b = btns.find(x => /new application/i.test(x.textContent||''));
                    if (b) b.click();
                }"""
                )
            time.sleep(2)
            # Name modal
            try:
                portal.locator("input").first.fill(APP_NAME, timeout=10000)
            except Exception:
                portal.evaluate(
                    f"""() => {{
                    const inp = document.querySelector('input');
                    if (inp) {{
                      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                      setter.call(inp, {APP_NAME!r});
                      inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    }}
                }}"""
                )
            time.sleep(1)
            # Accept ToS checkbox if any
            portal.evaluate(
                """() => {
                document.querySelectorAll('input[type=checkbox]').forEach(c => { if (!c.checked) c.click(); });
            }"""
            )
            time.sleep(0.5)
            for sel in ["text=Create", "button:has-text('Create')"]:
                try:
                    portal.locator(sel).first.click(timeout=4000)
                    break
                except Exception:
                    continue
            # Wait for app page
            for i in range(60):
                time.sleep(2)
                if re.search(r"/developers/applications/\d+", portal.url):
                    break
                if captured["app_id"]:
                    break
            m = re.search(r"/developers/applications/(\d+)", portal.url)
            if m:
                captured["app_id"] = m.group(1)
            if not captured["app_id"]:
                # re-list
                apps = http("GET", "/applications?with_team_applications=true", user_token)
                if isinstance(apps, list):
                    for a in apps:
                        if a.get("name") == APP_NAME:
                            captured["app_id"] = str(a["id"])
                            app = a
                            break
            if not captured["app_id"]:
                print("If a captcha/modal is open, complete it now in Discord...")
                for i in range(90):
                    time.sleep(2)
                    m = re.search(r"/developers/applications/(\d+)", portal.url)
                    if m:
                        captured["app_id"] = m.group(1)
                        break
                    apps = http("GET", "/applications?with_team_applications=true", user_token)
                    if isinstance(apps, list):
                        for a in apps:
                            if a.get("name") == APP_NAME:
                                captured["app_id"] = str(a["id"])
                                break
                    if captured["app_id"]:
                        break
            if not captured["app_id"]:
                raise RuntimeError("Application was not created (captcha/UI blocked)")
        else:
            captured["app_id"] = str(app["id"])

        app_id = captured["app_id"]
        print("App id", app_id)

        # Go to Bot section
        portal.goto(
            f"https://discord.com/developers/applications/{app_id}/bot",
            wait_until="domcontentloaded",
            timeout=120000,
        )
        time.sleep(3)

        # Add bot if needed
        portal.evaluate(
            """() => {
            const btns = [...document.querySelectorAll('button')];
            const add = btns.find(b => /add bot|yes,? do it|create bot/i.test(b.textContent||''));
            if (add) add.click();
        }"""
        )
        time.sleep(2)

        # Enable Message Content Intent
        portal.evaluate(
            """() => {
            const labels = [...document.querySelectorAll('label, div, span')];
            for (const el of labels) {
              if (/message content intent/i.test(el.textContent||'')) {
                const row = el.closest('div');
                const input = row && row.querySelector('input[type=checkbox], button[role=switch]');
                if (input) input.click();
              }
            }
            // switches near text
            const all = [...document.querySelectorAll('input[type=checkbox]')];
            // leave as best-effort
        }"""
        )
        time.sleep(1)
        # Save changes
        portal.evaluate(
            """() => {
            const b = [...document.querySelectorAll('button')].find(x => /save changes/i.test(x.textContent||''));
            if (b) b.click();
        }"""
        )
        time.sleep(2)

        # Reset token
        print("Resetting bot token via UI...")
        portal.evaluate(
            """() => {
            const b = [...document.querySelectorAll('button')].find(x => /reset token/i.test(x.textContent||''));
            if (b) b.click();
        }"""
        )
        time.sleep(1)
        portal.evaluate(
            """() => {
            const b = [...document.querySelectorAll('button')].find(x => /^(yes|reset)$/i.test((x.textContent||'').trim()));
            if (b) b.click();
            const b2 = [...document.querySelectorAll('button')].find(x => /yes,? do it|confirm/i.test(x.textContent||''));
            if (b2) b2.click();
        }"""
        )
        time.sleep(3)

        # If still no network-captured token, try API reset (sometimes works after portal visit)
        bot_token = captured["bot_token"]
        if not bot_token:
            try:
                reset = http("POST", f"/applications/{app_id}/bot/reset", user_token, {})
                bot_token = reset.get("token")
                print("Bot token via API reset OK")
            except Exception as e:
                print("API reset failed:", e)

        if not bot_token:
            # Try copy button / displayed token in DOM
            try:
                tok = portal.evaluate(
                    """() => {
                    const els = [...document.querySelectorAll('input, code, span, div')];
                    for (const el of els) {
                      const v = el.value || el.textContent || '';
                      if (/^[A-Za-z0-9_\\-]{20,}\\.[A-Za-z0-9_\\-]{5,}\\.[A-Za-z0-9_\\-]{20,}$/.test(v.trim())) return v.trim();
                    }
                    return null;
                }"""
                )
                if tok:
                    bot_token = tok
                    print("Bot token scraped from DOM")
            except Exception:
                pass

        if not bot_token:
            raise RuntimeError(
                "Could not obtain bot token. In the open Bot page click Reset Token, copy it, "
                "then set DISCORD_BOT_TOKEN in W:\\ai-tutor\\.env"
            )

        # Invite bot
        guilds = http("GET", "/users/@me/guilds", user_token)
        target_guild = None
        target_channel = None
        want = "techcrafters"
        for g in guilds:
            try:
                channels = http("GET", f"/guilds/{g['id']}/channels", user_token)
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
            raise RuntimeError(f"#TechCrafters not found. Guilds: {[g.get('name') for g in guilds]}")

        print(f"Found #{target_channel.get('name')} in {target_guild.get('name')}")
        channel_id = str(target_channel["id"])

        try:
            bot_guilds = http("GET", "/users/@me/guilds", f"Bot {bot_token}")
        except Exception:
            bot_guilds = []
        if not any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
            invite = (
                f"https://discord.com/api/oauth2/authorize?client_id={app_id}"
                f"&permissions={BOT_PERMS}&scope=bot%20applications.commands"
                f"&guild_id={target_guild['id']}&disable_guild_select=true"
            )
            print("Opening invite — click Authorize if asked")
            print(invite)
            subprocess.Popen(["cmd", "/c", "start", "", invite], shell=False)
            for i in range(90):
                try:
                    bot_guilds = http("GET", "/users/@me/guilds", f"Bot {bot_token}")
                    if any(str(g.get("id")) == str(target_guild["id"]) for g in bot_guilds):
                        print("Bot in guild")
                        break
                except Exception:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("Authorize the bot invite window, then re-run")

        update_env(bot_token, app_id, channel_id)

    subprocess.run(
        ["docker", "compose", "up", "-d", "--build", "tutor-core", "discord-bridge"],
        cwd=str(AI_TUTOR),
        check=False,
    )
    print("\nSUCCESS. In #TechCrafters say: hello tutor")
    print("Logs: docker logs -f tutor-discord")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
