"""Google Calendar tools: what's on, add an event, remove one."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from .core import parse_when
from .registry import tool


@tool("calendar_agenda", "What's on the user's Google Calendar: today, the next few days, or events matching "
      "some words. Use for 'what's on today', 'am I free Friday', 'when is the Gemini session'.",
      params={"days": "How many days to show, starting today (1 = today)",
              "query": "Words to search event titles for, optional (searches the next 60 days)",
              "start": "Start day in plain words ('friday', 'tomorrow'), optional"}, group="calendar")
async def calendar_agenda(rt: Any, days: int = 1, query: str = "", start: str = "") -> str:
    cal = rt.calendar
    if query:
        begin = datetime.now(cal.tz) - timedelta(days=1)
        events = await cal.events(begin, begin + timedelta(days=61), query=query)
        return ("\n".join(e.line() for e in events) or f"Nothing matching '{query}' in the next two months.")
    day0 = None
    if start:
        dt = parse_when(start)
        if dt is None:
            return f"Couldn't understand the day '{start}'."
        day0 = dt.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=cal.tz)
    events = await cal.agenda(days, day0)
    first = day0 or datetime.now(cal.tz)
    span = f"{first:%a %d %b}" + (f" + {days - 1} day(s)" if days > 1 else "")
    if not events:
        return f"Calendar, {span}: nothing scheduled."
    return f"Calendar, {span}:\n" + "\n".join(e.line() for e in events)


@tool("add_calendar_event", "Add an event to the user's own Google Calendar (no guests are invited, nobody is "
      "emailed). Use for 'put the GSA session on my calendar Friday 4pm'.",
      params={"title": "Event title", "when": "Start in plain words: 'friday 4pm', 'tomorrow 10:30'",
              "minutes": "Length in minutes, optional", "location": "Where, optional",
              "notes": "Description, optional", "all_day": "true for an all-day event"}, group="calendar")
async def add_calendar_event(rt: Any, title: str, when: str, minutes: int = 0, location: str = "",
                             notes: str = "", all_day: bool = False) -> str:
    dt = parse_when(when)
    if dt is None:
        return f"Couldn't understand the time '{when}'. Nothing added."
    ev = await rt.calendar.add(title, dt, minutes, location, notes, all_day)
    rt.memory.set("calendar.last_added", {"id": ev.id, "title": ev.title})
    return f"Added to your calendar: {ev.line()}" + (f" ({ev.link})" if ev.link else "")


ID_TAG = re.compile(r"\s*\[id:([^\]]+)\]\s*$")


async def _find_event(rt: Any, which: str):  # noqa: ANN202
    which = (which or "").strip()
    tagged = ID_TAG.search(which)
    if tagged:
        return tagged.group(1), ID_TAG.sub("", which)
    last = rt.memory.get("calendar.last_added") or {}
    if which.lower() in {"", "last", "that", "it", "the last one"} and last:
        return last["id"], last["title"]
    cal = rt.calendar
    begin = datetime.now(cal.tz) - timedelta(days=1)
    events = await cal.events(begin, begin + timedelta(days=61), query=which)
    if not events:
        return None, None
    return events[0].id, events[0].line()


def _remove_preview(rt: Any, event: str = "", **_: Any) -> str:
    return f"Delete calendar event: {ID_TAG.sub('', event) or 'the one I just added'}"


async def _pin_event(rt: Any, args: dict) -> dict:
    """Find the event before asking, so the yes/no names exactly what will be deleted."""
    try:
        eid, label = await _find_event(rt, args.get("event", "last"))
    except Exception:  # noqa: BLE001
        return args
    if eid:
        args["event"] = f"{label} [id:{eid}]"
    return args


@tool("remove_calendar_event", "Delete an event from the user's own Google Calendar, by title words, "
      "or 'last' for the one Havoc just added. Always asks first.",
      params={"event": "Words from the event title, or 'last'"}, confirm=True, preview=_remove_preview,
      prepare=_pin_event, group="calendar")
async def remove_calendar_event(rt: Any, event: str = "last") -> str:
    eid, label = await _find_event(rt, event)
    if not eid:
        return f"No upcoming event matching '{event}'."
    await rt.calendar.delete(eid)
    return f"Deleted from your calendar: {label}"
