"""Drafts for GSA content tasks: LinkedIn and Instagram captions, X posts.

Havoc only drafts these. Public posts go out from your own accounts, by you: a post on your
LinkedIn or Instagram is your public voice, so it's never automated.
"""
from __future__ import annotations

from typing import Any

from ..brain.antislop import polish
from ..brain.persona import draft_rules
from .registry import tool

STYLE = {
    "linkedin": "A LinkedIn post: a strong first line, 3 to 6 short paragraphs or lines, first person, "
                "specific about what happened and what people learned. Up to two emoji.",
    "instagram": "An Instagram caption: a punchy hook line, 2 to 4 short lines, a call to action if one fits. "
                 "A few fitting emoji are fine.",
    "x": "A post for X: under 270 characters, one clear hook, at most one emoji.",
    "whatsapp": "A WhatsApp status or message: short, friendly, one or two emoji at most.",
}


def _platform(p: str) -> str:
    p = (p or "linkedin").strip().lower()
    if p.startswith("insta") or p == "ig":
        return "instagram"
    if p in {"twitter", "tweet", "x"}:
        return "x"
    return p if p in STYLE else "linkedin"


@tool("draft_social_post", "Draft a LinkedIn post, Instagram caption or X post about the user's GSA work "
      "(an event, a workshop, a content task). Only drafts; the user posts it himself.",
      params={"about": "What happened: the event, numbers, people, links, everything the user said",
              "platform": "linkedin (default), instagram or x"}, group="social")
async def draft_social_post(rt: Any, about: str, platform: str = "linkedin") -> str:
    plat = _platform(platform)
    tags = list(dict.fromkeys(t if t.startswith("#") else f"#{t}" for t in rt.cfg.social.hashtags if t.strip()))
    mentions = [m if m.startswith("@") else f"@{m}" for m in rt.cfg.social.mentions if m.strip()]
    if plat == "x":
        tags = tags[:2]
    prompt = (f"{STYLE[plat]}\n\nWrite it from these facts only:\n{about}\n\n"
              "Don't add hashtags; they're appended separately.")
    text = (await rt.llm.complete(prompt, system=draft_rules(rt.cfg), temperature=0.7)).strip()
    text = await polish(text, rt.llm, draft_rules(rt.cfg))
    tail = " ".join(mentions + tags)
    if tail:
        text = f"{text.rstrip()}\n\n{tail}"
    return (f"{plat.title()} draft (not posted; copy it into the app and post it yourself):\n\n{text}")
