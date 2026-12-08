"""Round 3: post everywhere, scheduled posts, WhatsApp to one person, WhatsApp draft mode,
Google Calendar, social drafts."""
import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from havoc.brain.agent import pin_draft_links, route_groups
from havoc.config import CalendarCfg, WhatsAppCfg
from havoc.connectors.gcalendar import CalendarError, GoogleCalendar
from havoc.connectors.whatsapp_client import WhatsAppClient, WhatsAppError, normalize_phone, share_link
from havoc.tools.registry import REGISTRY


# ---------------------------------------------------------------- helpers
def test_normalize_phone():
    assert normalize_phone("98450 12345") == "919845012345"
    assert normalize_phone("098450-12345") == "919845012345"
    assert normalize_phone("+1 (415) 555-0100") == "14155550100"
    assert normalize_phone("919845012345") == "919845012345"
    with pytest.raises(WhatsAppError):
        normalize_phone("12345")


def test_share_link_is_official_click_to_chat():
    assert share_link("Hi all & welcome!", "919845012345") == \
        "https://wa.me/919845012345?text=Hi%20all%20%26%20welcome%21"
    assert share_link("Hi").startswith("https://wa.me/?text=")


def test_draft_links_are_pinned_and_never_called_sent():
    link = share_link("Session at 4", "919845012345")
    reply = pin_draft_links("Sent it to Riya, Sir: https://wa.me/123?text=retyped", [link])
    assert link in reply and "retyped" not in reply
    assert "Nothing's sent yet" in reply


def test_routing_reaches_new_tools():
    assert {"posting", "discord"} <= route_groups("announce the workshop everywhere")
    assert "calendar" in route_groups("what's on my calendar friday")
    assert "social" in route_groups("write a linkedin caption for the session")
    assert "whatsapp" in route_groups("text her on whatsapp")


# ---------------------------------------------------------------- WhatsApp
async def test_wa_send_draft_mode_needs_no_bridge(make_rt):
    rt = make_rt()
    rt.cfg.whatsapp.send_mode = "draft"
    rt.current_channel = "phone"  # no browser pops up for phone turns

    async def boom(*a, **k):
        raise AssertionError("bridge must not be used in draft mode")
    rt.whatsapp.send = boom
    out = await REGISTRY.call(rt, "wa_send", {"message": "Workshop at 4 in the seminar hall!"})
    assert "https://wa.me/?text=Workshop%20at%204" in out
    assert "Press Send" in out
    assert rt.post_log == []  # nothing actually went out
    assert not rt.whatsapp.configured  # reading needs the bridge


async def test_wa_send_falls_back_to_a_link_when_bridge_is_down(make_rt):
    rt = make_rt()

    async def down(*a, **k):
        raise WhatsAppError("The WhatsApp bridge isn't running. Start it with start.bat.")
    rt.whatsapp.send = down
    out = await REGISTRY.call(rt, "wa_send", {"message": "Form closes tonight"})
    assert out.startswith("Nothing was sent") and "https://wa.me/?text=Form%20closes%20tonight" in out


async def test_wa_message_to_saved_contact(make_rt):
    rt = make_rt()
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/status":
            return httpx.Response(200, json={"connected": True})
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "id": "M1"})
    rt.whatsapp = WhatsAppClient(WhatsAppCfg(), transport=httpx.MockTransport(handler))
    out = await REGISTRY.call(rt, "save_contact", {"name": "Riya", "phone": "98450 12345"})
    assert "+919845012345" in out
    out = await REGISTRY.call(rt, "wa_message", {"to": "riya", "message": "Slides by 6?"})
    assert seen == [{"chat": "919845012345@s.whatsapp.net", "text": "Slides by 6?"}]
    assert "Riya (+919845012345)" in out
    assert rt.post_log == ["whatsapp"]
    # undo reaches DMs too
    assert rt.whatsapp.sent[-1] == ("919845012345@s.whatsapp.net", "M1")


async def test_wa_message_unknown_person_asks_for_number(make_rt):
    rt = make_rt()
    out = await REGISTRY.call(rt, "wa_message", {"to": "Arjun", "message": "hi"})
    assert out.startswith("ERROR") and "don't have a WhatsApp number for 'Arjun'" in out


# ---------------------------------------------------------------- announce
async def test_announce_posts_to_both_and_reports_each(make_rt):
    rt = make_rt()
    calls = []

    async def dpost(channel, text, files=None):
        calls.append(("discord", channel, text))
        return f"Posted in #{channel} as Tanmay"

    async def wsend(group, text, files=None):
        calls.append(("whatsapp", group, text))
        raise WhatsAppError("No group like 'gsa'.")
    rt.discord.post, rt.whatsapp.send = dpost, wsend
    out = await REGISTRY.call(rt, "announce", {"message": "Gemini workshop tomorrow, 4pm!"})
    assert calls[0] == ("discord", "general", "Gemini workshop tomorrow, 4pm!")
    assert calls[1][0] == "whatsapp"
    assert "Discord: Posted in #general" in out and "WhatsApp FAILED" in out
    assert rt.post_log == ["discord"]


async def test_announce_through_the_agent_posts_once(make_rt):
    rt = make_rt([{"tool": "announce", "args": {"message": "Booster session moved to 5pm", "platforms": "both"}},
                  "Posted on both, Sir."])
    posted = []

    async def dpost(channel, text, files=None):
        posted.append("d")
        return "Posted in #general"

    async def wsend(group, text, files=None):
        posted.append("w")
        return "Sent to GSA."
    rt.discord.post, rt.whatsapp.send = dpost, wsend
    reply = await rt.ask("announce on discord and whatsapp that the booster session moved to 5pm")
    assert posted == ["d", "w"]
    assert "Sir" in reply


# ---------------------------------------------------------------- scheduled posts
async def test_schedule_send_and_cancel(make_rt):
    rt = make_rt()
    sent = []

    async def dpost(channel, text, files=None):
        sent.append((channel, text))
        return f"Posted in #{channel}"
    rt.discord.post = dpost
    out = await REGISTRY.call(rt, "schedule_post", {"when": "in 2 hours", "message": "Reminder: submit reports",
                                                    "platform": "discord", "channel": "announcements"})
    assert out.startswith("Scheduled post #1")
    out2 = await REGISTRY.call(rt, "schedule_post", {"when": "in 3 hours", "message": "Second one", "platform": "both"})
    assert "#2" in out2 and "Discord + WhatsApp" in out2
    listing = await REGISTRY.call(rt, "list_scheduled_posts", {})
    assert "#1" in listing and "#2" in listing

    from havoc.tools.posting import send_due_posts
    assert await send_due_posts(rt) == []  # not due yet
    done = await send_due_posts(rt, now=time.time() + 2.5 * 3600)
    assert [p["id"] for p, _ in done] == [1]
    assert sent == [("announcements", "Reminder: submit reports")]
    assert rt.memory.scheduled_posts("sent")[0]["id"] == 1

    assert "Cancelled scheduled post #2" in await REGISTRY.call(rt, "cancel_scheduled_post", {"post": "#2"})
    assert await send_due_posts(rt, now=time.time() + 5 * 3600) == []
    assert "No pending" in await REGISTRY.call(rt, "cancel_scheduled_post", {"post": "2"})


async def test_schedule_refuses_the_past_and_nonsense(make_rt):
    rt = make_rt()
    assert "isn't in the future" in await REGISTRY.call(rt, "schedule_post", {"when": "yesterday 9am", "message": "x"})
    assert "Couldn't understand" in await REGISTRY.call(rt, "schedule_post", {"when": "when pigs fly", "message": "x"})
    assert rt.memory.scheduled_posts() == []


async def test_scheduler_notifies_failures(make_rt):
    from havoc.scheduler import Scheduler
    rt = make_rt()
    notes = []

    async def notify(title, body, speak=None):
        notes.append((title, body))
    rt.notify = notify

    async def down(*a, **k):
        raise RuntimeError("Discord bot is down")
    rt.discord.post = down
    rt.memory.add_scheduled_post(time.time() - 1, "discord_post", {"channel": "general", "message": "hi"}, "Discord: hi")
    await Scheduler(rt).check_scheduled_posts()
    assert notes and "needs you" in notes[0][0]
    assert rt.memory.scheduled_posts("failed")


async def test_scheduled_api(phone_rt_client):
    rt, c = phone_rt_client
    pid = rt.memory.add_scheduled_post(time.time() + 600, "wa_send", {"message": "x"}, "WhatsApp: x")
    assert c.get("/api/scheduled").json()[0]["id"] == pid
    assert c.delete(f"/api/scheduled/{pid}").json() == {"ok": True}
    assert c.get("/api/scheduled").json() == []


@pytest.fixture
def phone_rt_client(make_rt, tmp_path):
    from fastapi.testclient import TestClient

    from havoc.server.app import create_app
    from havoc.server.auth import Gate
    rt = make_rt()
    return rt, TestClient(create_app(rt, Gate(rt.cfg.server, secret_file=tmp_path / "s")),
                          base_url="http://127.0.0.1:7777")


# ---------------------------------------------------------------- calendar
TZ = ZoneInfo("Asia/Kolkata")


def _calendar(handler, enabled=True):
    return GoogleCalendar(CalendarCfg(enabled=enabled), "me@gmail.com", "client.json",
                          token_getter=lambda: "TOKEN", transport=httpx.MockTransport(handler))


async def test_calendar_agenda_and_add():
    requests = []

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        assert req.headers["Authorization"] == "Bearer TOKEN"
        if req.method == "GET":
            return httpx.Response(200, json={"items": [
                {"id": "a", "summary": "GSA Booster session", "location": "Seminar hall",
                 "start": {"dateTime": "2026-12-09T16:00:00+05:30"}, "end": {"dateTime": "2026-12-09T17:00:00+05:30"}},
                {"id": "b", "summary": "Holiday", "start": {"date": "2026-12-09"}, "end": {"date": "2026-12-10"}},
                {"id": "c", "status": "cancelled", "summary": "gone", "start": {"date": "2026-12-09"}},
            ]})
        body = json.loads(req.content)
        return httpx.Response(200, json={"id": "new1", "htmlLink": "https://calendar.google.com/e/new1", **body})

    cal = _calendar(handler)
    events = await cal.agenda(1, datetime(2026, 12, 9, tzinfo=TZ))
    assert [e.title for e in events] == ["GSA Booster session", "Holiday"]
    assert events[0].line() == "Wed 09 Dec 16:00-17:00 GSA Booster session @ Seminar hall"
    assert "(all day)" in events[1].line()
    assert requests[0].url.params["singleEvents"] == "true"

    ev = await cal.add("Gemini workshop", datetime(2026, 12, 11, 16, 0), 90, "Lab 3")
    sent = json.loads(requests[-1].content)
    assert requests[-1].url.params["sendUpdates"] == "none"
    assert "attendees" not in sent  # never invites anyone
    assert sent["start"]["dateTime"].startswith("2026-12-11T16:00:00+05:30")
    assert sent["end"]["dateTime"].startswith("2026-12-11T17:30:00+05:30")
    assert ev.id == "new1"


async def test_calendar_errors_are_plain():
    cal = _calendar(lambda r: httpx.Response(401), enabled=True)
    with pytest.raises(CalendarError, match="login-calendar"):
        await cal.agenda(1)
    off = _calendar(lambda r: httpx.Response(200, json={}), enabled=False)
    with pytest.raises(CalendarError, match="isn't set up"):
        await off.agenda(1)


async def test_calendar_tools_and_briefing(make_rt):
    rt = make_rt()
    created = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            created.update(json.loads(req.content))
            return httpx.Response(200, json={"id": "e9", **created})
        if req.method == "DELETE":
            created["deleted"] = req.url.path
            return httpx.Response(204)
        return httpx.Response(200, json={"items": [
            {"id": "e9", "summary": "Booster session", "start": {"dateTime": "2026-12-09T16:00:00+05:30"},
             "end": {"dateTime": "2026-12-09T17:00:00+05:30"}}]})
    rt.calendar = _calendar(handler)
    out = await REGISTRY.call(rt, "add_calendar_event", {"title": "Booster session", "when": "tomorrow 4pm"})
    assert out.startswith("Added to your calendar") and created["summary"] == "Booster session"
    agenda = await REGISTRY.call(rt, "calendar_agenda", {"query": "booster"})
    assert "Booster session" in agenda

    from havoc.tools.core import gather_briefing
    brief = await gather_briefing(rt)
    assert "Calendar today:" in brief and "Booster session" in brief

    # Deleting always asks first, and the question names the real event.
    rt.llm.script = [{"tool": "remove_calendar_event", "args": {"event": "booster"}}]
    q = await rt.ask("remove the booster session from my calendar")
    assert "Delete it?" in q and "Booster session" in q and "[id:" not in q
    done = await rt.ask("yes")
    assert done.startswith("Done") and created["deleted"].endswith("/events/e9")


# ---------------------------------------------------------------- social
async def test_social_draft_appends_his_hashtags_only(make_rt):
    rt = make_rt(completer=lambda p: "Ran a Gemini workshop for 60 first-years today. Best questions came from the back row.")
    rt.cfg.social.hashtags = ["GoogleStudentAmbassador", "#TeamGemini", "#TeamGemini"]
    out = await REGISTRY.call(rt, "draft_social_post", {"about": "Gemini workshop, 60 first-years", "platform": "insta"})
    assert out.startswith("Instagram draft (not posted")
    assert out.rstrip().endswith("#GoogleStudentAmbassador #TeamGemini")


# ---------------------------------------------------------------- settings
def test_new_settings_validate(cfg, tmp_path, monkeypatch):
    import havoc.config as mc
    from havoc import settings
    monkeypatch.setattr(mc, "HOME", tmp_path)
    assert settings.apply({"fields": {"whatsapp.send_mode": "draft", "calendar.enabled": "true",
                                      "social.hashtags": "#GSA, #TeamGemini"}})
    data = settings.read_config_yaml()
    assert data["whatsapp"]["send_mode"] == "draft" and data["calendar"]["enabled"] is True
    assert data["social"]["hashtags"] == ["#GSA", "#TeamGemini"]
    with pytest.raises(settings.SettingsError):
        settings.apply({"fields": {"whatsapp.send_mode": "selfbot"}})
