import random

from havoc.voice.acks import NORMAL, SASSY, AckDeck, _pool
from havoc.voice.wake import match_wake

WAKE = ["havoc", "havok", "havic", "havick"]


def test_bare_wake_word_is_detected():
    for heard in ["Havoc.", "Hey Havoc!", "havok", "Okay, Havic?"]:
        woke, rest = match_wake(heard, WAKE)
        assert woke, heard
        assert len(rest.split()) < 2


def test_no_repeats_within_a_deck_and_never_back_to_back():
    deck = AckDeck(sass=1, rng=random.Random(7))
    size = len(_pool(1))
    lines = [deck.next("Sir") for _ in range(size * 5)]
    for start in range(0, len(lines), size):
        chunk = lines[start:start + size]
        assert len(set(chunk)) == size
    assert all(a != b for a, b in zip(lines, lines[1:]))


def test_sass_levels_and_address():
    assert set(_pool(0)) == set(NORMAL)
    assert set(_pool(3)) == set(SASSY)
    assert set(SASSY) <= set(_pool(2))
    line = AckDeck(sass=0, rng=random.Random(1))
    assert all("{addr}" not in line.next("Boss") for _ in range(len(NORMAL)))


def test_what_whisper_invents_from_noise_is_ignored():
    from havoc.voice.wake import is_noise
    for heard in ["havoc, havoc, havoc, havoc", "Thank you for watching!", "Thank you very much.",
                  "Dun dun dun dun dun dun.", "you", "..."]:
        assert is_noise(heard, WAKE), heard
    for heard in ["what tasks do I have", "yes", "okay", "send it", "Havoc"]:
        assert not is_noise(heard, WAKE), heard


def test_follow_ups_without_the_wake_word_are_limited_and_cannot_post_unasked(make_rt):
    import numpy as np

    from havoc.voice.loop import MAX_FOLLOW_UPS, VoiceLoop
    v = VoiceLoop.__new__(VoiceLoop)
    v.rt = make_rt()
    v.cfg, v._emit, v.state, v.followups = v.rt.cfg.voice, lambda ev: None, "idle", 0
    seen = []

    def turn(command):
        seen.append(v.rt.unwoken)
        v.say("ok")

    v._turn = turn
    v.say = lambda text: None
    v.stt = type("S", (), {"transcribe": lambda self, a: "what is next"})()
    v._wake(play=False)
    for _ in range(MAX_FOLLOW_UPS + 2):
        if v.state == "listening":
            v._handle_utterance(np.zeros(10, dtype=np.float32))
    assert seen == [True] * MAX_FOLLOW_UPS and v.state == "idle"


import pytest  # noqa: E402


@pytest.mark.asyncio
async def test_speech_without_the_wake_word_needs_a_yes_before_posting(make_rt):
    sent = []

    async def send(group, text, files=None):
        sent.append(text)
        return "Sent."

    rt = make_rt([{"tool": "wa_send", "args": {"message": "hello all"}}])
    rt.whatsapp.send = send
    rt.unwoken = True
    reply = await rt.ask("whatsapp the group hello all", channel="voice")
    assert sent == [] and "Send it?" in reply
    await rt.ask("yes", channel="voice")
    assert [m.lower() for m in sent] == ["hello all"]
