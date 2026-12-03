"""Public Telegram job channels via the t.me web preview (no auth, no API key).

Module key: ``telegram_channels``

Integration choice (probed 2026-12-01):
  - Every public channel with previews enabled serves its newest ~20 posts as
    static HTML at ``https://t.me/s/<channel>``; ``?before=<post_id>`` pages
    further back. Channels without a preview 302-redirect to ``t.me/<channel>``
    — we detect that and skip the channel.
  - Each post is a ``div.tgme_widget_message`` with ``data-post="<channel>/<id>"``,
    the body in ``div.tgme_widget_message_text`` and the timestamp in
    ``<time datetime=...>``. Inline-keyboard "Apply" buttons are NOT rendered,
    so the apply link is whatever URL the post body carries.
  - Bot API / MTProto would need a bot that is a channel member or a user
    session, so the preview is the only no-credential option.

Posts are free text, so title/company are best-effort (first meaningful line,
channel name). The full post goes into the snippet, and when the post links to
an external page that page's text is appended — the AI scorer is the only
relevance gate. Channels are fetched in parallel, then merged round-robin so one
busy channel cannot fill the cap alone. The cap is ``telegram_channels_max_posts``
(falls back to ``max_per_source``): with ~100 channels the shared 36-post cap
would leave each channel a single post per run.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import re
import time

import requests
from bs4 import BeautifulSoup

import forensic
from dedupe import Job
from sources._social import enrich_with_linked_pages, is_external_link
from text_utils import fix_mojibake

log = logging.getLogger(__name__)

PREVIEW_BASE = "https://t.me/s/"
POST_BASE = "https://t.me/"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.8",
}
# Fallback when filters carry no list; the real list lives in defaults.py.
DEFAULT_CHANNELS = ["remotejobss", "cryptojobslist", "remoteit", "job_python", "devjobs"]
REQUEST_TIMEOUT_S = 15
REQUEST_ATTEMPTS = 2  # one retry: t.me handshakes occasionally time out behind a VPN
FETCH_WORKERS = 8
PAGE_PAUSE_S = 0.5
SNIPPET_MAX_CHARS = 4000
_CHANNEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_LEADING_SYMBOLS = re.compile(r"^[\W_]+", re.UNICODE)


def normalize_channel(raw: str) -> str:
    """Accept ``name``, ``@name``, ``t.me/name`` or ``https://t.me/s/name``."""
    name = (raw or "").strip()
    name = re.sub(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?", "", name)
    name = name.lstrip("@").split("/")[0].split("?")[0]
    return name if _CHANNEL_RE.match(name) else ""


def _message_text(node) -> str:
    for br in node.find_all("br"):
        br.replace_with("\n")
    return fix_mojibake(node.get_text()).strip()


def _title_from(text: str) -> str:
    """First line with real words, minus hashtags and leading emoji/bullets."""
    for line in text.splitlines():
        line = " ".join(tok for tok in line.split() if not tok.startswith("#"))
        line = _LEADING_SYMBOLS.sub("", line).strip(" |·-—")
        if line:
            return line[:200]
    return ""


def parse_preview(html: str, channel: str) -> list[dict]:
    """Return posts as dicts (oldest first, as Telegram renders them)."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for msg in soup.select("div.tgme_widget_message[data-post]"):
        data_post = msg.get("data-post") or ""
        post_channel, _, post_id = data_post.partition("/")
        if not post_id.isdigit():
            continue
        body = msg.select_one("div.tgme_widget_message_text")
        if body is None:
            continue  # photo/sticker-only post — nothing to score
        links = [a.get("href") or "" for a in body.find_all("a")]
        text = _message_text(body)
        if not text:
            continue
        stamp = msg.select_one("a.tgme_widget_message_date time[datetime]") or msg.select_one("time[datetime]")
        posts.append({
            "channel": post_channel or channel,
            "id": int(post_id),
            "text": text,
            "links": links,
            "posted_at": stamp.get("datetime") if stamp else "",
        })
    return posts


def _parse_ts(value: str) -> float | None:
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def post_to_job(post: dict) -> tuple[Job, str] | None:
    title = _title_from(post["text"])
    if not title:
        return None
    channel = post["channel"]
    link = next((l for l in post["links"] if is_external_link(l)), "")
    snippet = f"Telegram channel: @{channel}\n{post['text']}"
    job = Job(
        source="telegram_channels",
        external_id=f"{channel}/{post['id']}",
        title=title,
        company=f"@{channel}",
        location="",
        url=f"{POST_BASE}{channel}/{post['id']}",
        posted_at=post["posted_at"],
        snippet=snippet[:SNIPPET_MAX_CHARS],
    )
    return job, link


def _get(channel: str, params: dict | None):
    for attempt in range(REQUEST_ATTEMPTS):
        try:
            return requests.get(PREVIEW_BASE + channel, params=params, headers=HEADERS,
                                timeout=REQUEST_TIMEOUT_S, allow_redirects=False)
        except (requests.ConnectionError, requests.Timeout):
            if attempt + 1 == REQUEST_ATTEMPTS:
                raise
            time.sleep(PAGE_PAUSE_S)


def _fetch_channel(channel: str, cutoff: float, max_pages: int, stats: dict) -> list[dict]:
    """Newest-first posts of one channel no older than ``cutoff``."""
    out: list[dict] = []
    before = None
    for page in range(max_pages):
        if page:
            time.sleep(PAGE_PAUSE_S)
        params = {"before": before} if before else None
        r = _get(channel, params)
        stats["pages"] += 1
        if r.status_code in (301, 302, 303, 307, 308):
            stats["no_preview"].append(channel)  # private, renamed, or previews off
            break
        r.raise_for_status()
        posts = parse_preview(r.text, channel)
        if not posts:
            break
        reached_cutoff = False
        for post in reversed(posts):  # newest first
            ts = _parse_ts(post["posted_at"])
            if ts is not None and ts < cutoff:
                stats["too_old"] += 1
                reached_cutoff = True
                continue
            out.append(post)
        oldest = min(p["id"] for p in posts)
        if reached_cutoff or oldest <= 1:
            break
        before = oldest
    return out


def fetch(filters: dict) -> list[Job]:
    raw_channels = filters.get("telegram_channels") or DEFAULT_CHANNELS
    channels = list(dict.fromkeys(c for c in map(normalize_channel, raw_channels) if c))
    cap = int(filters.get("telegram_channels_max_posts") or filters.get("max_per_source") or 36)
    max_pages = int(filters.get("telegram_channel_pages") or 2)
    cutoff = time.time() - int(filters.get("max_age_hours") or 48) * 3600
    stats = {"pages": 0, "too_old": 0, "untitled": 0, "no_preview": [], "failed": {}}

    def one(channel: str) -> tuple[list[dict], dict]:
        local = {"pages": 0, "too_old": 0, "no_preview": []}
        try:
            return _fetch_channel(channel, cutoff, max_pages, local), local
        except Exception as exc:  # one bad channel never sinks the source
            log.warning("telegram_channels: @%s failed (%s)", channel, type(exc).__name__)
            local["failed"] = type(exc).__name__
            return [], local

    per_channel: list[list[dict]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(FETCH_WORKERS, len(channels)))) as pool:
        for channel, (posts, local) in zip(channels, pool.map(one, channels)):
            per_channel.append(posts)
            stats["pages"] += local["pages"]
            stats["too_old"] += local["too_old"]
            stats["no_preview"] += local["no_preview"]
            if "failed" in local:
                stats["failed"][channel] = local["failed"]

    jobs: list[Job] = []
    links: dict[str, str] = {}
    depth = 0
    while len(jobs) < cap and any(depth < len(p) for p in per_channel):
        for posts in per_channel:
            if depth >= len(posts) or len(jobs) >= cap:
                continue
            converted = post_to_job(posts[depth])
            if converted is None:
                stats["untitled"] += 1
                continue
            job, link = converted
            jobs.append(job)
            if link:
                links[job.external_id] = link
        depth += 1

    try:
        jobs, enriched = enrich_with_linked_pages(jobs, links, source_label="telegram_channels")
    except Exception as exc:
        log.warning("telegram_channels: link enrichment failed (%s)", type(exc).__name__)
        enriched = 0
    forensic.log_step(
        "telegram_channels.fetch",
        input={"channels": channels, "cap": cap, "max_pages": max_pages},
        output={
            "jobs": len(jobs), "enriched": enriched,
            "per_channel": {c: len(p) for c, p in zip(channels, per_channel)},
            "sample_titles": [j.title[:80] for j in jobs[:5]],
            **stats,
        },
        error={"failed": stats["failed"]} if stats["failed"] else None,
    )
    return jobs
