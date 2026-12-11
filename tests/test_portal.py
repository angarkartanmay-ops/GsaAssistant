"""The ambassador portal: your score and deadlines come straight off the pages, never guessed."""
import pytest

from havoc.connectors.dashboard_browser import DashboardBrowser, PageDump
from havoc.tools.dashboard import parse_portal, sync_dashboard

BASE = "https://portal.example.com"


def page(path, text, links=()):
    return PageDump(BASE + path, "Portal", text, list(links))


HOME = page("/", "Tanmay\nYour Tasks\nBooster\nSide Quest", [
    ("Leaderboard", BASE + "/leaderboard"), ("About", BASE + "/about"),
    ("Continue", BASE + "/tasks/a"), ("Continue", BASE + "/tasks/b"), ("Continue", BASE + "/tasks/c"),
    ("Continue", BASE + "/tasks/d"), ("Continue", BASE + "/tasks/e"), ("My Score", BASE + "/my-score")])
SCORE = page("/my-score", "Tanmay\n|\nSome College\nCURRENT BADGE\n300\nTOTAL SCORE\n#4737 Nat. Rank\nTask Breakdown")
QUEST = page("/tasks/e", "Back to Tasks\nSide Quest IRL\nBooster Task\nUp to 500 Points (250 entries)\n"
                         "Bring entries.\nLast date for entries: 15 December 2026.\nSubmission Forms")
REEL = page("/tasks/a", "Back to Tasks\nContent Creation\nMandatory Task\nUp to 600 Points\nMake a reel.")


def test_every_task_page_and_the_score_page_are_read_but_not_the_leaderboard():
    urls = DashboardBrowser._follow(HOME, 8, {HOME.url})
    assert urls[0] == BASE + "/my-score"
    assert {BASE + f"/tasks/{x}" for x in "abcde"} <= set(urls)
    assert BASE + "/leaderboard" not in urls and BASE + "/about" not in urls


def test_score_rank_points_and_deadline_come_from_the_pages():
    got = parse_portal([HOME, SCORE, REEL, QUEST])
    assert got["stats"] == "Your total score: 300 pts, national rank #4737"
    quest = next(t for t in got["tasks"] if t["title"] == "Side Quest IRL")
    assert quest["due"] == "2026-12-15" and quest["points"] == "up to 500" and quest["kind"] == "Booster"
    assert next(t for t in got["tasks"] if t["title"] == "Content Creation")["due"] is None


def test_other_dashboards_still_go_to_the_model():
    assert parse_portal([page("/", "Some other tracker\nTask: write report")]) is None


@pytest.mark.asyncio
async def test_tasks_gone_from_the_portal_are_closed_and_done_stays_done(make_rt):
    rt = make_rt()
    rt.memory.upsert_task("dashboard", "old", "Last month's brief")
    rt.memory.upsert_task("local", "mine", "My own task")
    pages = [HOME, SCORE, REEL, QUEST]

    async def read():
        return pages

    rt.dashboard.read = read
    await sync_dashboard(rt)
    assert sorted(t.title for t in rt.memory.tasks()) == ["Content Creation", "My own task", "Side Quest IRL"]
    reel = next(t for t in rt.memory.tasks() if t.title == "Content Creation")
    rt.memory.set_task_status(reel.id, "done")
    await sync_dashboard(rt)
    assert "Content Creation" not in [t.title for t in rt.memory.tasks()]


@pytest.mark.asyncio
async def test_a_page_that_failed_to_load_closes_nothing(make_rt):
    rt = make_rt(completer=lambda p: '{"tasks": [], "stats": null}')
    rt.memory.upsert_task("dashboard", "k", "Still real")

    async def read():
        return [page("/", "Loading...")]

    rt.dashboard.read = read
    await sync_dashboard(rt)
    assert [t.title for t in rt.memory.tasks()] == ["Still real"]


def test_each_task_keeps_its_own_points_in_what_the_model_reads():
    from havoc.tools.dashboard import portal_summary
    home = page("/", "Your Tasks\nMONTH'S BRIEF\nMake It Happen Night\nHost a night.\nContinue")
    understanding = page("/tasks/d", "Back to Tasks\nProduct Understanding\nMandatory Task\nUp to 750 Points\n"
                                     "Introduce one student.\nTask Parameters & Scoring\nKEY PARAMETERS\n"
                                     "Minimum 10 participants\nMaximum Points\nUp to 750 Points")
    pages = [home, SCORE, understanding, QUEST]
    text = portal_summary(parse_portal(pages), pages)
    block = text.split("TASK: Product Understanding")[1].split("TASK:")[0]
    assert "up to 750" in block and "500" not in block and "Minimum 10 participants" in block
    assert "Make It Happen Night" in text and "#4737" in text and len(text) < 3500


@pytest.mark.asyncio
async def test_a_link_found_on_a_page_is_not_a_draft(make_rt):
    rt = make_rt([{"tool": "dashboard_page", "args": {}}, "Your score is 300."])
    rt.memory.set("dashboard_text", "GSA Chatbot: https://wa.me/919217374178?text=Hi")
    reply = await rt.ask("what is on my portal page?")
    assert "wa.me" not in reply and "Nothing's sent" not in reply


@pytest.mark.parametrize("question", ["What's today's date?", "what is the time", "what day is it today"])
def test_asking_the_date_does_not_trigger_a_briefing(question):
    from havoc.brain.agent import grounding_tool
    assert grounding_tool(question) is None


def test_search_skips_an_engine_that_ignores_the_topic(monkeypatch):
    from havoc.tools import web
    junk = [{"title": "Latest News today", "href": "https://news.example/latest", "body": "December 2026 headlines"}]
    good = [{"title": "Google Gemini update", "href": "https://blog.example/gemini", "body": ""}]
    monkeypatch.setattr(web, "_ddg", lambda q, n: junk)
    monkeypatch.setattr(web, "_bing", lambda q, n: good)
    monkeypatch.setattr(web, "_ddg_lite", lambda q, n: [])
    assert web.search("latest Google Gemini news December 2026")[0]["href"] == "https://blog.example/gemini"
    monkeypatch.setattr(web, "_bing", lambda q, n: junk)
    assert web.search("latest Google Gemini news December 2026") == []


@pytest.mark.asyncio
async def test_a_signed_out_read_keeps_the_last_good_data(make_rt):
    rt = make_rt(completer=lambda p: '{"tasks": [], "stats": null}')
    pages = [HOME, SCORE, REEL, QUEST]

    async def read():
        return pages

    rt.dashboard.read = read
    await sync_dashboard(rt)
    good = rt.memory.get("dashboard_text")
    pages = [page("/", "Sign in to continue")]
    with pytest.raises(RuntimeError):
        await sync_dashboard(rt)
    assert rt.memory.get("dashboard_text") == good and "#4737" in rt.memory.get("dashboard_stats")
