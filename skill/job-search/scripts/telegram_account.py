"""Shared plumbing for reading Telegram as the operator's own user account.

Used by ``sources/telegram_groups.py`` (pipeline), ``telegram_login.py`` (one-time
interactive sign-in) and ``telegram_discover.py`` (finding job groups/channels).

Everything here is READ-ONLY by design: no joins, no messages, no reactions.

Configuration (``.env``):
  TG_API_ID / TG_API_HASH   — from https://my.telegram.org → API development tools,
                              created while signed in as the account that will read.
  TG_SESSION_PATH           — optional; defaults to ``state/telegram_user.session``.

The session file is created by ``telegram_login.py`` (the operator types the
phone number and login code themselves). Without it the pipeline source is a
no-op — it never prompts.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
STATE_DIR = REPO_ROOT / "state"
DEFAULT_SESSION = STATE_DIR / "telegram_user.session"


class NotConfigured(RuntimeError):
    """Credentials or session file missing — the account reader is switched off."""


class Busy(RuntimeError):
    """Another process is using the session right now."""


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(REPO_ROOT / ".env")
    except ImportError:
        pass


def session_path() -> Path:
    raw = os.environ.get("TG_SESSION_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_SESSION


def credentials() -> tuple[int, str]:
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        raise NotConfigured("TG_API_ID / TG_API_HASH not set")
    try:
        return int(api_id), api_hash
    except ValueError as exc:
        raise NotConfigured("TG_API_ID must be a number") from exc


def is_configured() -> bool:
    try:
        credentials()
    except NotConfigured:
        return False
    # Telethon stores ``<name>.session``; we pass the path without the suffix.
    return session_path().exists()


def new_client(*, require_session: bool = True):
    """A not-yet-connected TelethonClient bound to the operator's session."""
    from telethon import TelegramClient

    api_id, api_hash = credentials()
    path = session_path()
    if require_session and not path.exists():
        raise NotConfigured(f"no Telegram session at {path} — run telegram_login.py")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Telethon appends ".session" itself.
    base = str(path)[: -len(".session")] if str(path).endswith(".session") else str(path)
    return TelegramClient(base, api_id, api_hash, flood_sleep_threshold=0,
                          device_model="FindJobs reader", app_version="1.0")


@contextlib.contextmanager
def session_lock():
    """Exclusive, non-blocking lock so two runs never share the SQLite session."""
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.with_suffix(path.suffix + ".lock")
    with open(lock_file, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("Telegram session in use by another run") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def chat_handle(chat) -> str:
    """``@username`` when public, else the chat title."""
    username = getattr(chat, "username", None)
    if not username:
        for u in getattr(chat, "usernames", None) or []:
            if getattr(u, "active", False):
                username = u.username
                break
    return f"@{username}" if username else (getattr(chat, "title", "") or "?")


def message_url(chat, msg_id: int) -> str:
    username = chat_handle(chat)
    if username.startswith("@"):
        return f"https://t.me/{username[1:]}/{msg_id}"
    return f"https://t.me/c/{getattr(chat, 'id', 0)}/{msg_id}"
