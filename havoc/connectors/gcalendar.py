"""Google Calendar through Google's official REST API.

Read your agenda and add events to your own calendar. Sign in once with
`python -m havoc login-calendar` (same free OAuth client as mail OAuth, see README). Events are
created without guests, so adding one never emails anybody.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from ..config import CalendarCfg

API = "https://www.googleapis.com/calendar/v3"


class CalendarError(RuntimeError):
    pass


@dataclass
class Event:
    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str = ""
    link: str = ""

    def line(self) -> str:
        if self.all_day:
            when = f"{self.start:%a %d %b} (all day)"
        else:
            when = f"{self.start:%a %d %b %H:%M}-{self.end:%H:%M}"
        return f"{when} {self.title}" + (f" @ {self.location}" if self.location else "")


def _parse(raw: dict, tz: ZoneInfo) -> datetime:
    if "dateTime" in raw:
        return datetime.fromisoformat(raw["dateTime"].replace("Z", "+00:00")).astimezone(tz)
    return datetime.fromisoformat(raw["date"]).replace(tzinfo=tz)


class GoogleCalendar:
    def __init__(self, cfg: CalendarCfg, address: str, client_file: str,
                 token_getter: Optional[Callable[[], str]] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        self.cfg = cfg
        self.address = cfg.address or address
        self.client_file = client_file
        self._token_getter = token_getter
        self._http = httpx.AsyncClient(base_url=API, timeout=30, transport=transport)

    @property
    def configured(self) -> bool:
        return bool(self.cfg.enabled and self.address)

    @property
    def tz(self):  # noqa: ANN201
        try:
            return ZoneInfo(self.cfg.timezone)
        except Exception:  # noqa: BLE001 - no tz database (pip install tzdata): use the PC's own zone
            return datetime.now().astimezone().tzinfo

    async def close(self) -> None:
        await self._http.aclose()

    def _token(self) -> str:
        if self._token_getter:
            return self._token_getter()
        from .google_oauth import CALENDAR_SCOPES, OAuthError, access_token
        try:
            return access_token(self.address, self.client_file, scopes=CALENDAR_SCOPES, kind="calendar")
        except OAuthError as e:
            raise CalendarError(str(e)) from e

    async def _call(self, method: str, path: str, **kw) -> dict:
        if not self.configured:
            raise CalendarError("The calendar isn't set up. Set calendar.enabled: true in config.yaml, "
                                "then run `python -m havoc login-calendar` once.")
        token = await asyncio.to_thread(self._token)
        try:
            r = await self._http.request(method, path, headers={"Authorization": f"Bearer {token}"}, **kw)
        except httpx.HTTPError as e:
            raise CalendarError(f"Couldn't reach Google Calendar: {e}") from e
        if r.status_code == 401:
            raise CalendarError("Google rejected the calendar sign-in. Run `python -m havoc login-calendar` again.")
        if r.status_code == 403:
            raise CalendarError("Calendar access refused. Enable the Google Calendar API in your Cloud project "
                                "and sign in again with `python -m havoc login-calendar`.")
        if r.status_code >= 400:
            raise CalendarError(f"Google Calendar error {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else {}

    def _cal_path(self) -> str:
        return f"/calendars/{quote(self.cfg.calendar_id or 'primary', safe='')}/events"

    async def events(self, start: datetime, end: datetime, query: str = "", limit: int = 50) -> list[Event]:
        params = {"timeMin": start.astimezone(timezone.utc).isoformat(),
                  "timeMax": end.astimezone(timezone.utc).isoformat(),
                  "singleEvents": "true", "orderBy": "startTime", "maxResults": str(limit)}
        if query:
            params["q"] = query
        data = await self._call("GET", self._cal_path(), params=params)
        out = []
        for it in data.get("items", []):
            if it.get("status") == "cancelled" or "start" not in it:
                continue
            out.append(Event(it.get("id", ""), it.get("summary", "(no title)"), _parse(it["start"], self.tz),
                             _parse(it.get("end", it["start"]), self.tz), "date" in it["start"],
                             it.get("location", ""), it.get("htmlLink", "")))
        return out

    async def agenda(self, days: int = 1, start: Optional[datetime] = None) -> list[Event]:
        start = start or datetime.now(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        return await self.events(start, start + timedelta(days=max(1, days)))

    async def add(self, title: str, start: datetime, minutes: int = 0, location: str = "",
                  description: str = "", all_day: bool = False) -> Event:
        tzname = self.cfg.timezone or "UTC"
        if start.tzinfo is None:
            start = start.replace(tzinfo=self.tz)
        body: dict = {"summary": title}
        if location:
            body["location"] = location
        if description:
            body["description"] = description
        if all_day:
            body["start"] = {"date": start.date().isoformat()}
            body["end"] = {"date": (start.date() + timedelta(days=1)).isoformat()}
            end = start + timedelta(days=1)
        else:
            end = start + timedelta(minutes=minutes or self.cfg.default_minutes)
            body["start"] = {"dateTime": start.isoformat(), "timeZone": tzname}
            body["end"] = {"dateTime": end.isoformat(), "timeZone": tzname}
        # sendUpdates=none and no attendees: adding an event never emails anyone.
        it = await self._call("POST", self._cal_path(), params={"sendUpdates": "none"}, json=body)
        return Event(it.get("id", ""), title, start.astimezone(self.tz), end.astimezone(self.tz), all_day,
                     location, it.get("htmlLink", ""))

    async def delete(self, event_id: str) -> None:
        await self._call("DELETE", f"{self._cal_path()}/{quote(event_id, safe='')}", params={"sendUpdates": "none"})
