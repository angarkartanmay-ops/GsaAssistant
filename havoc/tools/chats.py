"""Discord and WhatsApp tools."""
from __future__ import annotations

from typing import Any, Optional

from ..connectors.whatsapp_client import WhatsAppError, normalize_phone, share_link
from .common import prepare_message, resolve_attachments, summarize_chat
from .registry import tool

LOCAL_CHANNELS = {"text", "voice"}

# ---------- Discord ----------


@tool("discord_channels", "List text channels in the batch Discord server.", group="discord")
async def discord_channels(rt: Any) -> str:
    return "Channels: " + ", ".join(f"#{c}" for c in await rt.discord.channels())


@tool("discord_read", "Read recent messages in one Discord channel, or every watched channel if none is given.",
      params={"channel": "Channel name, optional", "hours": "How far back"}, group="discord")
async def discord_read(rt: Any, channel: str = "", hours: float = 24) -> str:
    if channel:
        msgs = await rt.discord.recent(channel, hours)
        title = f"Discord #{channel.lstrip('#')}, last {hours:g}h"
    else:
        msgs = await rt.discord.recent_all(hours)
        title = f"Discord (all watched channels), last {hours:g}h"
    return await summarize_chat(rt, title, [m.line() for m in msgs])


ATTACH_HELP = "Inbox file names to attach (from 'Attached files'), or 'latest'. Optional."


def _log_post(rt: Any, platform: str) -> None:
    log = getattr(rt, "post_log", None)
    if log is None:
        log = rt.post_log = []
    log.append(platform)
    del log[:-20]


@tool("discord_post", "Post in a channel of the batch Discord server. It appears under the user's own name. "
      "Write it as the user, not as Havoc.",
      params={"channel": "Channel name", "message": "Exact text to post", "attachments": ATTACH_HELP},
      confirm=lambda rt, **_: rt.cfg.safety.confirm_discord_post,
      preview=lambda rt, channel="", message="", attachments=None, **_:
          f"Discord #{channel.lstrip('#')}:\n{message}" + (f"\n[+ {', '.join(attachments)}]" if attachments else ""),
      prepare=lambda rt, args: prepare_message(rt, args), group="discord")
async def discord_post(rt: Any, channel: str, message: str = "", attachments: Optional[list[str]] = None) -> str:
    files = resolve_attachments(attachments)
    out = await rt.discord.post(channel, message, files)
    _log_post(rt, "discord")
    return out


# ---------- WhatsApp ----------


@tool("wa_groups", "List the user's WhatsApp groups.", group="whatsapp")
async def wa_groups(rt: Any) -> str:
    groups = await rt.whatsapp.groups()
    return "WhatsApp groups: " + ", ".join(g["name"] for g in groups if g.get("name"))


@tool("wa_read", "Read or summarise recent messages from a WhatsApp group (defaults to the GSA group).",
      params={"group": "Group name, optional (defaults to the GSA group)", "hours": "How far back"},
      group="whatsapp")
async def wa_read(rt: Any, group: str = "", hours: float = 24) -> str:
    g, msgs = await rt.whatsapp.messages(group or None, hours)
    return await summarize_chat(rt, f"WhatsApp '{g['name']}', last {hours:g}h", [m.line() for m in msgs])


def open_link(rt: Any, url: str) -> str:
    """Open a link on the PC when he's at it (not for phone turns or scheduled sends)."""
    if getattr(rt, "current_channel", "text") in LOCAL_CHANNELS:
        import webbrowser
        webbrowser.open(url)
        return " It's open on the PC."
    return ""


def wa_draft(rt: Any, message: str, target: str, phone: str = "", files: Optional[list] = None) -> str:
    """Draft mode: WhatsApp's own click-to-chat link with the message filled in. He presses Send."""
    url = share_link(message, phone)
    opened = open_link(rt, url)
    pick = "" if phone else f" WhatsApp will ask which chat: pick {target}."
    lines = [f"WhatsApp message for {target} is ready.{opened}{pick} Press Send: {url}"]
    if files:
        lines.append("Links can't carry files, so attach these yourself: " + ", ".join(f.name for f in files))
    lines.append(f"\n{message}")
    return "\n".join(lines)


def bridge_down(rt: Any, e: Exception, message: str, target: str, phone: str = "") -> str:
    """The bridge is off or unlinked: say so, and hand over a link so the message isn't lost."""
    if not message:
        return f"ERROR: {e}"
    return (f"Nothing was sent: {e} To send it yourself, open this and press Send "
            f"(pick {target} if asked): {share_link(message, phone)}")


@tool("wa_send", "Send a WhatsApp message (and optional photos/files) to a group from the user's own number "
      "(defaults to the GSA group). Write it as the user. For one person, use wa_message.",
      params={"message": "Exact text to send (caption when files are attached)", "group": "Group name, optional",
              "attachments": ATTACH_HELP},
      confirm=lambda rt, **_: rt.cfg.safety.confirm_whatsapp_send and not rt.whatsapp.draft_mode,
      preview=lambda rt, message="", group="", **_: f"WhatsApp '{group or rt.cfg.whatsapp.group_name}':\n{message}",
      prepare=lambda rt, args: prepare_message(rt, args), group="whatsapp")
async def wa_send(rt: Any, message: str = "", group: str = "", attachments: Optional[list[str]] = None) -> str:
    files = resolve_attachments(attachments)
    target = group or rt.cfg.whatsapp.group_name
    if rt.whatsapp.draft_mode:
        return wa_draft(rt, message, f"the '{target}' group", files=files)
    try:
        out = await rt.whatsapp.send(group or None, message, files)
    except WhatsAppError as e:
        if "isn't running" in str(e) or "isn't linked" in str(e):
            return bridge_down(rt, e, message, f"the '{target}' group")
        raise
    _log_post(rt, "whatsapp")
    return out


def resolve_person(rt: Any, to: str) -> tuple[str, str]:
    """A saved contact name or a phone number -> (display name, digits with country code)."""
    raw = (to or "").strip()
    if sum(c.isdigit() for c in raw) >= 8:
        return raw, normalize_phone(raw, rt.cfg.whatsapp.default_country_code)
    c = rt.memory.contact(raw) if raw else None
    if c and c.get("phone"):
        return c["name"].title(), normalize_phone(c["phone"], rt.cfg.whatsapp.default_country_code)
    raise WhatsAppError(f"I don't have a WhatsApp number for '{raw}'. Ask the user for it and save it with save_contact.")


@tool("wa_message", "Send a WhatsApp message to ONE person (not a group) from the user's own number: "
      "a saved contact's name or a phone number. Write it as the user.",
      params={"to": "Saved contact name, or a phone number with country code", "message": "Exact text to send",
              "attachments": ATTACH_HELP},
      confirm=lambda rt, **_: rt.cfg.safety.confirm_whatsapp_send and not rt.whatsapp.draft_mode,
      preview=lambda rt, to="", message="", **_: f"WhatsApp to {to}:\n{message}",
      prepare=lambda rt, args: prepare_message(rt, args), group="whatsapp")
async def wa_message(rt: Any, to: str, message: str = "", attachments: Optional[list[str]] = None) -> str:
    name, phone = resolve_person(rt, to)
    files = resolve_attachments(attachments)
    if rt.whatsapp.draft_mode:
        return wa_draft(rt, message, name, phone, files)
    try:
        out = await rt.whatsapp.send_to_number(phone, message, files)
    except WhatsAppError as e:
        if "isn't running" in str(e) or "isn't linked" in str(e):
            return bridge_down(rt, e, message, name, phone)
        raise
    _log_post(rt, "whatsapp")
    is_number = sum(c.isdigit() for c in name) >= 8
    return out if is_number else out.replace(f"+{phone}", f"{name} (+{phone})")


# ---------- Contacts ----------


@tool("save_contact", "Save or update a person Havoc can message: WhatsApp number, Discord username, email. "
      "Use when the user gives someone's number or address ('Riya's number is ...').",
      params={"name": "Their name as the user calls them", "phone": "WhatsApp number, optional",
              "discord": "Discord username, optional", "email": "Email address, optional"}, group="core")
async def save_contact(rt: Any, name: str, phone: str = "", discord: str = "", email: str = "") -> str:
    if not name.strip():
        return "A contact needs a name."
    if phone:
        phone = "+" + normalize_phone(phone, rt.cfg.whatsapp.default_country_code)
    rt.memory.save_contact(name, phone, discord, email)
    c = rt.memory.contact(name) or {}
    bits = [f"{k} {v}" for k, v in (("WhatsApp", c.get("phone")), ("Discord", c.get("discord")),
                                     ("email", c.get("email"))) if v]
    return f"Saved {name}: " + (", ".join(bits) if bits else "no details yet")


@tool("list_contacts", "List the people Havoc can message, with their saved numbers and handles.", group="core")
async def list_contacts(rt: Any) -> str:
    rows = rt.memory.contacts()
    if not rows:
        return "No saved contacts yet."
    return "\n".join(f"{r['name'].title()}: " + ", ".join(x for x in (r["phone"], r["discord"] and "@" + r["discord"],
                                                                         r["email"]) if x) for r in rows)


# ---------- Undo ----------


@tool("undo_last_post", "Delete the most recent Discord post or WhatsApp message Havoc sent (for everyone). "
      "Use when the user says 'undo', 'delete that', 'take it back'. Email can't be unsent.",
      params={"platform": "discord or whatsapp; empty = whichever was posted last"}, group="core")
async def undo_last_post(rt: Any, platform: str = "") -> str:
    log = getattr(rt, "post_log", [])
    target = platform.strip().lower() or (log[-1] if log else "")
    if target.startswith("wa") or target == "whatsapp":
        out = await rt.whatsapp.delete_last()
        target = "whatsapp"
    elif target.startswith("disc"):
        out = await rt.discord.delete_last()
        target = "discord"
    else:
        return "Nothing posted this session to undo."
    if target in log:
        log.reverse()
        log.remove(target)
        log.reverse()
    return out
