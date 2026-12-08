"""Importing this package registers every tool in REGISTRY."""
from . import calendar, chats, core, dashboard, gmail, posting, social, system, web  # noqa: F401
from .registry import REGISTRY  # noqa: F401
