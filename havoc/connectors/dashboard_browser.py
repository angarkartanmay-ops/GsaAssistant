"""A real (headless) browser for HAVOC: reads the GSA ambassador web app with your signed-in
profile, and renders any web page for scraping, including JavaScript-heavy sites.

`login()` opens a visible window once so you can sign in with Google. The session is stored
in data/browser-profile, so later reads run headless. If Google refuses to sign in inside
an automated browser, set dashboard.cdp_url and start your normal Chrome/Edge with
--remote-debugging-port=9222; Havoc then reads tabs from your real, logged-in browser.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ..config import DashboardCfg

log = logging.getLogger("havoc.dashboard")

EXTRACT_JS = r"""
() => {
  const main = document.querySelector('main') || document.body;
  const links = [...document.querySelectorAll('a[href]')]
     .map(a => [a.innerText.trim().replace(/\s+/g,' '), a.href])
     .filter(([t, h]) => t && t.length < 120 && !h.startsWith('javascript'))
     .slice(0, 80);
  const clean = (t) => (t || '').trim().replace(/\s+/g, ' ');
  const tables = [...document.querySelectorAll('table')].slice(0, 8).map(t =>
     [...t.querySelectorAll('tr')].slice(0, 40).map(r =>
        [...r.querySelectorAll('th,td')].slice(0, 10).map(c => clean(c.innerText).slice(0, 120))
     ).filter(r => r.some(Boolean)));
  return { title: document.title, url: location.href, text: main.innerText, links, tables };
}
"""

# Links on the dashboard worth following to find more tasks.
TASKY = re.compile(r"task|mission|activit|challenge|report|submission|event|campaign|assignment|score|point", re.I)
# Other people's scores: long, and a small model reports the top one as yours.
OTHERS = re.compile(r"leader", re.I)
SIGN_IN_HOSTS = ("accounts.google.com",)


@dataclass
class PageDump:
    url: str
    title: str
    text: str
    links: list[tuple[str, str]]
    tables: list[list[list[str]]] = field(default_factory=list)

    def for_llm(self, max_chars: int = 9000) -> str:
        links = "\n".join(f"- {t}: {h}" for t, h in self.links[:60])
        tables = ""
        for i, t in enumerate(self.tables[:5], 1):
            tables += f"\nTABLE {i}:\n" + "\n".join(" | ".join(r) for r in t[:30]) + "\n"
        return f"PAGE: {self.title} ({self.url})\n\n{self.text[:max_chars]}\n{tables}\nLINKS:\n{links}"


def _dump(d: dict) -> PageDump:
    return PageDump(d["url"], d["title"], d["text"], [tuple(x) for x in d["links"]], d.get("tables") or [])


class DashboardError(RuntimeError):
    pass


class DashboardBrowser:
    def __init__(self, cfg: DashboardCfg):
        self.cfg = cfg
        # A browser profile can only be open once: dashboard reads, scraping with your login and
        # the sign-in window take turns.
        self._profile_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.url)

    async def _context(self, pw, headless: bool):
        if self.cfg.cdp_url:
            browser = await pw.chromium.connect_over_cdp(self.cfg.cdp_url)
            return browser, browser.contexts[0] if browser.contexts else await browser.new_context()
        Path(self.cfg.profile_dir).mkdir(parents=True, exist_ok=True)
        kwargs = dict(user_data_dir=self.cfg.profile_dir, headless=headless,
                      viewport={"width": 1366, "height": 900},
                      args=["--disable-blink-features=AutomationControlled"])
        channel = self.cfg.browser_channel if self.cfg.browser_channel != "chromium" else None
        if self.cfg.browser_path:
            kwargs["executable_path"] = self.cfg.browser_path
            channel = None
        try:
            ctx = await pw.chromium.launch_persistent_context(channel=channel, **kwargs)
        except Exception as e:  # noqa: BLE001  - channel browser not installed
            log.warning("Could not launch %s (%s); using bundled Chromium", channel, e)
            ctx = await pw.chromium.launch_persistent_context(**kwargs)
        return None, ctx

    async def login(self) -> None:
        """Open a visible browser on the dashboard and wait until the user closes it."""
        if not self.cfg.url:
            raise DashboardError("Set dashboard.url in config.yaml first.")
        from playwright.async_api import async_playwright
        async with self._profile_lock, async_playwright() as pw:
            _, ctx = await self._context(pw, headless=False)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(self.cfg.url)
            print("Sign in to the ambassador dashboard in the window, then close it.")
            await ctx.wait_for_event("close", timeout=0)

    async def read(self) -> list[PageDump]:
        if not self.configured:
            raise DashboardError("Dashboard URL isn't set. Add dashboard.url to config.yaml, then run "
                                 "`python -m havoc login-dashboard` once to sign in.")
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise DashboardError("Playwright isn't installed: pip install playwright") from e
        dumps: list[PageDump] = []
        async with self._profile_lock, async_playwright() as pw:
            browser, ctx = await self._context(pw, headless=True)
            try:
                page = await ctx.new_page()
                urls = [self.cfg.url, *self.cfg.extra_urls]
                seen: set[str] = set()
                while urls:
                    url = urls.pop(0)
                    if url in seen:
                        continue
                    seen.add(url)
                    dump = await self._load(page, url, must_be_signed_in=True)
                    dumps.append(dump)
                    if len(dumps) == 1:  # the main page: also follow its task-like links
                        urls += self._follow(dump, self.cfg.follow_links, seen)
                await page.close()
            finally:
                if browser is None:
                    await ctx.close()
        return dumps

    @staticmethod
    def _follow(dump: PageDump, limit: int, seen: set[str]) -> list[str]:
        host = urlparse(dump.url).netloc
        out: list[str] = []
        # Your own score page first, so it's never the one that falls off the limit.
        for text, href in sorted(dump.links, key=lambda x: "score" not in f"{x[0]} {x[1]}".lower()):
            clean = href.split("#")[0]
            if len(out) >= limit:
                break
            label = f"{text} {urlparse(clean).path}"
            if (urlparse(clean).netloc == host and clean not in seen and clean not in out
                    and TASKY.search(label) and not OTHERS.search(label)):
                out.append(clean)
        return out

    async def _load(self, page, url: str, must_be_signed_in: bool = False) -> PageDump:  # noqa: ANN001
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_load_state("networkidle", timeout=self.cfg.wait_ms + 8000)
        except Exception:  # noqa: BLE001 - pages that never go idle (chat widgets, polling)
            pass
        await page.wait_for_timeout(min(self.cfg.wait_ms, 2500))
        if must_be_signed_in and any(h in page.url for h in SIGN_IN_HOSTS):
            raise DashboardError("The dashboard wants a fresh Google sign-in. Press 'Sign in on this PC' in "
                                 "Connections (or run `python -m havoc login-dashboard`).")
        return _dump(await page.evaluate(EXTRACT_JS))

    def is_dashboard_site(self, url: str) -> bool:
        return bool(self.cfg.url) and urlparse(url).netloc == urlparse(self.cfg.url).netloc

    async def render(self, url: str, logged_in: bool = False) -> PageDump:
        """Render any page in a headless browser (JavaScript runs, so modern sites work).
        logged_in=True uses your signed-in HAVOC browser profile, for pages behind your login."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise DashboardError("Playwright isn't installed: pip install playwright") from e
        if logged_in:
            async with self._profile_lock, async_playwright() as pw:
                browser, ctx = await self._context(pw, headless=True)
                try:
                    page = await ctx.new_page()
                    return await self._load(page, url, must_be_signed_in=self.is_dashboard_site(url))
                finally:
                    if browser is None:
                        await ctx.close()
        async with async_playwright() as pw:
            channel = self.cfg.browser_channel if self.cfg.browser_channel != "chromium" else None
            try:
                if self.cfg.browser_path:
                    browser = await pw.chromium.launch(headless=True, executable_path=self.cfg.browser_path)
                else:
                    browser = await pw.chromium.launch(headless=True, channel=channel)
            except Exception:  # noqa: BLE001 - channel browser not installed
                browser = await pw.chromium.launch(headless=True)
            try:
                ctx = await browser.new_context(viewport={"width": 1366, "height": 900}, user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"))
                # Text is all we need: skip images, media and fonts for speed.
                await ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in
                                ("image", "media", "font") else r.continue_())
                page = await ctx.new_page()
                return await self._load(page, url)
            finally:
                await browser.close()
