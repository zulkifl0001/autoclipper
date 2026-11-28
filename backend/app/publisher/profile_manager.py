"""Playwright persistent Chromium browser profile manager and login launcher."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Coroutine, TypeVar

T = TypeVar("T")

LOGIN_URLS: dict[str, str] = {
    "TIKTOK": "https://www.tiktok.com/tiktokstudio/upload",
    "YOUTUBE": "https://studio.youtube.com",
    "INSTAGRAM": "https://www.instagram.com/accounts/login/",
    "WHOP": "https://contentrewards.com/login?role=creator",
}


@asynccontextmanager
async def open_persistent_context(
    account: dict[str, Any],
    headless: bool = True,
) -> AsyncIterator[Any]:
    """Open an isolated Playwright persistent Chromium context for a social/Whop account."""
    from playwright.async_api import async_playwright

    profile_dir = Path(account["profile_dir"])
    profile_dir.mkdir(parents=True, exist_ok=True)
    proxy_cfg = {"server": account["proxy_url"]} if account.get("proxy_url") else None

    args = ["--disable-blink-features=AutomationControlled"]
    if not headless:
        args.append("--new-window")

    launch_kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "proxy": proxy_cfg,
        "viewport": {"width": 1280, "height": 840},
        "args": args,
        "ignore_default_args": ["--enable-automation"],
    }

    async with async_playwright() as p:
        try:
            context = await p.chromium.launch_persistent_context(
                channel="chrome",
                **launch_kwargs,
            )
        except Exception:
            context = await p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            yield context
        finally:
            try:
                await context.close()
            except Exception:
                pass


def _run_in_proactor_loop(coro: Coroutine[Any, Any, T]) -> T:
    """Run an async Playwright coroutine on a dedicated Windows ProactorEventLoop."""
    loop = asyncio.ProactorEventLoop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def run_with_proactor_fallback(coro: Coroutine[Any, Any, T]) -> T:
    """Execute a Playwright coroutine, using a Windows Proactor loop thread when on SelectorEventLoop."""
    if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop):
        return await asyncio.to_thread(_run_in_proactor_loop, coro)
    return await coro


async def _run_live_login_session(
    account: dict[str, Any],
    login_url: str,
    profile_dir: Path,
    platform: str,
    timeout_sec: int,
) -> dict[str, Any]:
    """Open a non-headless browser context, wait for login, and persist cookies."""
    async with open_persistent_context(account, headless=False) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto(login_url, wait_until="commit", timeout=60_000)
        except Exception:
            pass
        try:
            await page.bring_to_front()
        except Exception:
            pass

        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())
        try:
            await asyncio.wait_for(closed.wait(), timeout=float(timeout_sec))
        except asyncio.TimeoutError:
            pass
        try:
            await context.storage_state(path=str(profile_dir / "session_state.json"))
        except Exception:
            marker = profile_dir / "session_state.json"
            marker.write_text(
                json.dumps(
                    {
                        "platform": platform,
                        "handle": account["handle"],
                        "authenticated_at": time.time(),
                        "mode": "live_profile_closed",
                    }
                ),
                encoding="utf-8",
            )

    return {
        "status": "ACTIVE",
        "mode": "live",
        "login_url": login_url,
        "profile_dir": str(profile_dir),
    }


async def launch_account_login_session(
    account: dict[str, Any],
    dry_run: bool = False,
    timeout_sec: int = 600,
) -> dict[str, Any]:
    """Launch an interactive browser profile so the operator logs in once and persists cookies."""
    profile_dir = Path(account["profile_dir"])
    profile_dir.mkdir(parents=True, exist_ok=True)
    platform = str(account["platform"]).upper()
    login_url = LOGIN_URLS.get(platform, "https://www.google.com")

    if dry_run:
        marker = profile_dir / "session_state.json"
        marker.write_text(
            json.dumps(
                {
                    "platform": platform,
                    "handle": account["handle"],
                    "authenticated_at": time.time(),
                    "mode": "dry_run",
                }
            ),
            encoding="utf-8",
        )
        return {
            "status": "ACTIVE",
            "mode": "dry_run",
            "login_url": login_url,
            "profile_dir": str(profile_dir),
        }

    coro = _run_live_login_session(account, login_url, profile_dir, platform, timeout_sec)
    return await run_with_proactor_fallback(coro)
