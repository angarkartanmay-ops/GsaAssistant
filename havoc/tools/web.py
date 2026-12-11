"""The web: search (DuckDuckGo, no key), reading and scraping pages, and multi-page research.

Pages are fetched fast over plain HTTP first; anything that needs JavaScript (or your login,
like the GSA portal) is rendered in HAVOC's headless browser instead. PDFs are read too.
"""
from __future__ import annotations

import asyncio
import io
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from ..connectors.gmail_imap import html_to_text
from .common import blocking
from .registry import tool

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
JS_HINTS = re.compile(r"enable javascript|requires javascript|you need to enable|<div id=\"(root|app|__next)\">\s*</div>", re.I)
MAX_PAGE_CHARS = 12000


CHALLENGE = re.compile(r"just a moment\.\.\.|performing security verification|verify you are (a )?human|"
                       r"checking your browser|attention required|captcha|suspect this request is automated", re.I)
STOP = set("the a an and or of to in on for with what when where who why how is are was were does did do "
           "about from into this that these those it its be by as at my me i you your our their latest "
           "first find tell show give".split())
# Words that match any news page: on their own they say nothing about the topic.
GENERIC = set("news latest today month week year update updates recent current new january february march april may "
              "june july august september october november december".split())


class BlockedError(RuntimeError):
    pass


def _ddg(query: str, n: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:  # older package name
        from duckduckgo_search import DDGS  # type: ignore[no-redef]
    with DDGS(timeout=10) as d:
        return list(d.text(query, max_results=n))


def _bing_target(href: str) -> str:
    """Bing wraps results in /ck/a?...&u=a1<base64 url>; unwrap to the real address."""
    m = re.search(r"[?&]u=a1([^&]+)", href)
    if "bing.com/ck/" in href and m:
        import base64
        raw = m.group(1)
        try:
            return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        except Exception:  # noqa: BLE001
            return href
    return href


def _strip_tags(s: str) -> str:
    import html as _html
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _bing(query: str, n: int) -> list[dict]:
    r = httpx.get("https://www.bing.com/search", params={"q": query, "setlang": "en"},
                  headers={"User-Agent": UA, "Accept-Language": "en"}, timeout=15, follow_redirects=True)
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', r.text, re.S):
        a = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not a:
            continue
        p = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        out.append({"title": _strip_tags(a.group(2)), "href": _bing_target(_strip_tags(a.group(1))),
                    "body": _strip_tags(p.group(1)) if p else ""})
        if len(out) >= n:
            break
    return out


def _ddg_lite(query: str, n: int) -> list[dict]:
    r = httpx.get("https://lite.duckduckgo.com/lite/", params={"q": query}, headers={"User-Agent": UA},
                  timeout=15, follow_redirects=True)
    links = re.findall(r'<a[^>]+href="(https?://[^"]+)"[^>]*class=.result-link.[^>]*>(.*?)</a>', r.text, re.S)
    snippets = re.findall(r'<td class=.result-snippet.>(.*?)</td>', r.text, re.S)
    return [{"title": _strip_tags(t), "href": h, "body": _strip_tags(snippets[i]) if i < len(snippets) else ""}
            for i, (h, t) in enumerate(links[:n])]


def keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOP}


def rank(query: str, results: list[dict]) -> list[dict]:
    """Order by how many of the query's key words a result mentions; drop ones that mention none."""
    keys = keywords(query)
    if not keys:
        return results
    scored = [(len(keys & keywords(f"{r.get('title', '')} {r.get('body', '')} {r.get('href', '')}")), i, r)
              for i, r in enumerate(results)]
    kept = [x for x in scored if x[0] > 0] or scored
    return [r for _s, _i, r in sorted(kept, key=lambda x: (-x[0], x[1]))]


def search(query: str, n: int = 5) -> list[dict]:
    """Search with whichever engine answers: the ddgs library, then Bing, then DuckDuckGo Lite.
    Results are re-ranked by keyword overlap so generic pages don't crowd out relevant ones."""
    topic = {w for w in keywords(query) - GENERIC if not w.isdigit()}
    for engine in (_ddg, _bing, _ddg_lite):
        try:
            results = [r for r in engine(query, max(n * 2, 10)) if r.get("href", "").startswith("http")]
        except Exception:  # noqa: BLE001 - next engine
            continue
        if topic:  # an engine that ignored the question is no answer at all
            results = [r for r in results
                       if topic & keywords(f"{r.get('title', '')} {r.get('body', '')} {r.get('href', '')}")]
        if results:
            return rank(query, results)[:n]
    return []


async def _wikipedia(url: str) -> tuple[str, str] | None:
    """Wikipedia blocks scraper-looking clients; its API is the polite, reliable way in."""
    m = re.match(r"https?://([a-z\-]+)(?:\.m)?\.wikipedia\.org/wiki/([^?#]+)", url)
    if not m:
        return None
    from urllib.parse import unquote
    lang, title = m.group(1), unquote(m.group(2))
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "HAVOC/1.0 (personal assistant)"}) as c:
        r = await c.get(f"https://{lang}.wikipedia.org/w/api.php", params={
            "action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": title, "format": "json"})
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", {})
    page = next(iter(pages.values()), {})
    if not page.get("extract"):
        return None
    return f"{page.get('title', title)} - Wikipedia", page["extract"]


def _main_html(page: str) -> str:
    """Keep the article, drop menus/headers/footers (Wikipedia, news and blog chrome)."""
    m = re.search(r"<(main|article)\b[^>]*>(.*?)</\1>", page, re.S | re.I)
    body = m.group(2) if m and len(m.group(2)) > 1500 else page
    return re.sub(r"<(nav|header|footer|aside|form)\b.*?</\1>", " ", body, flags=re.S | re.I)


def _normalize(url: str) -> str:
    url = url.strip().strip("<>\"'")
    return url if url.startswith(("http://", "https://")) else "https://" + url


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return "(This is a PDF; install pypdf to read it: pip install pypdf)"
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages[:40])


async def fetch_text(rt: Any, url: str, logged_in: bool = False) -> tuple[str, str]:
    """(title, text) for a URL. Plain HTTP first; the headless browser when the page needs
    JavaScript, blocks simple clients, or sits behind your login."""
    url = _normalize(url)
    use_browser = logged_in or rt.dashboard.is_dashboard_site(url)
    if not use_browser and "wikipedia.org/wiki/" in url:
        try:
            wiki = await _wikipedia(url)
            if wiki:
                return wiki
        except httpx.HTTPError:
            pass
    plain: tuple[str, str] | None = None
    if not use_browser:
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=25, headers={"User-Agent": UA}) as c:
                r = await c.get(url)
            ctype = r.headers.get("content-type", "")
            if r.status_code < 400:
                if "pdf" in ctype or url.lower().endswith(".pdf"):
                    return url, await blocking(_pdf_text, r.content)
                if "html" not in ctype:
                    return url, r.text
                text = html_to_text(_main_html(r.text))
                title = (re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I) or [None, url])[1]
                if len(text) >= 400 and not JS_HINTS.search(r.text[:20000]) and not CHALLENGE.search(title):
                    return _strip_tags(title), text
                if text.strip() and not CHALLENGE.search(title):
                    plain = (_strip_tags(title), text)
            # Too little text, a JavaScript app, or the site refused a simple client: render it.
        except httpx.HTTPError:
            pass
    try:
        dump = await rt.dashboard.render(url, logged_in=use_browser)
    except BlockedError:
        raise
    except Exception as e:  # noqa: BLE001 - browser missing or crashed: use what plain HTTP got
        if plain:
            return plain[0], plain[1] + "\n\n(Read without the browser; parts that need JavaScript may be missing.)"
        raise RuntimeError(f"Couldn't open the page in HAVOC's browser ({e}). Run `python -m playwright install chromium` "
                           "on the PC, or set dashboard.browser_path.") from e
    if CHALLENGE.search(dump.title) or (len(dump.text) < 1500 and CHALLENGE.search(dump.text)):
        raise BlockedError(f"{urlparse(url).netloc} blocks automated access (bot check). Try another source.")
    return dump.title or url, dump.for_llm(MAX_PAGE_CHARS)


async def _answer_from(rt: Any, question: str, sources: list[tuple[str, str, str]]) -> str:
    """LLM answer grounded only in the given (url, title, text) sources, with [n] citations."""
    blocks = "\n\n".join(f"[{i}] {title} ({url})\n{text[:6000]}" for i, (url, title, text) in enumerate(sources, 1))
    prompt = (f"Answer the question using ONLY the sources below. Cite them like [1], [2]. Quote exact "
              f"numbers, dates and names. If the sources don't answer it, say exactly what's missing; "
              f"never fill gaps from memory.\n\nQUESTION: {question}\n\nSOURCES:\n{blocks}")
    answer = (await rt.llm.complete(prompt, temperature=0.2)).strip()
    refs = "\n".join(f"[{i}] {url}" for i, (url, _t, _x) in enumerate(sources, 1))
    return f"{answer}\n\nSources:\n{refs}"


@tool("web_search", "Search the web; returns titles, links and snippets. Follow up with read_webpage, "
      "scrape_page or web_research for the actual content.",
      params={"query": "Search terms", "max_results": "How many results"}, group="web")
async def web_search(rt: Any, query: str, max_results: int = 5) -> str:
    results = await blocking(search, query, max(1, min(max_results, 10)))
    if not results:
        return "No results (every search engine came back empty or unreachable)."
    return "\n\n".join(f"{r.get('title')}\n{r.get('href')}\n{r.get('body', '')[:300]}" for r in results)


@tool("read_webpage", "Read any web page or PDF (JavaScript sites included) and return its text.",
      params={"url": "Full URL"}, group="web")
async def read_webpage(rt: Any, url: str) -> str:
    title, text = await fetch_text(rt, url)
    return f"{title}\n{_normalize(url)}\n\n{text[:3200]}"


@tool("scrape_page", "Scrape a web page: render it in a real browser and pull out specific facts, a table, "
      "links or prices. Set logged_in=true for pages behind the user's login (the GSA portal is automatic).",
      params={"url": "Full URL", "question": "What to extract, e.g. 'all event dates and venues' (optional)",
              "logged_in": "Use the user's signed-in browser profile"}, group="web")
async def scrape_page(rt: Any, url: str, question: str = "", logged_in: bool = False) -> str:
    url = _normalize(url)
    title, text = await fetch_text(rt, url, logged_in=logged_in)
    if not question:
        return f"{title}\n{url}\n\n{text[:3400]}"
    return await _answer_from(rt, question, [(url, title, text)])


@tool("web_research", "Research a question on the web: search, read the top pages, and answer with numbered "
      "sources. Use for anything current or factual the user asks that isn't in their own data.",
      params={"question": "What to find out", "pages": "How many pages to read (1-5)"}, group="web")
async def web_research(rt: Any, question: str, pages: int = 3) -> str:
    results = await blocking(search, question, 8)
    picked, hosts = [], set()
    for r in results:  # prefer different sites over three pages of the same one
        href = r.get("href") or ""
        host = urlparse(href).netloc
        if href and host not in hosts:
            picked.append(r)
            hosts.add(host)
        if len(picked) >= max(1, min(pages, 5)):
            break
    if not picked:
        return "The search came back empty."

    async def one(r: dict) -> tuple[str, str, str] | None:
        try:
            title, text = await asyncio.wait_for(fetch_text(rt, r["href"]), timeout=60)
            return r["href"], title or r.get("title", ""), text
        except Exception:  # noqa: BLE001 - one dead page shouldn't sink the research
            snippet = r.get("body", "")
            return (r["href"], r.get("title", ""), snippet) if snippet else None

    sources = [s for s in await asyncio.gather(*(one(r) for r in picked)) if s]
    if not sources:
        return "Couldn't read any of the results."
    return await _answer_from(rt, question, sources)
