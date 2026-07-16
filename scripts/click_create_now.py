"""Click Create on Discord Developer Portal (name must be set)."""
from __future__ import annotations

import time

from playwright.sync_api import sync_playwright

APP = "AI Tutor TechCrafters"


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        page = None
        for ctx in browser.contexts:
            for pg in ctx.pages:
                print("page:", pg.url)
                if "developers" in (pg.url or "") or "discord.com" in (pg.url or ""):
                    page = pg
        if not page:
            page = browser.contexts[0].pages[0]

        vals = page.evaluate(
            """() => [...document.querySelectorAll('input')].map(i => ({
              type: i.type, value: i.value, ph: i.placeholder || '', vis: !!i.offsetParent
            }))"""
        )
        print("inputs before:", vals)

        # Force name into visible text input (React)
        result = page.evaluate(
            """(name) => {
              const inputs = [...document.querySelectorAll('input')].filter(i => {
                const t = (i.type || 'text').toLowerCase();
                return !['checkbox','hidden','radio','submit','button','file'].includes(t)
                  && i.offsetParent;
              });
              const inp = inputs.find(i =>
                /name/i.test(i.placeholder || '') ||
                /name/i.test(i.getAttribute('aria-label') || '') ||
                /name/i.test(i.name || '')
              ) || inputs.find(i => i.value === '' || i.value) || inputs[0];
              if (!inp) return { ok: false, reason: 'no-input' };
              inp.focus();
              const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
              const tracker = inp._valueTracker;
              if (tracker) tracker.setValue(inp.value || '');
              setter.call(inp, name);
              inp.dispatchEvent(new Event('input', { bubbles: true }));
              inp.dispatchEvent(new Event('change', { bubbles: true }));
              return { ok: inp.value === name, value: inp.value };
            }""",
            APP,
        )
        print("name set:", result)

        # Also type with Playwright for good measure
        try:
            loc = page.locator(
                'div[role="dialog"] input[type="text"], '
                'input[placeholder*="name" i], '
                'input[type="text"]'
            ).first
            loc.click(timeout=3000)
            loc.fill("")
            loc.type(APP, delay=20)
            print("typed name via playwright, value=", loc.input_value())
        except Exception as e:
            print("playwright type note:", e)

        # ToS checkboxes
        page.evaluate(
            """() => {
              document.querySelectorAll('input[type=checkbox]').forEach(c => {
                if (!c.checked) c.click();
              });
            }"""
        )
        time.sleep(0.4)

        clicked = page.evaluate(
            """() => {
              const buttons = [...document.querySelectorAll('button')];
              const labels = buttons.map(b => ({
                text: (b.textContent || '').trim().replace(/\\s+/g, ' '),
                disabled: b.disabled
              })).filter(x => x.text).slice(0, 30);
              const createBtns = buttons.filter(b =>
                /^\\s*create\\s*$/i.test((b.textContent || '').trim()) ||
                /create application/i.test(b.textContent || '')
              );
              const b = createBtns.find(x => !x.disabled) || createBtns[0];
              if (!b) return { ok: false, labels };
              b.removeAttribute('disabled');
              b.click();
              return {
                ok: true,
                text: (b.textContent || '').trim(),
                disabled: b.disabled,
                labels
              };
            }"""
        )
        print("click Create:", clicked)
        time.sleep(2)
        print("url:", page.url)

        ui = page.evaluate(
            """() => ({
              captcha: !!(
                document.querySelector('iframe[src*="hcaptcha"]') ||
                document.querySelector('iframe[src*="captcha"]') ||
                document.querySelector('[class*="captcha" i]')
              ),
              snippet: (document.body && document.body.innerText || '').slice(0, 800)
            })"""
        )
        print("captcha?", ui.get("captcha"))
        print("snippet:", (ui.get("snippet") or "")[:400])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
