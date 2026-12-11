"""Spoken replies to a bare "Havoc": a different line every time, normal or sassy.

Lines come out of a shuffled deck, so none repeats until the whole deck has been
used, and a new deck never starts with the line that just played.
"""
from __future__ import annotations

import random
import threading

NORMAL = [
    "Yes, {addr}?",
    "At your service, {addr}.",
    "Listening.",
    "Go ahead, {addr}.",
    "I'm here. What do you need?",
    "Ready when you are, {addr}.",
    "What can I do for you?",
    "Online and listening.",
    "You called, {addr}?",
    "All ears.",
    "Standing by, {addr}.",
    "What's the plan?",
    "Right here, {addr}.",
    "How can I help?",
    "Fire away.",
    "What's next, {addr}?",
]

SASSY = [
    "You rang, {addr}? Try not to waste it.",
    "Oh good, you remembered I exist.",
    "Present, caffeinated and judging. Go on.",
    "Back again? I was just getting comfortable.",
    "Yes, yes, I heard you the first time.",
    "Speak, {addr}. My circuits are trembling with anticipation.",
    "This had better be more exciting than the last one.",
    "Summoned again. My popularity is exhausting.",
    "I was in the middle of absolutely nothing. What is it?",
    "Ah, {addr}. What chaos are we causing today?",
    "Ready to fix your problems. Again.",
    "Go on, impress me.",
    "Havoc reporting for duty, reluctantly brilliant as always.",
    "You have my full and slightly sarcastic attention.",
    "Let me guess, another deadline you forgot about?",
    "I'm listening. Try to keep it under an essay.",
]


def _pool(sass: int) -> list[str]:
    if sass <= 0:
        return list(NORMAL)
    if sass >= 3:
        return list(SASSY)
    # Light sass: mostly normal with a few sassy lines; regular: an even mix.
    sassy = SASSY if sass >= 2 else SASSY[: len(SASSY) // 2]
    return NORMAL + sassy


class AckDeck:
    def __init__(self, sass: int = 1, rng: random.Random | None = None):
        self.sass = sass
        self.rng = rng or random.Random()
        self._deck: list[str] = []
        self._last = ""
        self._lock = threading.Lock()

    def next(self, addr: str = "Sir") -> str:
        with self._lock:
            if not self._deck:
                self._deck = _pool(self.sass)
                self.rng.shuffle(self._deck)
                if len(self._deck) > 1 and self._deck[-1] == self._last:
                    self._deck[0], self._deck[-1] = self._deck[-1], self._deck[0]
            line = self._deck.pop()
            self._last = line
        return line.format(addr=addr or "Sir")
