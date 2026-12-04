"""telegram_groups: account-based reader, with a fake Telethon client (no network)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import forensic
import telegram_account as account
import telegram_client
from sources import telegram_groups as tgg

LONG = "Senior Rust Engineer — Solana protocol team, fully remote. Build on-chain programs with Anchor. " \
       "Salary $150k-200k. Apply: https://jobs.example.com/rust-123"


def _ago(hours):
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def _chat(cid, username=None, title="Chat", broadcast=False):
    return SimpleNamespace(id=cid, username=username, usernames=None, title=title, broadcast=broadcast)


def _msg(mid, text, hours=1.0, entities=None, action=None):
    return SimpleNamespace(id=mid, message=text, date=_ago(hours), entities=entities or [], action=action)


class FakeClient:
    """Mimics the slice of TelegramClient the source uses."""

    def __init__(self, chats, history, folders=(), authorized=True, fail=None):
        self.chats, self.history, self.folders = chats, history, list(folders)
        self.authorized, self.fail = authorized, fail or {}
        self.resolved = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def is_user_authorized(self):
        return self.authorized

    async def get_entity(self, target):
        self.resolved.append(target)
        if not isinstance(target, str):  # folder peer → look up by channel id
            return self.chats[target.channel_id]
        if target in self.fail:
            raise self.fail[target]
        return self.chats[target]

    async def iter_messages(self, chat, limit):
        for m in self.history.get(chat.id, [])[:limit]:
            yield m

    async def __call__(self, request):
        return SimpleNamespace(filters=self.folders)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(forensic, "log_step", lambda *a, **k: None)
    monkeypatch.setattr(tgg, "enrich_with_linked_pages", lambda jobs, links, **k: (jobs, 0))
    monkeypatch.setattr(account, "load_env", lambda: None)
    monkeypatch.setenv("TG_API_ID", "12345")
    monkeypatch.setenv("TG_API_HASH", "abc")
    session = tmp_path / "telegram_user.session"
    session.write_text("x")
    monkeypatch.setenv("TG_SESSION_PATH", str(session))
    return session


def _use(monkeypatch, client):
    monkeypatch.setattr(tgg, "_open_client", lambda: client)


def test_reads_listed_public_groups_newest_first(monkeypatch):
    chats = {"solana_jobs": _chat(1, "solana_jobs", "SOLANA JOBS")}
    history = {1: [_msg(11, LONG, 1), _msg(10, LONG.replace("Senior", "Junior"), 2)]}
    _use(monkeypatch, FakeClient(chats, history))
    jobs = tgg.fetch({"telegram_groups": ["@solana_jobs"], "telegram_groups_folder": ""})
    assert [j.external_id for j in jobs] == ["1/11", "1/10"]
    job = jobs[0]
    assert job.source == "telegram_groups"
    assert job.url == "https://t.me/solana_jobs/11"
    assert job.company == "@solana_jobs"
    assert job.title.startswith("Senior Rust Engineer")
    assert job.snippet.startswith("Telegram group: @solana_jobs (SOLANA JOBS)\n")


def test_skips_chatter_service_messages_and_old_posts(monkeypatch):
    chats = {"grp1": _chat(1, "grp1")}
    history = {1: [
        _msg(5, "gm everyone", 1),
        _msg(4, LONG, 2, action=object()),          # service message
        _msg(3, LONG, 3),
        _msg(2, LONG, 100),                          # older than 48h → stop
        _msg(1, LONG, 1),                            # never reached
    ]}
    _use(monkeypatch, FakeClient(chats, history))
    jobs = tgg.fetch({"telegram_groups": ["grp1"], "telegram_groups_folder": ""})
    assert [j.external_id for j in jobs] == ["1/3"]


def test_folder_chats_are_read_and_private_links_use_c_path(monkeypatch):
    peer = SimpleNamespace(channel_id=7)
    private = _chat(7, None, "Private Web3 Hiring")
    folders = [SimpleNamespace(title=SimpleNamespace(text="Jobs"), include_peers=[peer], pinned_peers=[])]
    client = FakeClient({7: private}, {7: [_msg(9, LONG, 1)]}, folders=folders)
    _use(monkeypatch, client)
    jobs = tgg.fetch({"telegram_groups": []})  # default folder "Jobs"
    assert [j.url for j in jobs] == ["https://t.me/c/7/9"]
    assert jobs[0].company == "Private Web3 Hiring"


def test_round_robin_and_cap(monkeypatch):
    chats = {f"grp{i}": _chat(i, f"grp{i}") for i in range(3)}
    history = {i: [_msg(100 + k, LONG + f" #{k}", 1 + k * 0.1) for k in range(5)] for i in range(3)}
    _use(monkeypatch, FakeClient(chats, history))
    jobs = tgg.fetch({"telegram_groups": list(chats), "telegram_groups_folder": "",
                      "telegram_groups_max_posts": 4})
    assert [j.external_id for j in jobs] == ["0/100", "1/100", "2/100", "0/101"]


def test_one_bad_chat_and_flood_wait(monkeypatch):
    from telethon import errors
    chats = {"okay": _chat(1, "okay"), "later": _chat(3, "later")}
    flood = errors.FloodWaitError(request=None, capture=30)
    client = FakeClient(chats, {1: [_msg(1, LONG)], 3: [_msg(2, LONG)]},
                        fail={"gone_chat": ValueError("no such user"), "flood": flood})
    _use(monkeypatch, client)
    jobs = tgg.fetch({"telegram_groups": ["gone_chat", "okay", "flood", "later"], "telegram_groups_folder": ""})
    assert [j.external_id for j in jobs] == ["1/1"]  # 'later' never read after FloodWait
    assert "later" not in client.resolved


def test_external_link_from_entity_goes_to_enrichment(monkeypatch):
    seen = {}

    def fake_enrich(jobs, links, **k):
        seen.update(links)
        return jobs, len(links)
    monkeypatch.setattr(tgg, "enrich_with_linked_pages", fake_enrich)
    ent = SimpleNamespace(url="https://boards.greenhouse.io/acme/jobs/1")
    text = "Backend engineer wanted at Acme, a DeFi exchange. Remote worldwide, TypeScript and Rust, " \
           "competitive salary and tokens. Apply via the link."
    _use(monkeypatch, FakeClient({"grp1": _chat(1, "grp1")}, {1: [_msg(1, text, entities=[ent])]}))
    tgg.fetch({"telegram_groups": ["grp1"], "telegram_groups_folder": ""})
    assert seen == {"1/1": "https://boards.greenhouse.io/acme/jobs/1"}


def test_noop_without_credentials_or_session(monkeypatch, isolated):
    monkeypatch.setattr(tgg, "_open_client", lambda: pytest.fail("must not connect"))
    monkeypatch.delenv("TG_API_ID")
    assert tgg.fetch({"telegram_groups": ["grp1"]}) == []
    monkeypatch.setenv("TG_API_ID", "1")
    isolated.unlink()
    assert tgg.fetch({"telegram_groups": ["grp1"]}) == []


def test_unauthorized_session_returns_nothing(monkeypatch):
    _use(monkeypatch, FakeClient({}, {}, authorized=False))
    assert tgg.fetch({"telegram_groups": ["grp1"], "telegram_groups_folder": ""}) == []


def test_busy_session_is_skipped(monkeypatch):
    _use(monkeypatch, FakeClient({"grp1": _chat(1, "grp1")}, {1: [_msg(1, LONG)]}))
    with account.session_lock():
        assert tgg.fetch({"telegram_groups": ["grp1"], "telegram_groups_folder": ""}) == []


def test_source_is_wired():
    import search_jobs
    from defaults import DEFAULTS
    assert search_jobs.SOURCES["telegram_groups"] is tgg
    assert "telegram_groups" in search_jobs._LOCAL_ONLY_SOURCES
    assert DEFAULTS["sources"]["telegram_groups"] is True


@pytest.mark.parametrize("source,url", [
    ("telegram_channels", "https://t.me/cryptojobslist/12345"),
    ("tgstat", "https://t.me/web3hiring/999"),
    ("telegram_groups", "https://t.me/c/7/9"),
])
def test_telegram_permalinks_pass_forum_filter(source, url):
    assert telegram_client._url_is_real_posting(url, source)[0] is True


def test_t_me_from_other_sources_still_rejected():
    assert telegram_client._url_is_real_posting("https://t.me/somechat/1", "web_search")[0] is False
