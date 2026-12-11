"""Post everywhere at once, and post later.

announce: the same message to the batch Discord and the GSA WhatsApp group in one go.
schedule_post: queue a Discord post, WhatsApp message or announcement for a set time; the
scheduler sends it then and tells you how it went.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Optional

from .common import prepare_message, resolve_attachments
from .core import parse_when
from .registry import REGISTRY, tool

ATTACH_HELP = "Inbox file names to attach (from 'Attached files'), or 'latest'. Optional."
PLATFORMS = {"both": ("discord", "whatsapp"), "all": ("discord", "whatsapp"), "everywhere": ("discord", "whatsapp"),
             "discord": ("discord",), "whatsapp": ("whatsapp",), "wa": ("whatsapp",)}


def _platforms(value: str) -> tuple[str, ...]:
    key = (value or "both").strip().lower().replace(" ", "")
    if key in PLATFORMS:
        return PLATFORMS[key]
    found = tuple(p for p in ("discord", "whatsapp") if p in key or (p == "whatsapp" and "wa" in key))
    return found or PLATFORMS["both"]


def _announce_confirm(rt: Any, platforms: str = "both", **_: Any) -> bool:
    want = _platforms(platforms)
    return (("discord" in want and rt.cfg.safety.confirm_discord_post)
            or ("whatsapp" in want and rt.cfg.safety.confirm_whatsapp_send and not rt.whatsapp.draft_mode))


def _announce_preview(rt: Any, message: str = "", platforms: str = "both", channel: str = "", group: str = "",
                      attachments: Optional[list[str]] = None, **_: Any) -> str:
    where = []
    want = _platforms(platforms)
    if "discord" in want:
        where.append(f"Discord #{(channel or rt.cfg.discord.default_channel).lstrip('#')}")
    if "whatsapp" in want:
        where.append(f"WhatsApp '{group or rt.cfg.whatsapp.group_name}'")
    files = f"\n[+ {', '.join(attachments)}]" if attachments else ""
    return f"{' + '.join(where)}:\n{message}{files}"


@tool("announce", "Post the SAME announcement to the batch Discord channel AND the GSA WhatsApp group in one go "
      "(or just one of them). Use for 'announce', 'post everywhere', 'send to both'. Write it as the user.",
      params={"message": "Exact text to post", "platforms": "both (default), discord or whatsapp",
              "channel": "Discord channel, optional (defaults to the usual one)",
              "group": "WhatsApp group, optional (defaults to the GSA group)", "attachments": ATTACH_HELP},
      confirm=_announce_confirm, preview=_announce_preview,
      prepare=lambda rt, args: prepare_message(rt, args), group="posting")
async def announce(rt: Any, message: str, platforms: str = "both", channel: str = "", group: str = "",
                   attachments: Optional[list[str]] = None) -> str:
    resolve_attachments(attachments)  # refuse bad names before anything goes out
    results: list[str] = []
    for platform in _platforms(platforms):
        if platform == "discord":
            out = await REGISTRY.call(rt, "discord_post", {"channel": channel or rt.cfg.discord.default_channel,
                                                           "message": message, "attachments": attachments or []})
            results.append(("Discord: " + out) if not out.startswith("ERROR") else f"Discord FAILED: {out[7:]}")
        else:
            out = await REGISTRY.call(rt, "wa_send", {"message": message, "group": group,
                                                      "attachments": attachments or []})
            results.append(("WhatsApp: " + out) if not out.startswith("ERROR") else f"WhatsApp FAILED: {out[7:]}")
    return "\n".join(results)


# ---------- scheduled posts ----------

SCHEDULABLE = {"discord": "discord_post", "whatsapp": "wa_send", "both": "announce"}


def _schedule_confirm(rt: Any, platform: str = "both", **_: Any) -> bool:
    return _announce_confirm(rt, platform)


def _schedule_preview(rt: Any, when: str = "", message: str = "", platform: str = "both", channel: str = "",
                      group: str = "", attachments: Optional[list[str]] = None, **_: Any) -> str:
    dt = parse_when(when)
    at = f"{dt:%a %d %b, %H:%M}" if dt else when
    return f"At {at}, " + _announce_preview(rt, message, platform, channel, group, attachments)


def _kind(platform: str) -> str:
    want = _platforms(platform)
    return "both" if len(want) == 2 else want[0]


@tool("schedule_post", "Schedule a Discord post, WhatsApp group message, or both, to go out automatically at a "
      "later time ('post this at 6pm', 'announce it tomorrow 9am'). Write the message as the user.",
      params={"when": "Plain words: 'today 6pm', 'tomorrow 9am', 'in 2 hours'", "message": "Exact text to post",
              "platform": "both (default), discord or whatsapp", "channel": "Discord channel, optional",
              "group": "WhatsApp group, optional", "attachments": ATTACH_HELP},
      confirm=_schedule_confirm, preview=_schedule_preview,
      prepare=lambda rt, args: prepare_message(rt, args), group="posting")
async def schedule_post(rt: Any, when: str, message: str, platform: str = "both", channel: str = "",
                        group: str = "", attachments: Optional[list[str]] = None) -> str:
    dt = parse_when(when)
    if dt is None:
        return f"Couldn't understand the time '{when}'. Nothing scheduled."
    if dt.timestamp() < time.time() + 30:
        return f"'{when}' is {dt:%d %b %H:%M}, which isn't in the future. Nothing scheduled."
    files = resolve_attachments(attachments)
    names = [f.name for f in files]  # pin the exact files now ('latest' would change by then)
    kind = _kind(platform)
    tool_name = SCHEDULABLE[kind]
    if tool_name == "discord_post":
        args = {"channel": channel or rt.cfg.discord.default_channel, "message": message, "attachments": names}
        where = f"Discord #{args['channel'].lstrip('#')}"
    elif tool_name == "wa_send":
        args = {"message": message, "group": group, "attachments": names}
        where = f"WhatsApp '{group or rt.cfg.whatsapp.group_name}'"
    else:
        args = {"message": message, "platforms": "both", "channel": channel, "group": group, "attachments": names}
        where = "Discord + WhatsApp"
    summary = f"{where}: {message[:80]}" + ("..." if len(message) > 80 else "")
    pid = rt.memory.add_scheduled_post(dt.timestamp(), tool_name, args, summary)
    extra = f" with {len(names)} file(s)" if names else ""
    return f"Scheduled post #{pid} for {dt:%a %d %b, %H:%M} to {where}{extra}. Say 'cancel scheduled post {pid}' to stop it."


@tool("list_scheduled_posts", "List posts and announcements queued to go out later.", group="posting")
async def list_scheduled_posts(rt: Any) -> str:
    rows = rt.memory.scheduled_posts()
    if not rows:
        return "No scheduled posts."
    return "\n".join(f"#{p['id']} {datetime.fromtimestamp(p['due_ts']):%a %d %b %H:%M}: {p['summary']}" for p in rows)


@tool("cancel_scheduled_post", "Cancel a scheduled post by its number, or 'all'.",
      params={"post": "The scheduled post number, or 'all'"}, group="posting")
async def cancel_scheduled_post(rt: Any, post: str) -> str:
    rows = rt.memory.scheduled_posts()
    if str(post).strip().lower() == "all":
        for p in rows:
            rt.memory.finish_scheduled_post(p["id"], "cancelled")
        return f"Cancelled {len(rows)} scheduled post(s)." if rows else "Nothing was scheduled."
    num = "".join(c for c in str(post) if c.isdigit())
    if not num:
        return "Which one? Give the number from the scheduled list."
    if rt.memory.finish_scheduled_post(int(num), "cancelled"):
        return f"Cancelled scheduled post #{num}. It won't go out."
    return f"No pending scheduled post #{num}."


LATE_LIMIT_S = 3 * 3600  # PC was off for longer than this: ask instead of posting old news


async def send_due_posts(rt: Any, now: Optional[float] = None) -> list[tuple[dict, str]]:
    """Called by the scheduler: send every post whose time has come. Returns (post, result) pairs."""
    done: list[tuple[dict, str]] = []
    for p in rt.memory.due_scheduled_posts(now):
        if not rt.memory.finish_scheduled_post(p["id"], "sending"):
            continue  # cancelled or picked up elsewhere in the meantime
        late = (now or time.time()) - p["due_ts"]
        if late > LATE_LIMIT_S:
            due = datetime.fromtimestamp(p["due_ts"])
            result = (f"Nothing was sent: this was due {due:%a %d %b %H:%M} but HAVOC wasn't running then. "
                      f"Ask me to post it if it's still current: {p['args'].get('message', '')}")
            rt.memory.set_scheduled_post(p["id"], "missed", result)
            done.append((p, result))
            continue
        prev = getattr(rt, "current_channel", "text")
        rt.current_channel = "scheduled"  # no browser windows popping up for a timed send
        try:
            result = await REGISTRY.call(rt, p["tool"], p["args"])
        finally:
            rt.current_channel = prev
        failed = result.startswith("ERROR") or "FAILED" in result or result.startswith("Nothing was sent")
        rt.memory.set_scheduled_post(p["id"], "failed" if failed else "sent", result)
        done.append((p, result))
    return done
