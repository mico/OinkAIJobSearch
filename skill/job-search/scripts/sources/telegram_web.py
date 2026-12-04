"""Telegram groups and channels read through Telegram Web, via the Chrome collector.

Module key: ``telegram_web``

Most crypto/web3 hiring on Telegram happens in groups, and in channels with the
t.me web preview switched off; the no-auth ``telegram_channels`` source cannot
see either. Without a Telegram API key (my.telegram.org app creation is often
blocked behind VPNs), the remaining route is the operator's own signed-in
Telegram Web (web.telegram.org/a) session: the local Chrome collector opens each
public chat listed in ``DEFAULTS["telegram_web_chats"]`` in one owned tab and
reads the rendered messages — read-only, no joins, no messages, no reactions.

Automating Telegram Web is outside Telegram's terms for API clients and the
risk falls on the operator's account, so this is off unless the operator opts
in with ``OINK_TELEGRAM_WEB=1`` (see README "Telegram Web").

Each message becomes a Job at its ``t.me/<chat>/<id>`` link; the AI scorer is the
only relevance gate.
"""
from __future__ import annotations

import logging
import os

import forensic
from dedupe import Job

log = logging.getLogger(__name__)


def opted_in() -> bool:
    return os.environ.get("OINK_TELEGRAM_WEB", "").strip() == "1"


def fetch(filters: dict) -> list[Job]:
    browser = os.environ.get("OINK_SOCIAL_BROWSER_ENABLED", "").strip() == "1"
    if not (browser and opted_in()):
        forensic.log_step("telegram_web.fetch", output={
            "jobs": 0, "skipped": "needs OINK_SOCIAL_BROWSER_ENABLED=1 and OINK_TELEGRAM_WEB=1",
        })
        return []
    from social_browser import fetch_cached
    cap = int(filters.get("telegram_web_max_posts") or filters.get("max_per_source") or 36)
    try:
        return fetch_cached("telegram_web", {**filters, "max_per_source": cap})
    except Exception as exc:
        log.warning("telegram_web: browser cache failed (%s)", type(exc).__name__)
        return []
