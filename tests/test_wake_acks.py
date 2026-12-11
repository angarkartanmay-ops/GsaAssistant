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
