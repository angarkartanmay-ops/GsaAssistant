"""Background jobs: new GSA mail, dashboard changes, WhatsApp alerts, reminders, scheduled posts,
morning briefing."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

from .tools.common import blocking

log = logging.getLogger("havoc.scheduler")


class Scheduler:
    def __init__(self, rt: Any):
        self.rt = rt
        self.cfg = rt.cfg
        self.tasks: list[asyncio.Task] = []

    def start(self) -> None:
        self.tasks = [
            asyncio.create_task(self._every(30, self.check_reminders)),
            asyncio.create_task(self._every(30, self.check_scheduled_posts, delay=15)),
            asyncio.create_task(self._every(self.cfg.scheduler.poll_minutes * 60, self.check_mail, delay=20)),
            asyncio.create_task(self._every(120, self.check_whatsapp, delay=40)),
            asyncio.create_task(self._every(self.cfg.dashboard.refresh_minutes * 60, self.check_dashboard, delay=90)),
            asyncio.create_task(self._every(30, self.check_briefing)),
            asyncio.create_task(self._every(600, self.watchdog, delay=180)),
        ]

    async def _every(self, seconds: float, fn, delay: float = 0) -> None:  # noqa: ANN001
        await asyncio.sleep(delay)
        while True:
            try:
                await fn()
            except Exception as e:  # noqa: BLE001
                log.debug("%s failed: %s", fn.__name__, e)
            await asyncio.sleep(seconds)

    async def check_reminders(self) -> None:
        for rid, _ts, text in self.rt.memory.due_reminders():
            self.rt.memory.finish_reminder(rid)
            await self.rt.notify("Reminder", text, speak=f"{self.cfg.assistant.address_as}, a reminder: {text}")

    async def check_scheduled_posts(self) -> None:
        from .tools.posting import send_due_posts
        for post, result in await send_due_posts(self.rt):
            ok = not (result.startswith("ERROR") or "FAILED" in result or result.startswith("Nothing was sent"))
            title = f"Scheduled post #{post['id']} " + ("went out" if ok else "needs you")
            speak = None if ok else f"{self.cfg.assistant.address_as}, scheduled post {post['id']} didn't go out. Details are on screen."
            await self.rt.notify(title, result[:400], speak=speak)

    def _health(self, name: str, ok: bool, detail: str = "") -> None:
        """Outcome of the last real check of a connection (read by connector_status and the watchdog)."""
        self.rt.memory.set(f"health.{name}", {"ok": ok, "detail": detail[:200], "ts": time.time()})

    async def check_mail(self) -> None:
        if not self.rt.gmail.configured:
            return
        try:
            mails = await blocking(self.rt.gmail.gsa_mails, 2, True, 15)
        except Exception as e:
            self._health("gmail", False, str(e))
            raise
        self._health("gmail", True)
        fresh = [m for m in mails if self.rt.memory.mark_seen("gmail", m.msgid)]
        if not fresh:
            return
        if len(fresh) == 1:
            m = fresh[0]
            sender = m.sender.split("<")[0].strip().strip('"') or m.sender
            await self.rt.notify("New GSA mail", f"{sender}: {m.subject}", speak=f"New program mail from {sender}: {m.subject}.")
        else:
            subjects = "; ".join(m.subject for m in fresh[:4])
            await self.rt.notify(f"{len(fresh)} new GSA mails", subjects,
                                 speak=f"{len(fresh)} new program mails. Say 'brief me' when you want them.")

    async def check_whatsapp(self) -> None:
        if not self.rt.whatsapp.configured:
            return
        since = self.rt.memory.get("wa_alert_since", time.time() - 600)
        try:
            group = await self.rt.whatsapp.find_group()
        except Exception:  # noqa: BLE001
            return
        checked_at = time.time()  # before the read, so nothing arriving during it is skipped
        msgs = await self.rt.whatsapp.all_new(since)
        self.rt.memory.set("wa_alert_since", checked_at)
        user = self.cfg.assistant.user_name.lower()
        for m in msgs:
            if m.chat != group["id"] or m.from_me:
                continue
            low = m.text.lower()
            if user in low or any(k in low for k in self.cfg.whatsapp.alert_keywords):
                if self.rt.memory.mark_seen("whatsapp", m.id):
                    await self.rt.notify(f"WhatsApp · {group['name']}", f"{m.sender}: {m.text[:180]}",
                                         speak=f"{m.sender} in the GSA group: {m.text[:140]}" if user in low else None)

    async def check_dashboard(self) -> None:
        if not self.rt.dashboard.configured:
            return
        from .tools.dashboard import sync_dashboard
        try:
            res = await sync_dashboard(self.rt)
        except Exception as e:
            self._health("dashboard", False, str(e))
            raise
        self._health("dashboard", True, f"{res['count']} item(s)")
        if res["new"] and self.rt.memory.get("dashboard_initialised", False):
            await self.rt.notify("New dashboard task", "; ".join(res["new"][:5]),
                                 speak=f"The dashboard has {len(res['new'])} new task(s). The first: {res['new'][0]}.")
        self.rt.memory.set("dashboard_initialised", True)

    # Fix to suggest when a connection drops.
    FIXES = {
        "llm": "Start Ollama (it's in the tray) or run: ollama serve",
        "gmail": "Check the Gmail App Password in Connections; Google revokes it if your account password changes.",
        "dashboard": "Press 'Sign in on this PC' in Connections; the portal session expired.",
        "discord": "Check the bot token in Connections and that the bot is still in your server.",
        "whatsapp": "Scan the QR in Connections again (WhatsApp, Linked devices), or restart HAVOC.",
        "calendar": "Run `python -m havoc login-calendar` again; the Google sign-in expired or was revoked.",
    }
    NAMES = {"llm": "The brain (Ollama)", "gmail": "Mail", "dashboard": "The GSA dashboard",
             "discord": "Discord", "whatsapp": "WhatsApp", "calendar": "The calendar"}

    async def watchdog(self) -> None:
        """Every 10 minutes: tell Sir the moment a connection breaks, and when it's back."""
        status = await self.rt.connector_status()
        last: dict = self.rt.memory.get("watch.last", {})
        for key, name in self.NAMES.items():
            if key not in status:
                continue
            now = status[key]
            if now.get("detail") in ("not set", "no token"):
                continue  # never set up: nothing to watch
            was = last.get(key)
            if now.get("ok") and was is False:
                await self.rt.notify(f"{name} is back", "Reconnected.")
            elif not now.get("ok") and was is not False:
                await self.rt.notify(f"{name} needs attention", f"{now.get('detail', '')}. {self.FIXES[key]}",
                                     speak=f"{self.cfg.assistant.address_as}, {name.lower()} just disconnected. Details are on screen.")
            last[key] = bool(now.get("ok"))
        self.rt.memory.set("watch.last", last)

    async def check_briefing(self) -> None:
        hhmm = self.cfg.scheduler.briefing_time
        today = datetime.now().strftime("%Y-%m-%d")
        if not hhmm or datetime.now().strftime("%H:%M") < hhmm or self.rt.memory.get("briefed_on") == today:
            return
        self.rt.memory.set("briefed_on", today)
        if datetime.now().hour >= 13:
            return  # PC turned on late: no "morning" briefing at 9pm. Ask for one any time instead.
        reply = await self.rt.ask("Give me my morning GSA briefing.", channel="voice" if self.rt.voice else "text")
        await self.rt.notify("Morning briefing", reply[:250])
        if self.rt.voice:
            await asyncio.to_thread(self.rt.voice.say, reply)
