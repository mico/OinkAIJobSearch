"""Find Telegram job groups and channels with the signed-in account (read-only).

Searches Telegram's public chat directory (``contacts.search`` — the same search
as the app's search bar) for each query, then reads the newest messages of every
public group/channel it finds and reports how active it is. Nothing is joined.

    cd skill/job-search/scripts
    ../../../.venv/bin/python telegram_discover.py                      # default crypto queries
    ../../../.venv/bin/python telegram_discover.py -q "solana jobs" -q "rust вакансии"

Writes ``state/telegram_discover.json`` (every chat with stats and sample
lines) and prints a table sorted by recent volume. Deciding which chats are
real job feeds is a judgement call left to a human or an LLM reading the
samples — the script only measures activity.

Stops at the first FloodWait. ``contacts.search`` is rate-limited; the default
pause between queries keeps a run of ~80 queries well under the limit.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import sys

import telegram_account as account

# Chain / ecosystem names × job words, in the languages crypto hiring happens in.
_ECOSYSTEMS = ["crypto", "web3", "blockchain", "defi", "solana", "ethereum", "ton", "sui", "aptos",
               "near", "polkadot", "cosmos", "base", "arbitrum", "polygon", "bnb", "avalanche",
               "starknet", "zk", "nft", "dao", "rust", "solidity", "evm", "move", "bitcoin"]
DEFAULT_QUERIES = (
    [f"{e} jobs" for e in _ECOSYSTEMS]
    + [f"{e} hiring" for e in ["crypto", "web3", "blockchain", "solana", "defi"]]
    + [f"{e} careers" for e in ["crypto", "web3"]]
    + ["web3 vacancies", "crypto vacancy", "crypto job", "web3 job", "remote crypto", "web3 remote",
       "crypto talent", "web3 talent", "crypto recruiter", "web3 hr",
       "крипто вакансии", "web3 вакансии", "блокчейн вакансии", "работа в крипте", "крипто работа",
       "вакансии defi", "solana вакансии",
       "web3 招聘", "区块链 招聘", "加密 招聘", "web3 工作",
       "lowongan web3", "lowongan crypto", "việc làm web3", "web3 iş", "kripto iş ilanları",
       "empleo web3", "trabajo cripto", "vagas web3", "vagas cripto", "web3 채용", "web3 求人",
       "استخدام بلاکچین", "وظائف بلوكتشين", "web3 jobs india", "web3 jobs nigeria", "web3 jobs africa"]
)
PAUSE_S = 2.5
SAMPLE_MESSAGES = 40


def _first_line(text: str) -> str:
    return next((l.strip() for l in (text or "").splitlines() if l.strip()), "")[:110]


async def _stats(client, chat, now) -> dict:
    msgs = [m async for m in client.iter_messages(chat, limit=SAMPLE_MESSAGES)]
    dated = [m.date for m in msgs if getattr(m, "date", None)]
    texts = [m.message for m in msgs if getattr(m, "message", None)]
    return {
        "messages": len(msgs),
        "d7": sum(1 for d in dated if now - d < timedelta(days=7)),
        "d30": sum(1 for d in dated if now - d < timedelta(days=30)),
        "newest": max(dated).isoformat()[:10] if dated else "",
        "long_posts": sum(1 for t in texts if len(t) >= 120),
        "samples": [_first_line(t) for t in texts[:6] if _first_line(t)],
    }


async def _discover(queries: list[str], out_path, known: set[str]) -> int:
    from telethon import errors
    from telethon.tl.functions.contacts import SearchRequest

    client = account.new_client()
    now = datetime.now(timezone.utc)
    found: dict[str, dict] = {}
    async with client:
        if not await client.is_user_authorized():
            print("Not signed in — run telegram_login.py first.", file=sys.stderr)
            return 1
        for i, q in enumerate(queries, 1):
            try:
                res = await client(SearchRequest(q=q, limit=100))
            except errors.FloodWaitError as exc:
                print(f"FloodWait {exc.seconds}s on query {q!r} — stopping; rerun later.", file=sys.stderr)
                break
            new = 0
            for chat in getattr(res, "chats", []):
                handle = account.chat_handle(chat)
                if not handle.startswith("@") or handle.lower() in found:
                    continue
                found[handle.lower()] = {
                    "handle": handle, "title": getattr(chat, "title", ""),
                    "kind": "channel" if getattr(chat, "broadcast", False) else "group",
                    "members": getattr(chat, "participants_count", None),
                    "queries": [q], "_chat": chat,
                }
                new += 1
            for chat in getattr(res, "chats", []):
                h = account.chat_handle(chat).lower()
                if h in found and q not in found[h]["queries"]:
                    found[h]["queries"].append(q)
            print(f"[{i}/{len(queries)}] {q!r}: {len(getattr(res, 'chats', []))} chats, {new} new "
                  f"(total {len(found)})", file=sys.stderr)
            await asyncio.sleep(PAUSE_S)

        for n, row in enumerate(found.values(), 1):
            chat = row.pop("_chat")
            try:
                row.update(await _stats(client, chat, now))
            except errors.FloodWaitError as exc:
                row["error"] = f"FloodWait {exc.seconds}s"
                print(f"FloodWait {exc.seconds}s while reading chats — stopping reads.", file=sys.stderr)
                break
            except Exception as exc:
                row["error"] = type(exc).__name__
            if n % 25 == 0:
                print(f"read {n}/{len(found)} chats", file=sys.stderr)
            await asyncio.sleep(0.4)
        for row in found.values():
            row.pop("_chat", None)

    rows = sorted(found.values(), key=lambda r: (-(r.get("d30") or 0), -(r.get("members") or 0)))
    out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(f"\n{'handle':28} {'kind':7} {'members':>8} {'d7':>3} {'d30':>3} {'long':>4}  title")
    for r in rows:
        mark = "*" if r["handle"].lower().lstrip("@") in known else " "
        print(f"{mark}{r['handle']:27} {r['kind']:7} {str(r.get('members') or ''):>8} "
              f"{r.get('d7', 0):>3} {r.get('d30', 0):>3} {r.get('long_posts', 0):>4}  {r['title'][:50]}")
    print(f"\n{len(rows)} chats → {out_path}   (* = already in telegram_channels/telegram_groups)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-q", "--query", action="append", help="search query (repeatable); default: crypto set")
    args = ap.parse_args()
    account.load_env()
    try:
        from defaults import DEFAULTS
        known = {c.lower() for c in (DEFAULTS.get("telegram_channels") or []) + (DEFAULTS.get("telegram_groups") or [])}
    except Exception:
        known = set()
    out = account.STATE_DIR / "telegram_discover.json"
    try:
        with account.session_lock():
            return asyncio.run(_discover(args.query or DEFAULT_QUERIES, out, known))
    except account.NotConfigured as exc:
        print(f"Not configured: {exc}", file=sys.stderr)
        return 2
    except account.Busy as exc:
        print(f"{exc}. Wait for the running search to finish.", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
