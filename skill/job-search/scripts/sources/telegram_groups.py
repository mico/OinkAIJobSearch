"""Telegram groups and channels read as the operator's own Telegram account.

Module key: ``telegram_groups``

Why it exists: most crypto/web3 job feeds on Telegram are *groups* (or channels
with the web preview switched off), which the no-auth ``telegram_channels``
source cannot see. Signed in as a real user (Telethon / MTProto) we can read:
  - every public group or channel listed in ``filters["telegram_groups"]`` —
    no need to join; Telethon caches each resolved username in the session, so
    the rate-limited username lookup happens once per chat, not every run;
  - every chat in the Telegram folder named ``filters["telegram_groups_folder"]``
    (default "Jobs") — that is how private groups the operator has joined get in.

Read-only: no joins, no messages, no reactions. Off unless the operator has
signed in once with ``telegram_login.py`` (``TG_API_ID``/``TG_API_HASH`` in .env
plus a session file); it never prompts. A FloodWait stops the run cleanly.

Posts are free text, exactly like ``telegram_channels``: title = first
meaningful line, the full message goes into the snippet, an external link's page
is appended, and the AI scorer is the only relevance gate. Messages shorter than
``telegram_groups_min_chars`` are skipped — "gm", "thanks", "dm me" replies are
too short to carry a job, and scoring them would burn the budget.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import re
import time

import forensic
import telegram_account as account
from dedupe import Job
from sources._social import enrich_with_linked_pages, is_external_link
from sources.telegram_channels import _title_from, normalize_channel
from text_utils import fix_mojibake

log = logging.getLogger(__name__)

SNIPPET_MAX_CHARS = 4000
DEFAULT_FOLDER = "Jobs"
DEFAULT_PER_CHAT = 60
DEFAULT_MIN_CHARS = 120
_URL_RE = re.compile(r"https?://[^\s<>()\"']+")


def _folder_title(f) -> str:
    title = getattr(f, "title", "")
    return getattr(title, "text", title) or ""


async def _folder_peers(client, folder: str) -> list:
    from telethon.tl.functions.messages import GetDialogFiltersRequest

    result = await client(GetDialogFiltersRequest())
    filters = getattr(result, "filters", result) or []
    for f in filters:
        if _folder_title(f).strip().lower() == folder.strip().lower():
            return list(getattr(f, "include_peers", []) or []) + list(getattr(f, "pinned_peers", []) or [])
    return []


def _links(msg) -> list[str]:
    out = []
    for ent in getattr(msg, "entities", None) or []:
        url = getattr(ent, "url", None)
        if url:
            out.append(url)
    out += _URL_RE.findall(getattr(msg, "message", "") or "")
    return out


def msg_to_job(chat, msg) -> tuple[Job, str] | None:
    text = fix_mojibake(getattr(msg, "message", "") or "").strip()
    title = _title_from(text)
    if not title:
        return None
    handle = account.chat_handle(chat)
    link = next((l for l in _links(msg) if is_external_link(l)), "")
    kind = "channel" if getattr(chat, "broadcast", False) else "group"
    date = getattr(msg, "date", None)
    job = Job(
        source="telegram_groups",
        external_id=f"{getattr(chat, 'id', 0)}/{msg.id}",
        title=title,
        company=handle,
        location="",
        url=account.message_url(chat, msg.id),
        posted_at=date.isoformat() if date else "",
        snippet=f"Telegram {kind}: {handle} ({getattr(chat, 'title', '')})\n{text}"[:SNIPPET_MAX_CHARS],
    )
    return job, link


async def _read_chat(client, target, cutoff: datetime, per_chat: int, min_chars: int, stats: dict):
    chat = await client.get_entity(target)
    posts = []
    async for msg in client.iter_messages(chat, limit=per_chat):
        date = getattr(msg, "date", None)
        if date is not None and date < cutoff:
            stats["too_old"] += 1
            break
        text = getattr(msg, "message", "") or ""
        if getattr(msg, "action", None) is not None or len(text.strip()) < min_chars:
            stats["short"] += 1
            continue
        posts.append(msg)
    return chat, posts


async def _collect(client, names: list[str], folder: str, cutoff: datetime,
                   per_chat: int, min_chars: int, stats: dict):
    from telethon import errors

    targets: list = list(names)
    if folder:
        try:
            targets += await _folder_peers(client, folder)
        except Exception as exc:
            stats["folder_error"] = type(exc).__name__
    per_chat_posts, seen = [], set()
    for target in targets:
        label = target if isinstance(target, str) else type(target).__name__
        try:
            chat, posts = await _read_chat(client, target, cutoff, per_chat, min_chars, stats)
        except errors.FloodWaitError as exc:
            stats["flood_wait_s"] = getattr(exc, "seconds", None)
            log.warning("telegram_groups: FloodWait %ss — stopping this run", stats["flood_wait_s"])
            break
        except Exception as exc:  # one bad chat never sinks the source
            stats["failed"][str(label)] = type(exc).__name__
            continue
        key = getattr(chat, "id", None)
        if key in seen:
            continue
        seen.add(key)
        stats["chats"] += 1
        per_chat_posts.append((chat, posts))
    return per_chat_posts


def _round_robin(per_chat_posts, cap: int, stats: dict):
    jobs, links, depth = [], {}, 0
    while len(jobs) < cap and any(depth < len(p) for _, p in per_chat_posts):
        for chat, posts in per_chat_posts:
            if depth >= len(posts) or len(jobs) >= cap:
                continue
            converted = msg_to_job(chat, posts[depth])
            if converted is None:
                stats["untitled"] += 1
                continue
            job, link = converted
            jobs.append(job)
            if link:
                links[job.external_id] = link
        depth += 1
    return jobs, links


async def _run(names, folder, cutoff, per_chat, min_chars, stats):
    client = _open_client()
    async with client:
        if not await client.is_user_authorized():
            raise account.NotConfigured("session is not signed in — run telegram_login.py")
        return await _collect(client, names, folder, cutoff, per_chat, min_chars, stats)


def _open_client():  # patched in tests
    return account.new_client()


def fetch(filters: dict) -> list[Job]:
    account.load_env()
    names = list(dict.fromkeys(n for n in map(normalize_channel, filters.get("telegram_groups") or []) if n))
    folder = str(filters.get("telegram_groups_folder", DEFAULT_FOLDER) or "")
    cap = int(filters.get("telegram_groups_max_posts") or filters.get("max_per_source") or 36)
    per_chat = int(filters.get("telegram_groups_per_chat") or DEFAULT_PER_CHAT)
    min_chars = int(filters.get("telegram_groups_min_chars") or DEFAULT_MIN_CHARS)
    hours = int(filters.get("max_age_hours") or 48)
    cutoff = datetime.fromtimestamp(time.time() - hours * 3600, tz=timezone.utc)
    stats = {"chats": 0, "too_old": 0, "short": 0, "untitled": 0, "failed": {}}
    base_input = {"names": len(names), "folder": folder, "cap": cap, "per_chat": per_chat}

    if not account.is_configured():
        forensic.log_step("telegram_groups.fetch", input=base_input, output={
            "jobs": 0, "skipped": "no TG_API_ID/TG_API_HASH or session — run telegram_login.py"})
        return []
    try:
        with account.session_lock():
            per_chat_posts = asyncio.run(_run(names, folder, cutoff, per_chat, min_chars, stats))
    except account.Busy:
        forensic.log_step("telegram_groups.fetch", input=base_input,
                          output={"jobs": 0, "skipped": "session busy"})
        return []
    except Exception as exc:
        log.warning("telegram_groups: run failed (%s: %s)", type(exc).__name__, exc)
        forensic.log_step("telegram_groups.fetch", input=base_input,
                          output={"jobs": 0}, error={"class": type(exc).__name__})
        return []

    jobs, links = _round_robin(per_chat_posts, cap, stats)
    try:
        jobs, enriched = enrich_with_linked_pages(jobs, links, source_label="telegram_groups")
    except Exception as exc:
        log.warning("telegram_groups: link enrichment failed (%s)", type(exc).__name__)
        enriched = 0
    forensic.log_step(
        "telegram_groups.fetch", input=base_input,
        output={
            "jobs": len(jobs), "enriched": enriched,
            "per_chat": {account.chat_handle(c): len(p) for c, p in per_chat_posts},
            "sample_titles": [j.title[:80] for j in jobs[:5]],
            **stats,
        },
        error={"failed": stats["failed"]} if stats["failed"] else None,
    )
    return jobs
