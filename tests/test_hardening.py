"""Regressions: actions running without a real yes, mail/messages reaching the wrong person,
web pages driving the local server, and times parsed wrongly."""
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from havoc.brain.agent import YES_RE
from havoc.connectors.whatsapp_client import WhatsAppError
from havoc.server.app import create_app
from havoc.tools.core import parse_when
from havoc.tools.registry import REGISTRY
from havoc.tools.system import shell_needs_confirm


@pytest.mark.parametrize("command", [
    "Get-ChildItem | Remove-Item -Recurse -Force", "Get-Date\nRemove-Item x", "echo (Remove-Item x)",
    "dir | del", "where.exe x & calc", "Get-Process | Stop-Process", "ls | % { rm $_ }",
    "ipconfig /release", "dir env:", "Get-ChildItem Env:", "echo $env:GMAIL_APP_PASSWORD", "lsass-dump",
])
def test_shell_command_that_can_change_or_leak_asks_first(make_rt, command):
    assert shell_needs_confirm(make_rt(), command=command)


@pytest.mark.parametrize("command", [
    "Get-Process", "Get-Process | Select -First 5", "Get-ChildItem | Sort-Object Length | Format-Table",
    "ipconfig", "ipconfig /all", "tasklist | findstr chrome", "whoami", "nvidia-smi", "ping google.com",
])
def test_read_only_shell_command_runs_straight_away(make_rt, command):
    assert not shell_needs_confirm(make_rt(), command=command)


def test_shell_does_not_inherit_secrets(monkeypatch):
    from havoc.tools.system import shell_env
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "y")
    env = shell_env()
    assert "GMAIL_APP_PASSWORD" not in env and "DISCORD_BOT_TOKEN" not in env and "PATH" in {k.upper() for k in env}


@pytest.mark.parametrize("text", ["yes", "Yes.", "yes please", "send it", "ok, send it", "go ahead",
                                  "yeah do it", "yes sir", "run it", "delete it", "confirm"])
def test_clear_yes_executes(text):
    assert YES_RE.match(text)


@pytest.mark.parametrize("text", ["ok but change the time to 6pm", "send it to Riya instead",
                                  "post it tomorrow instead", "yes, but fix the typo first",
                                  "go back, that's wrong", "sure, after the meeting"])
def test_yes_with_a_change_does_not_execute(text):
    assert not YES_RE.match(text)


@pytest.mark.parametrize("name", ["a&calc", "x|y", r"C:\Users\Public\evil.bat", "../evil"])
@pytest.mark.asyncio
async def test_open_app_refuses_shell_syntax_and_paths(make_rt, name, monkeypatch):
    launched = []
    monkeypatch.setattr("havoc.tools.system._launch", launched.append)
    out = await REGISTRY.call(make_rt(), "open_app", {"name": name})
    assert launched == [] and "Can't" in out


@pytest.mark.parametrize("path", ["/api/settings", "/api/restart", "/api/upload", "/api/voice", "/api/connect/phone"])
def test_other_websites_cannot_post_to_the_local_server(make_rt, path, monkeypatch):
    # Never let this test reach the real Tailscale, even if the guard regresses.
    monkeypatch.setattr("havoc.tailscale.enable_phone_access", lambda port, say=print: "")
    client = TestClient(create_app(make_rt()), base_url="http://127.0.0.1:7777")
    for origin in ("https://evil.example", "https://evil.tail999.ts.net", "null"):
        r = client.post(path, content=b"{}", headers={"origin": origin, "content-type": "text/plain"})
        assert r.status_code == 403, (path, origin, r.status_code)


def test_own_pages_can_still_post(make_rt):
    client = TestClient(create_app(make_rt()), base_url="http://127.0.0.1:7777")
    r = client.post("/api/settings", json={}, headers={"origin": "http://127.0.0.1:7777"})
    assert r.status_code == 200


def test_new_contact_never_copies_a_similar_names_number(make_rt):
    m = make_rt().memory
    m.save_contact("riya", phone="+911111111111")
    m.save_contact("ri", email="ri@x.com")
    assert m.contact("ri")["phone"] == ""


def test_contact_lookup_matches_whole_words_only(make_rt):
    m = make_rt().memory
    m.save_contact("samir khan", phone="+912222222222")
    assert m.contact("sam") is None
    assert m.contact("samir")["name"] == "samir khan"
    m.save_contact("samir rao", phone="+913333333333")
    assert m.contact("samir") is None  # two people: ask, don't guess


def test_forget_nothing_deletes_nothing(make_rt):
    m = make_rt().memory
    m.remember("fact one")
    assert m.forget("  ") == 0 and m.facts() == ["fact one"]


@pytest.mark.asyncio
async def test_ambiguous_whatsapp_group_is_not_guessed(make_rt):
    rt = make_rt()

    async def groups():
        return [{"id": "1@g.us", "name": "GSA India"}, {"id": "2@g.us", "name": "GSA Campus"}]

    rt.whatsapp.groups = groups
    with pytest.raises(WhatsAppError, match="GSA India.*GSA Campus"):
        await rt.whatsapp.find_group("gsa")
    assert (await rt.whatsapp.find_group("gsa campus"))["id"] == "2@g.us"


def _mailer(make_rt):
    rt = make_rt()
    sent = []
    rt.gmail.cfg.address, rt.gmail.cfg.app_password = "me@x.com", "pw"
    rt.gmail.send = lambda msg: sent.append((msg["To"], msg["Cc"], msg["Bcc"]))
    return rt, sent


@pytest.mark.asyncio
async def test_naming_a_cc_address_keeps_the_saved_recipient(make_rt):
    rt, sent = _mailer(make_rt)
    rt.memory.save_contact("riya", email="riya@college.edu")
    rt.current_request = "email riya the report and cc priya@college.edu"
    await REGISTRY.call(rt, "send_email", {"to": "riya@college.edu", "cc": "priya@college.edu",
                                           "subject": "s", "body": "b"})
    assert sent == [("riya@college.edu", "priya@college.edu", None)]
    sent.clear()
    await REGISTRY.call(rt, "send_email", {"to": "riya@college.edu", "subject": "s", "body": "b"})
    assert sent == [("riya@college.edu", None, None)]


@pytest.mark.asyncio
async def test_made_up_address_is_never_mailed(make_rt):
    rt, sent = _mailer(make_rt)
    rt.current_request = "email the POC that the report is done"
    out = await REGISTRY.call(rt, "send_email", {"to": "poc@made-up.com", "subject": "s", "body": "b"})
    assert sent == [] and "poc@made-up.com" in out


@pytest.mark.asyncio
async def test_address_given_earlier_in_the_chat_is_accepted(make_rt):
    rt, sent = _mailer(make_rt)
    rt.memory.add_message("user", "the POC is poc@real.com", "text")
    rt.current_request = "email the POC that the report is done"
    await REGISTRY.call(rt, "send_email", {"to": "poc@real.com", "subject": "s", "body": "b"})
    assert sent == [("poc@real.com", None, None)]


@pytest.mark.parametrize("phrase,hour,minute", [
    ("tomorrow at 9", 9, 0), ("tomorrow 9", 9, 0), ("next monday", 9, 0), ("6:30 this evening", 18, 30),
    ("tonight at 8", 20, 0), ("at 6", 18, 0), ("tomorrow night 10", 22, 0), ("tomorrow morning 6", 6, 0),
("tomorrow 9am", 9, 0), ("5 pm tomorrow", 17, 0),
])
def test_times_are_read_the_way_you_mean_them(phrase, hour, minute):
    d = parse_when(phrase)
    assert (d.hour, d.minute) == (hour, minute), f"{phrase!r} -> {d}"


def test_relative_times_are_untouched():
    d = parse_when("in 2 hours")
    assert abs((d - datetime.now()).total_seconds() - 7200) < 60


@pytest.mark.asyncio
async def test_long_overdue_post_is_held_not_sent(make_rt):
    from havoc.tools.posting import send_due_posts
    rt = make_rt()
    posted = []

    async def post(channel, text, files=None):
        posted.append(text)
        return "Posted"

    rt.discord.post = post
    old = rt.memory.add_scheduled_post(time.time() - 86400, "discord_post",
                                       {"channel": "general", "message": "Session at 5pm today"}, "s")
    rt.memory.add_scheduled_post(time.time() - 60, "discord_post", {"channel": "general", "message": "fresh"}, "s")
    done = await send_due_posts(rt)
    assert posted == ["fresh"]
    held = next(result for p, result in done if p["id"] == old)
    assert held.startswith("Nothing was sent") and "Session at 5pm today" in held


def test_push_to_talk_stays_listening_after_cutting_off_speech(make_rt):
    from havoc.voice.loop import VoiceLoop
    v = VoiceLoop.__new__(VoiceLoop)
    v.state, v._emit = "idle", lambda ev: None
    v.cfg = make_rt().cfg.voice

    class Interrupted:
        def speak(self, *a, **kw):
            v._set_state("listening")  # what trigger() does while we're mid-sentence

    v.tts = Interrupted()
    v.say("hello there")
    assert v.state == "listening"


def test_only_one_reply_is_on_the_speakers_at_a_time(make_rt, monkeypatch):
    """Overlapping sd.play() calls crashed the process; replies must take turns."""
    import threading

    import numpy as np

    from havoc.voice.tts import TTS
    tts = TTS(make_rt().cfg.voice)
    active, peak = [0], [0]

    def play(sd, audio, sr, on_level, device):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        active[0] -= 1
        return not tts.stop_event.is_set()

    monkeypatch.setattr(tts, "synth", lambda text: (np.zeros(10, dtype=np.float32), 24000))
    monkeypatch.setattr(tts, "_play", play)
    threads = [threading.Thread(target=tts.speak, args=("One. Two. Three.",)) for _ in range(5)]
    for t in threads:
        t.start()
        time.sleep(0.02)
    for t in threads:
        t.join()
    assert peak[0] == 1 and not tts.speaking
