"""Interactive CLI helper to log into social and Whop browser profiles sequentially."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
import traceback
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import init_db
from app.db.repositories import list_social_accounts, update_social_account
from app.publisher.profile_manager import launch_account_login_session

_TIKTOK_AUTH_COOKIES = ("sessionid", "sid_tt", "sessionid_ss", "uid_tt")


def _has_tiktok_auth_cookies(profile_dir: Path) -> bool:
    cookies_db = profile_dir / "Default" / "Network" / "Cookies"
    if not cookies_db.exists():
        return False
    try:
        conn = sqlite3.connect(f"file:{cookies_db}?mode=ro", uri=True)
        try:
            placeholders = ",".join("?" for _ in _TIKTOK_AUTH_COOKIES)
            row = conn.execute(
                f"SELECT COUNT(*) FROM cookies WHERE name IN ({placeholders})",
                _TIKTOK_AUTH_COOKIES,
            ).fetchone()
            return bool(row and row[0] > 0)
        finally:
            conn.close()
    except Exception:
        return False


async def _run(targets: list[str], include_all: bool, timeout_sec: int) -> int:
    await init_db()
    accounts = await list_social_accounts()
    if not accounts:
        print("No social accounts configured in database.")
        return 1

    normalized_targets = {t.strip().upper() for t in targets if t.strip()}
    selected = []
    for acct in accounts:
        if normalized_targets:
            if (
                str(acct["platform"]).upper() in normalized_targets
                or str(acct["id"]) in normalized_targets
                or str(acct["handle"]).upper() in normalized_targets
            ):
                selected.append(acct)
        elif include_all or acct["status"] != "ACTIVE":
            selected.append(acct)

    if not selected:
        print("All matching accounts are already ACTIVE. Pass --all to re-login.")
        return 0

    failures = 0
    total = len(selected)
    for idx, acct in enumerate(selected, start=1):
        platform = acct["platform"]
        handle = acct["handle"]
        print(f"\n[{idx}/{total}] Launching {platform} login browser for {handle}...")
        print("Sign in inside the Chrome window, then close the Chrome window when done.")
        try:
            session = await launch_account_login_session(
                acct,
                dry_run=False,
                timeout_sec=timeout_sec,
            )
            if str(platform).upper() == "TIKTOK" and not _has_tiktok_auth_cookies(
                Path(str(acct["profile_dir"]))
            ):
                failures += 1
                await update_social_account(acct["id"], {"status": "NEEDS_LOGIN"})
                print(
                    f"WARNING: No TikTok auth cookies (sessionid/sid_tt) saved for {handle}. "
                    "Keeping status=NEEDS_LOGIN — make sure you finish signing in until TikTok Studio loads before closing Chrome."
                )
            else:
                await update_social_account(acct["id"], {"status": "ACTIVE"})
                print(f"OK: {platform} ({handle}) marked ACTIVE ({session.get('profile_dir')}).")
        except Exception as exc:
            failures += 1
            print(f"ERROR logging into {platform} ({handle}): {exc}")
            traceback.print_exc()

    print("\n--- Final Account Status ---")
    for acct in await list_social_accounts():
        print(f"  #{acct['id']} {acct['platform']:<10} {acct['handle']:<20} status={acct['status']}")

    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Interactive login launcher for AutoClipper accounts.")
    parser.add_argument(
        "targets",
        nargs="*",
        help="Optional platform names (TIKTOK, YOUTUBE, INSTAGRAM, WHOP) or account IDs.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Launch login even for accounts already marked ACTIVE.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Seconds to wait per account before auto-saving state (default: 600).",
    )
    args = parser.parse_args()
    return asyncio.run(_run(args.targets, args.all, args.timeout))


if __name__ == "__main__":
    raise SystemExit(main())
