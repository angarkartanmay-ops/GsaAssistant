"""Mail tools: GSA digest, search, read, draft and send."""
from __future__ import annotations

import email.utils
import re
from typing import Any, Optional

from ..brain.llm import parse_json_loose
from ..brain.persona import draft_rules
from ..connectors.gmail_imap import Mail
from .common import blocking, describe_attachments, polish_for_others, prepare_message, resolve_attachments
from .registry import tool

DEADLINE_HINTS = re.compile(r"\b(deadline|due|submit|submission|last date|by (mon|tue|wed|thu|fri|sat|sun)|"
                            r"by \d{1,2}(st|nd|rd|th)?|before \d|reminder|register|rsvp|form)\b", re.I)
NOISE_HINTS = re.compile(r"\b(newsletter|unsubscribe|digest|no-?reply|promotion|webinar recording)\b", re.I)


def heuristic_digest(mails: list[Mail]) -> list[dict]:
    """Keyword fallback when the LLM is unavailable or returns junk."""
    out = []
    for m in mails:
        text = f"{m.subject} {m.body[:800]}"
        if DEADLINE_HINTS.search(text):
            cat = "deadline"
        elif "?" in m.body[:600] or re.search(r"\b(please|kindly|could you|need you)\b", text, re.I):
            cat = "action"
        elif NOISE_HINTS.search(text) or NOISE_HINTS.search(m.sender):
            cat = "noise"
        else:
            cat = "fyi"
        out.append({"id": m.msgid, "category": cat, "summary": m.subject, "due": None})
    return out


async def classify_mails(rt: Any, mails: list[Mail]) -> list[dict]:
    listing = "\n\n".join(m.short(500) for m in mails)
    prompt = (
        "Classify each email for a Google Student Ambassador. Return JSON: "
        '{"items":[{"id":"<id>","category":"deadline|action|fyi|noise","summary":"<max 18 words, '
        'concrete: what, who, when>","due":"<date/time if any, else null>"}]}. '
        "deadline = has a date by which something must be done. action = needs a reply or task, no date. "
        "fyi = useful info. noise = newsletters, automated, irrelevant.\n\n" + listing
    )
    try:
        data = parse_json_loose(await rt.llm.complete(prompt, json_mode=True, temperature=0.1))
        items = data.get("items", data) if isinstance(data, dict) else data
        known = {m.msgid for m in mails}
        items = [i for i in items if isinstance(i, dict) and str(i.get("id")) in known]
        if items:
            return items
    except Exception:  # noqa: BLE001
        pass
    return heuristic_digest(mails)


def format_digest(items: list[dict], mails: list[Mail]) -> str:
    by_id = {m.msgid: m for m in mails}
    order = ["deadline", "action", "fyi", "noise"]
    labels = {"deadline": "DEADLINES", "action": "NEEDS YOUR ACTION", "fyi": "FYI", "noise": "NOISE"}
    lines = []
    for cat in order:
        group = [i for i in items if i.get("category") == cat]
        if not group:
            continue
        lines.append(f"{labels[cat]}:")
        for i in group:
            m = by_id.get(str(i["id"]))
            sender = email.utils.parseaddr(m.sender)[0] or m.sender if m else "?"
            due = f" (due {i['due']})" if i.get("due") else ""
            unread = " [unread]" if m and m.unread else ""
            if cat == "noise":
                lines.append(f"- {sender}: {i.get('summary', '')}")
            else:
                lines.append(f"- [id {i['id']}]{unread} {sender}: {i.get('summary', '')}{due}")
    return "\n".join(lines)


@tool("gsa_mail_digest", "Summarise recent Google Student Ambassador (GSA) emails, grouped into "
      "deadlines, actions, FYI and noise.",
      params={"days": "How many days back to look", "unread_only": "Only unread mail"}, group="mail")
async def gsa_mail_digest(rt: Any, days: int = 3, unread_only: bool = False) -> str:
    mails = await blocking(rt.gmail.gsa_mails, days, unread_only)
    if not mails:
        return f"No GSA mail in the last {days} day(s)" + (" that is unread." if unread_only else ".")
    for m in mails:
        rt.memory.mark_seen("gmail", m.msgid)
    items = await classify_mails(rt, mails)
    return f"{len(mails)} GSA mail(s), last {days} day(s):\n" + format_digest(items, mails)


@tool("mail_digest", "Summarise ANY mail, not just GSA: the whole inbox or a Gmail search, grouped into "
      "deadlines, actions, FYI and noise. Use for 'what's in my inbox', 'mail from RVCE this week', etc.",
      params={"query": "Gmail search, e.g. 'in:inbox', 'from:rvce.edu.in', 'is:unread' (default: inbox)",
              "days": "How many days back"}, group="mail")
async def mail_digest(rt: Any, query: str = "in:inbox", days: int = 2) -> str:
    q = f"{query or 'in:inbox'} newer_than:{max(1, days)}d"
    mails = await blocking(rt.gmail.search, q, rt.cfg.gmail.max_results)
    if not mails:
        return f"Nothing matching '{query}' in the last {days} day(s)."
    items = await classify_mails(rt, mails)
    return f"{len(mails)} mail(s) for '{query}', last {days} day(s):\n" + format_digest(items, mails)


@tool("search_mail", "Search Gmail with Gmail search syntax (e.g. 'from:priya subject:event newer_than:14d').",
      params={"query": "Gmail search query", "limit": "Max results"}, group="mail")
async def search_mail(rt: Any, query: str, limit: int = 8) -> str:
    mails = await blocking(rt.gmail.search, query, limit)
    if not mails:
        return "No mail matched."
    return "\n\n".join(m.short(300) for m in mails)


@tool("read_mail", "Read one email in full by its id (from a digest or search).",
      params={"mail_id": "The id shown as [id ...]"}, group="mail")
async def read_mail(rt: Any, mail_id: str) -> str:
    m = await blocking(rt.gmail.get, mail_id)
    if not m:
        return f"No mail with id {mail_id}."
    return f"From: {m.sender}\nTo: {m.to}\nDate: {m.date}\nSubject: {m.subject}\n\n{m.body[:3000]}"


@tool("draft_reply", "Reply to an EXISTING email the user received (needs its id from a digest or search). "
      "For a NEW email to anyone, use send_email instead.",
      params={"mail_id": "Email id", "instructions": "What the reply should say"}, group="mail")
async def draft_reply(rt: Any, mail_id: str, instructions: str) -> str:
    if not rt.gmail.configured or not str(mail_id).strip():
        return ("draft_reply only replies to a mail already in the inbox. For a new email, call send_email "
                "with to/bcc, subject and body (in draft mode it's opened in Gmail, nothing is sent).")
    m = await blocking(rt.gmail.get, mail_id)
    if not m:
        return f"No mail with id {mail_id}."
    prompt = (f"Write the body of a reply email from {rt.cfg.assistant.user_name}.\nWhat to say: {instructions}\n\n"
              f"Original from {m.sender}, subject '{m.subject}':\n{m.body[:2500]}\n\n"
              "End with a short sign-off line; the signature is added separately.")
    body = await rt.llm.complete(prompt, system=draft_rules(rt.cfg), temperature=0.5)
    body = with_signature(rt, await polish_for_others(rt, body))
    if draft_mode(rt):
        to = email.utils.parseaddr(m.sender)[1] or m.sender
        subject = m.subject if m.subject.lower().startswith("re:") else f"Re: {m.subject}"
        return open_draft(rt, to, subject, body)
    await blocking(rt.gmail.save_draft, rt.gmail.build_reply(m, body))
    return f"Draft saved in Gmail Drafts, replying to '{m.subject}':\n\n{body}"


def draft_mode(rt: Any) -> bool:
    return rt.cfg.gmail.send_mode == "draft"


def with_signature(rt: Any, body: str) -> str:
    sig = rt.cfg.gmail.signature.strip()
    if not sig or body.rstrip().endswith(sig.splitlines()[-1].strip()):
        return body
    return f"{body.rstrip()}\n\n{sig}"


LOCAL_CHANNELS = {"text", "voice"}


def open_draft(rt: Any, to: str, subject: str, body: str, cc: str = "", bcc: str = "",
               files: Optional[list] = None) -> str:
    """Draft mode: open a ready-to-send Gmail compose window (on the PC if you're at it) and return the link."""
    url = rt.gmail.compose_url(to, subject, body, cc, bcc)
    opened = ""
    if getattr(rt, "current_channel", "text") in LOCAL_CHANNELS:
        import webbrowser
        webbrowser.open(url)
        opened = " It's open in your browser."
    account = rt.gmail.sender.address or "your Gmail"
    lines = [f"Draft ready in {account}.{opened} Review it and press Send: {url}"]
    if len(url) > 7500:
        lines.append("It's long, so Gmail may cut the body off; the full text is below to paste in.")
    if files:
        lines.append("Attach these yourself in Gmail (links can't carry files): "
                     + ", ".join(f.name for f in files) + f" (in {files[0].parent}).")
    recipients = ", ".join(x for x in (f"to {to}" if to else "", f"cc {cc}" if cc else "", f"bcc {bcc}" if bcc else "") if x)
    lines.append(f"\n{recipients} | Subject: {subject}\n\n{body}")
    return "\n".join(lines)


def _mail_preview(rt: Any, mail_id: str = "", body: str = "", to: str = "", subject: str = "") -> str:
    if mail_id:
        m = rt.gmail.cache.get(mail_id)
        head = f"Reply to: {m.sender if m else mail_id}\nSubject: Re: {m.subject if m else '?'}"
    else:
        head = f"To: {to}\nSubject: {subject}"
    return f"{head}\n\n{body}"


ATTACH_HELP = "Inbox file names to attach (from 'Attached files'), or 'latest'. Optional."


@tool("send_reply", "Reply to an email from the user's official address (in draft mode: opens it in Gmail ready to send).",
      params={"mail_id": "Email id", "body": "Full reply text, in the user's voice", "attachments": ATTACH_HELP},
      confirm=lambda rt, **_: rt.cfg.safety.confirm_email_send and not draft_mode(rt),
      preview=lambda rt, mail_id="", body="", **_: _mail_preview(rt, mail_id=mail_id, body=body),
      prepare=lambda rt, args: prepare_message(rt, args, "body"), group="mail")
async def send_reply(rt: Any, mail_id: str, body: str, attachments: Optional[list[str]] = None) -> str:
    files = resolve_attachments(attachments)
    m = await blocking(rt.gmail.get, mail_id)
    if not m:
        return f"No mail with id {mail_id}."
    body = with_signature(rt, body)
    if draft_mode(rt):
        to = email.utils.parseaddr(m.sender)[1] or m.sender
        subject = m.subject if m.subject.lower().startswith("re:") else f"Re: {m.subject}"
        return open_draft(rt, to, subject, body, files=files)
    await blocking(rt.gmail.send, rt.gmail.build_reply(m, body, files))
    return f"Reply sent to {m.sender} from {rt.gmail.sender.address}{describe_attachments(files)}."


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _addresses(field: str) -> str:
    """Keep only real addresses ("RVCE students <a@b.in>, everyone" -> "a@b.in")."""
    return ",".join(EMAIL_RE.findall(field or ""))


def _address_set(*fields: str) -> set[str]:
    return {a.lower() for f in fields for a in EMAIL_RE.findall(f or "")}


def _known_addresses(rt: Any) -> set[str]:
    """Addresses with a real source: contacts, things he told Havoc, the knowledge notes, recent
    chat and mail it has read."""
    from ..brain.persona import _knowledge_snippets
    texts = [c["email"] for c in rt.memory.contacts()]
    texts += rt.memory.facts()
    texts += [m["content"] for m in rt.memory.recent_messages(60) if m["role"] == "user"]
    texts += [_knowledge_snippets(20000), rt.gmail.cfg.address, rt.gmail.cfg.official_address]
    for m in rt.gmail.cache.values():
        texts += [m.sender, m.to, m.body]
    return _address_set(*texts)


@tool("send_email", "Write a NEW email (announcements, mails to students, anything not a reply). From the user's "
      "official address; in draft mode it's only drafted and opened in Gmail for him to send. "
      "For mails to many students, put the addresses in bcc so nobody sees everyone else's address.",
      params={"to": "Recipient address(es), comma-separated", "subject": "Subject line",
              "body": "Full text, in the user's voice", "cc": "Cc addresses, optional",
              "bcc": "Bcc addresses, optional (use for large groups)", "attachments": ATTACH_HELP},
      confirm=lambda rt, **_: rt.cfg.safety.confirm_email_send and not draft_mode(rt),
      preview=lambda rt, to="", subject="", body="", **_: _mail_preview(rt, to=to, subject=subject, body=body),
      prepare=lambda rt, args: prepare_message(rt, args, "body"), group="mail")
async def send_email(rt: Any, to: str, subject: str, body: str, cc: str = "", bcc: str = "",
                     attachments: Optional[list[str]] = None) -> str:
    to, cc, bcc = _addresses(to), _addresses(cc), _addresses(bcc)
    # He named the addresses himself: use exactly those. Small models drop them or invent
    # look-alikes ("rvce.students@..." for "students@...").
    asked = getattr(rt, "current_request", "") or ""
    given = _address_set(asked)
    known = given | _known_addresses(rt)
    used = _address_set(to, cc, bcc)
    if given and (not used or not used <= known):
        found = ",".join(sorted(given))
        to, cc, bcc = ("", "", found) if re.search(r"\bbcc\b", asked, re.I) else (found, "", "")
        used = given
    unknown = used - known
    if unknown and not draft_mode(rt):
        # Email can't be unsent: an address nobody ever gave us is a guess, so ask.
        return (f"Nothing was sent: I haven't seen {', '.join(sorted(unknown))} anywhere, so it may be made up. "
                "Ask the user to confirm the address (or give it), then send again.")
    if not (to or bcc) and not draft_mode(rt):
        return "No email address to send to. Ask the user who it's for."
    files = resolve_attachments(attachments)
    body = with_signature(rt, body)
    if draft_mode(rt):
        return open_draft(rt, to, subject, body, cc, bcc, files)
    await blocking(rt.gmail.send, rt.gmail.build_new(to, subject, body, files, cc, bcc))
    return f"Sent to {to or bcc} from {rt.gmail.sender.address}{describe_attachments(files)}."
