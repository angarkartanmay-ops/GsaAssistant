"""Round 6: web search fallbacks + ranking, scraping (JS pages, bot checks, Wikipedia), dashboard
link-following, connection health and the watchdog."""
import base64
import time

import httpx
import pytest

from havoc.connectors.dashboard_browser import DashboardBrowser, PageDump
from havoc.config import DashboardCfg
from havoc.tools import web


def test_rank_drops_off_topic_results():
    results = [
        {"title": "Google", "href": "https://www.google.com/", "body": "Search the world's information"},
        {"title": "Gemini Student Ambassador Program", "href": "https://example.org/gsa", "body": "Apply to be an ambassador"},
        {"title": "Weather", "href": "https://weather.example", "body": "Rain today"},
    ]
    ranked = web.rank("Gemini student ambassador program India", results)
    assert ranked[0]["href"] == "https://example.org/gsa"
    assert all("weather" not in r["href"] for r in ranked)


def test_bing_results_are_parsed_and_unwrapped(monkeypatch):
    target = "https://www.rvce.edu.in/events"
    wrapped = "https://www.bing.com/ck/a?!&&p=abc&u=a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=") + "&ntb=1"
    html = (f'<ol><li class="b_algo"><h2><a href="{wrapped}">RVCE <strong>Events</strong></a></h2>'
            '<div class="b_caption"><p>Workshops &amp; fests at RVCE</p></div></li>'
            '<li class="b_algo"><h2><a href="https://example.com/x">Other</a></h2></li></ol>')
    monkeypatch.setattr(web.httpx, "get", lambda *a, **k: httpx.Response(200, text=html, request=httpx.Request("GET", "https://www.bing.com")))
    out = web._bing("rvce events", 5)
    assert out[0] == {"title": "RVCE Events", "href": target, "body": "Workshops & fests at RVCE"}
    assert out[1]["href"] == "https://example.com/x"


def test_search_falls_through_engines(monkeypatch):
    def broken(q, n):
        raise RuntimeError("blocked")
    monkeypatch.setattr(web, "_ddg", broken)
    monkeypatch.setattr(web, "_bing", lambda q, n: [{"title": "RVCE", "href": "https://rvce.edu.in", "body": ""}])
    monkeypatch.setattr(web, "_ddg_lite", broken)
    assert web.search("rvce", 3)[0]["href"] == "https://rvce.edu.in"
    monkeypatch.setattr(web, "_bing", broken)
    assert web.search("rvce", 3) == []


def test_main_content_beats_menus():
    page = ("<html><header><nav>Main menu Home About</nav></header><main>" + "<p>Real article text.</p>" * 200
            + "</main><footer>Privacy Terms</footer></html>")
    text = web.html_to_text(web._main_html(page))
    assert "Real article text." in text and "Main menu" not in text and "Privacy" not in text


class FakeDash:
    def __init__(self, dump):
        self.dump = dump
        self.calls = []

    def is_dashboard_site(self, url):
        return "geministudentambassador" in url

    async def render(self, url, logged_in=False):
        self.calls.append((url, logged_in))
        return self.dump


def _rt(dump):
    class RT:
        pass
    rt = RT()
    rt.dashboard = FakeDash(dump)
    return rt


def _mock_http(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(web.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.asyncio
async def test_javascript_pages_get_rendered(monkeypatch):
    _mock_http(monkeypatch, lambda req: httpx.Response(200, headers={"content-type": "text/html"},
                                                         text='<html><title>App</title><div id="root"></div></html>'))
    rt = _rt(PageDump("https://app.example/", "App", "Rendered content " * 50, [], [[["Event", "Date"], ["Fest", "12 Dec"]]]))
    title, text = await web.fetch_text(rt, "app.example")
    assert rt.dashboard.calls == [("https://app.example", False)]
    assert "Rendered content" in text and "Fest | 12 Dec" in text  # tables come through


@pytest.mark.asyncio
async def test_portal_pages_use_the_signed_in_profile():
    rt = _rt(PageDump("https://portal.geministudentambassador.com/tasks", "Tasks", "Your tasks " * 50, []))
    await web.fetch_text(rt, "https://portal.geministudentambassador.com/tasks")
    assert rt.dashboard.calls[0][1] is True


@pytest.mark.asyncio
async def test_bot_check_pages_are_reported_not_returned(monkeypatch):
    _mock_http(monkeypatch, lambda req: httpx.Response(403, text="nope"))
    rt = _rt(PageDump("https://x.org/", "Just a moment...", "Performing security verification", []))
    with pytest.raises(web.BlockedError, match="blocks automated access"):
        await web.fetch_text(rt, "https://x.org/")


@pytest.mark.asyncio
async def test_wikipedia_uses_its_api(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["ua"] = req.headers["user-agent"]
        return httpx.Response(200, json={"query": {"pages": {"1": {"title": "Google Gemini", "extract": "Gemini is a chatbot."}}}})
    _mock_http(monkeypatch, handler)
    title, text = await web.fetch_text(_rt(None), "https://en.wikipedia.org/wiki/Gemini_(chatbot)")
    assert "api.php" in seen["url"] and "HAVOC" in seen["ua"]
    assert title == "Google Gemini - Wikipedia" and text == "Gemini is a chatbot."


@pytest.mark.asyncio
async def test_web_research_cites_only_what_it_read(make_rt, monkeypatch):
    rt = make_rt(completer=lambda p: "RVCE's tech fest is on 12 Dec [1].")
    monkeypatch.setattr(web, "search", lambda q, n: [
        {"title": "RVCE fest", "href": "https://rvce.example/fest", "body": "8th Mile fest"},
        {"title": "RVCE fest copy", "href": "https://rvce.example/fest2", "body": "same site"},
        {"title": "News", "href": "https://news.example/rvce", "body": "fest news"}])

    async def fetch(rt_, url, logged_in=False):
        return url, f"content of {url}"
    monkeypatch.setattr(web, "fetch_text", fetch)
    out = await web.web_research(rt, "when is the RVCE fest", 2)
    assert "[1] https://rvce.example/fest" in out and "[2] https://news.example/rvce" in out  # one page per site
    assert "fest2" not in out


def test_dashboard_follows_task_links_on_the_same_site():
    dump = PageDump("https://portal.example/home", "Home", "", [
        ("My Tasks", "https://portal.example/tasks"), ("Missions", "https://portal.example/missions#top"),
        ("Help", "https://portal.example/help"), ("Report form", "https://other.example/report"),
        ("Leaderboard", "https://portal.example/leaderboard")])
    links = DashboardBrowser._follow(dump, 2, {"https://portal.example/home"})
    assert links == ["https://portal.example/tasks", "https://portal.example/missions"]


def test_connection_health_reports_real_checks(make_rt):
    rt = make_rt()
    rt.cfg.gmail.address, rt.cfg.gmail.app_password = "me@gmail.com", "x" * 16
    assert rt._checked("gmail", True, "me@gmail.com") == {"ok": True, "detail": "me@gmail.com"}
    rt.memory.set("health.gmail", {"ok": False, "detail": "Login failed: invalid credentials", "ts": time.time()})
    assert rt._checked("gmail", True, "x") == {"ok": False, "detail": "Login failed: invalid credentials"}
    rt.memory.set("health.gmail", {"ok": True, "detail": "", "ts": time.time() - 600})
    assert rt._checked("gmail", True, "x")["detail"] == "checked 10 min ago"


@pytest.mark.asyncio
async def test_watchdog_alerts_on_break_and_recovery(make_rt):
    from havoc.scheduler import Scheduler
    rt = make_rt()
    alerts = []

    async def notify(title, body, speak=None):
        alerts.append((title, bool(speak)))
    rt.notify = notify
    states = iter([
        {"gmail": {"ok": True, "detail": "ok"}, "discord": {"ok": False, "detail": "no token"}},
        {"gmail": {"ok": False, "detail": "Login failed"}, "discord": {"ok": False, "detail": "no token"}},
        {"gmail": {"ok": False, "detail": "Login failed"}, "discord": {"ok": False, "detail": "no token"}},
        {"gmail": {"ok": True, "detail": "ok"}, "discord": {"ok": False, "detail": "no token"}},
    ])

    async def status():
        return next(states)
    rt.connector_status = status
    s = Scheduler(rt)
    for _ in range(4):
        await s.watchdog()
    assert alerts == [("Mail needs attention", True), ("Mail is back", False)]  # once each; never-set-up Discord ignored


def test_inbox_questions_use_the_general_digest():
    from havoc.brain.agent import grounding_tool
    assert grounding_tool("what's in my inbox today?") == "mail_digest"
    assert grounding_tool("any GSA mail?") == "gsa_mail_digest"


@pytest.mark.asyncio
async def test_links_in_a_question_are_read_first(make_rt, monkeypatch):
    rt = make_rt(["The second quote is by J.K. Rowling."])
    read = []

    async def scrape(rt_, url, question="", logged_in=False):
        read.append(url)
        return "Quote 2: It is our choices... by J.K. Rowling"
    monkeypatch.setattr(rt.agent.registry.tools["scrape_page"], "func", scrape)
    reply = await rt.ask("Read https://quotes.toscrape.com/js/ and tell me who wrote the second quote.")
    assert read == ["https://quotes.toscrape.com/js/"] and "Rowling" in reply
    sent = rt.llm.calls[0]["messages"]
    assert any(m["role"] == "tool" and "Rowling" in m["content"] for m in sent)


@pytest.mark.asyncio
async def test_links_meant_for_posting_are_not_scraped(make_rt, monkeypatch):
    rt = make_rt([{"tool": "wa_send", "args": {"message": "Form: https://forms.gle/abc"}}, "Sent, Sir."])
    read = []

    async def scrape(rt_, url, question="", logged_in=False):
        read.append(url)
        return ""
    monkeypatch.setattr(rt.agent.registry.tools["scrape_page"], "func", scrape)

    async def send(group, text, files=None):
        return "Sent."
    rt.whatsapp.send = send
    await rt.ask("post https://forms.gle/abc in the WA group")
    assert read == []
