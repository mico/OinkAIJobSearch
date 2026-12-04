"""One-time interactive sign-in for the ``telegram_groups`` source.

Run it yourself in a terminal (it asks for your phone number, the login code
Telegram sends you, and your 2FA password if you set one):

    cd skill/job-search/scripts
    ../../../.venv/bin/python telegram_login.py

It saves the session to ``state/telegram_user.session`` (gitignored) — keep that
file private: it grants full access to the account. ``--check`` only reports
whether the saved session still works, without prompting.

Needs ``TG_API_ID`` and ``TG_API_HASH`` in ``.env`` (https://my.telegram.org →
API development tools, created while signed in as the same account). A separate
Telegram account is safer than your main one: Telegram watches API sign-ins and
a restriction would hit that whole account.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

import telegram_account as account


async def _check() -> int:
    client = account.new_client()
    async with client:
        if not await client.is_user_authorized():
            print("Session exists but is not signed in. Run without --check.")
            return 1
        me = await client.get_me()
        print(f"OK — signed in as {me.first_name or ''} (@{me.username or '-'}), id {me.id}")
        return 0


async def _login() -> int:
    client = account.new_client(require_session=False)
    await client.start()  # prompts for phone, code and 2FA password in this terminal
    me = await client.get_me()
    print(f"Signed in as {me.first_name or ''} (@{me.username or '-'}). "
          f"Session saved to {account.session_path()}")
    await client.disconnect()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="only verify the saved session")
    args = ap.parse_args()
    account.load_env()
    try:
        with account.session_lock():
            return asyncio.run(_check() if args.check else _login())
    except account.NotConfigured as exc:
        print(f"Not configured: {exc}", file=sys.stderr)
        return 2
    except account.Busy as exc:
        print(f"{exc}. Wait for the running search to finish.", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
