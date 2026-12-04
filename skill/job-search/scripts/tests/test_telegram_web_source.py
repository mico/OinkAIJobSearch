"""Telegram Web via the Chrome collector: receiver validation, cache → Job, opt-in, wiring."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import forensic
import social_browser as sb
import telegram_client
from sources import _detail_fetch, telegram_web

EXTENSION_DIR = Path(__file__).resolve().parents[4] / "chrome-extension"


def web_post(**changes):
    value = {
        "id": "solana_jobs/13949", "title": "", "author": "solana_jobs",
        "text": "Hiring: Senior Rust engineer for a Solana DEX, remote, $150k-$200k.\nApply: https://jobs.acme.io/rust",
        "display_name": "SOLANA Jobs", "subreddit": "",
        "url": "https://t.me/solana_jobs/13949",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "external_url": "https://jobs.acme.io/rust",
    }
    value.update(changes)
    return value


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setenv("OINK_SOCIAL_BROWSER_ENABLED", "1")
    monkeypatch.setenv("OINK_TELEGRAM_WEB", "1")
    monkeypatch.setattr(forensic, "log_step", lambda *a, **k: None)
    monkeypatch.setattr(_detail_fetch, "fetch_many_bodies", lambda *a, **kw: {})


def test_normalize_accepts_canonical_telegram_post():
    item = sb.normalize_post("telegram_web", web_post())
    assert item["url"] == "https://t.me/solana_jobs/13949"


@pytest.mark.parametrize("changes", [
    {"url": "https://t.me/other_group/13949"},
    {"author": "other_group"},
    {"text": ""},
    {"url": "https://web.telegram.org/a/#-1001318529453"},
])
def test_normalize_rejects_mismatched_posts(changes):
    assert sb.normalize_post("telegram_web", web_post(**changes)) is None


def test_cache_yields_job_with_telegram_web_label():
    sb.SocialCache().ingest("telegram_web", [web_post()])
    jobs = telegram_web.fetch({})
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "telegram_web"
    assert job.title.startswith("Hiring: Senior Rust engineer")
    assert job.url == "https://t.me/solana_jobs/13949"
    assert job.snippet.startswith("Telegram chat: @solana_jobs (SOLANA Jobs), read via Telegram Web")


def test_own_cap():
    sb.SocialCache().ingest("telegram_web", [web_post(id=f"solana_jobs/{i}", url=f"https://t.me/solana_jobs/{i}")
                                             for i in range(1, 6)])
    assert len(telegram_web.fetch({"telegram_web_max_posts": 3})) == 3


@pytest.mark.parametrize("env", ["OINK_SOCIAL_BROWSER_ENABLED", "OINK_TELEGRAM_WEB"])
def test_off_without_both_opt_ins(monkeypatch, env):
    sb.SocialCache().ingest("telegram_web", [web_post()])
    monkeypatch.delenv(env)
    assert telegram_web.fetch({}) == []


def test_collection_config_sends_chats_only_when_opted_in(monkeypatch):
    from defaults import DEFAULTS
    monkeypatch.setitem(DEFAULTS, "telegram_web_chats", ["@solana_jobs", "eth_jobs", "solana_jobs"])
    config = sb.collection_config()
    assert config["telegram_web_chats"] == ["solana_jobs", "eth_jobs"]
    assert config["telegram_web_max_posts"] == DEFAULTS["telegram_web_max_posts"]
    assert config["telegram_web_min_chars"] == DEFAULTS["telegram_web_min_chars"]
    monkeypatch.delenv("OINK_TELEGRAM_WEB")
    assert sb.collection_config()["telegram_web_chats"] == []
    monkeypatch.setenv("OINK_TELEGRAM_WEB", "1")
    monkeypatch.setitem(DEFAULTS["sources"], "telegram_web", False)
    assert sb.collection_config()["telegram_web_chats"] == []


def test_collection_config_rejects_bad_chat_names(monkeypatch):
    from defaults import DEFAULTS
    monkeypatch.setitem(DEFAULTS, "telegram_web_chats", ["bad name!"])
    with pytest.raises(ValueError, match="protocol bounds"):
        sb.collection_config()


def test_default_chat_list_is_valid_and_unique():
    from defaults import DEFAULTS
    chats = [c.lower() for c in DEFAULTS["telegram_web_chats"]]
    assert len(chats) == len(set(chats))
    overlap = set(chats) & {c.lower() for c in DEFAULTS["telegram_channels"]}
    assert not overlap, f"read twice: {overlap}"


def test_source_is_wired():
    import search_jobs
    import bot
    from defaults import DEFAULTS
    assert search_jobs.SOURCES["telegram_web"] is telegram_web
    assert "telegram_web" in search_jobs._LOCAL_ONLY_SOURCES
    assert DEFAULTS["sources"]["telegram_web"] is True
    assert "telegram_web" in dict(bot._SOURCES_CATALOG)
    assert telegram_client._url_is_real_posting("https://t.me/solana_jobs/1", "telegram_web")[0] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_extension_protocol_handles_telegram_web():
    script = """
import {normalizeConfig, sourcePages, normalizePost, SOURCE_NAMES} from './protocol.js';
const base = {reddit_subreddits: [], x_search_queries: [], max_per_source: 36, max_age_hours: 48};
const config = normalizeConfig({...base, telegram_web_chats: ['solana_jobs', 'eth_jobs', 'solana_jobs'],
  telegram_web_max_posts: 300, telegram_web_min_chars: 120});
const post = {id: 'solana_jobs/12', author: 'solana_jobs', text: 'Rust dev', title: '',
  url: 'https://t.me/solana_jobs/12', created_at: new Date().toISOString(), external_url: ''};
let rejected = false;
try { normalizeConfig({...base, telegram_web_chats: ['bad name!']}); } catch { rejected = true; }
console.log(JSON.stringify({
  names: SOURCE_NAMES.includes('telegram_web'),
  legacy: normalizeConfig(base).telegram_web_chats,
  chats: config.telegram_web_chats,
  pages: sourcePages('telegram_web', config),
  none: sourcePages('telegram_web', normalizeConfig(base)),
  ok: normalizePost('telegram_web', post, config)?.url,
  wrongChat: normalizePost('telegram_web', {...post, url: 'https://t.me/other_chat/12'}, config),
  rejected,
}));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=EXTENSION_DIR,
                         capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == {
        "names": True,
        "legacy": [],
        "chats": ["solana_jobs", "eth_jobs"],
        "pages": ["https://web.telegram.org/a/"],
        "none": [],
        "ok": "https://t.me/solana_jobs/12",
        "wrongChat": None,
        "rejected": True,
    }
