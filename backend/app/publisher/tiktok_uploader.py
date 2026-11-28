"""TikTok Studio automated uploader using persistent Playwright browser contexts."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from app.config import settings
from app.publisher.oauth_manager import build_http_client, ensure_valid_access_token
from app.publisher.profile_manager import open_persistent_context, run_with_proactor_fallback

_TIKTOK_VIDEO_RE = re.compile(r"https?://(?:www\.)?tiktok\.com/@[^/?#]+/video/\d+")
_TIKTOK_VIDEO_ID_RE = re.compile(r"/video/(\d+)")


async def _collect_tiktok_video_urls(
    page: Any,
    handle: str | None = None,
) -> list[str]:
    urls: list[str] = []
    anchors = page.locator("a[href*='/video/']")
    count = await anchors.count()
    clean_handle = (handle or "").strip().lstrip("@")
    handle_marker = f"/@{clean_handle.lower()}/video/" if clean_handle else None
    for idx in range(min(count, 25)):
        href = await anchors.nth(idx).get_attribute("href")
        if not href:
            continue
        full_url = f"https://www.tiktok.com{href}" if href.startswith("/") else href
        m = _TIKTOK_VIDEO_RE.search(full_url)
        candidate = m.group(0) if m else None
        if candidate is not None and handle_marker and handle_marker not in candidate.lower():
            candidate = None
        if candidate is None and clean_handle and "/@" not in full_url:
            id_match = _TIKTOK_VIDEO_ID_RE.search(full_url)
            if id_match:
                candidate = f"https://www.tiktok.com/@{clean_handle}/video/{id_match.group(1)}"
        if candidate and candidate not in urls:
            urls.append(candidate)
    return urls


async def _live_upload_to_tiktok(
    account: dict[str, Any],
    mp4_path: Path,
    handle: str,
    caption: str,
) -> dict[str, Any]:
    profile_url = f"https://www.tiktok.com/@{handle}"
    studio_content_url = "https://www.tiktok.com/tiktokstudio/content"
    async with open_persistent_context(account, headless=False) as context:
        page = context.pages[0] if context.pages else await context.new_page()

        existing_urls: set[str] = set()
        try:
            await page.goto(profile_url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(2_500)
            existing_urls.update(await _collect_tiktok_video_urls(page, handle=handle))
        except Exception:
            pass
        try:
            await page.goto(studio_content_url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(2_000)
            existing_urls.update(await _collect_tiktok_video_urls(page, handle=handle))
        except Exception:
            pass

        await page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded", timeout=60_000)

        upload_scope: Any = None
        file_input: Any = None
        for _ in range(12):
            cur_url = (page.url or "").lower()
            try:
                body_lower = (await page.locator("body").inner_text(timeout=1_500)).lower()
            except Exception:
                body_lower = ""
            if "/login" in cur_url or "log in to tiktok" in body_lower:
                raise RuntimeError(
                    "TikTok session expired or not logged in — run .\\login_accounts.bat TIKTOK"
                )
            for frame in [page, *page.frames]:
                candidate = frame.locator("input[type='file']").first
                try:
                    if await candidate.count() > 0:
                        upload_scope = frame
                        file_input = candidate
                        break
                except Exception:
                    continue
            if file_input is not None:
                break
            await page.wait_for_timeout(1_000)

        if file_input is None or upload_scope is None:
            raise RuntimeError(
                "TikTok Studio upload file input did not load — verify login via .\\login_accounts.bat TIKTOK"
            )

        try:
            discard_btn = page.locator("button:has-text('Discard'):visible").first
            if await discard_btn.count() > 0:
                await discard_btn.click(timeout=5_000)
                await page.wait_for_timeout(1_500)
                for frame in [page, *page.frames]:
                    candidate = frame.locator("input[type='file']").first
                    if await candidate.count() > 0:
                        upload_scope = frame
                        file_input = candidate
                        break
        except Exception:
            pass

        await file_input.set_input_files(str(mp4_path), timeout=45_000)

        async def _dismiss_tiktok_modals() -> None:
            for _ in range(4):
                dismissed = False
                overlay_btns = page.locator(
                    ".TUXModal-overlay button:visible, "
                    "[data-floating-ui-portal] button:visible, "
                    "#react-joyride-portal button:visible, "
                    "#react-joyride-portal [role='button']:visible, "
                    ".react-joyride__tooltip button:visible"
                )
                for sel in (
                    "#react-joyride-portal [data-action='skip']:visible",
                    "#react-joyride-portal [data-action='close']:visible",
                    "#react-joyride-portal [aria-label='Skip']:visible",
                    "#react-joyride-portal [aria-label='Close']:visible",
                    ".TUXModal-overlay [aria-label='Close']:visible",
                    "[data-floating-ui-portal] [aria-label='Close']:visible",
                ):
                    btn = page.locator(sel).first
                    if await btn.count() > 0:
                        try:
                            await btn.click(timeout=3_000)
                            await page.wait_for_timeout(400)
                            dismissed = True
                            break
                        except Exception:
                            pass
                if dismissed:
                    continue
                for label in ("Skip", "Got it", "Done", "Close", "Turn on", "Not now", "Cancel", "Next"):
                    btn = overlay_btns.filter(has_text=label).first
                    if await btn.count() > 0:
                        try:
                            await btn.click(timeout=3_000)
                            await page.wait_for_timeout(400)
                            dismissed = True
                            break
                        except Exception:
                            pass
                if not dismissed:
                    break
            joyride = page.locator("#react-joyride-portal, .react-joyride__overlay")
            if await joyride.count() > 0:
                try:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(300)
                except Exception:
                    pass
                await page.evaluate(
                    "() => document.querySelectorAll('#react-joyride-portal, .react-joyride__overlay').forEach(el => { el.style.display = 'none'; el.style.pointerEvents = 'none'; })"
                )
            cookie_banners = page.locator("tiktok-cookie-banner")
            if await cookie_banners.count() > 0:
                cookie_btns = page.locator("tiktok-cookie-banner button")
                for label in ("Allow all", "Accept all", "Decline optional cookies"):
                    cbtn = cookie_btns.filter(has_text=label).first
                    try:
                        if await cbtn.count() > 0 and await cbtn.is_visible(timeout=500):
                            await cbtn.click(timeout=2_500)
                            await page.wait_for_timeout(400)
                            break
                    except Exception:
                        pass
                await page.evaluate(
                    """() => {
                        document.querySelectorAll('tiktok-cookie-banner').forEach(el => {
                            if (el.shadowRoot) {
                                const btns = el.shadowRoot.querySelectorAll('button');
                                for (const b of btns) {
                                    if (/allow all|accept all|decline optional/i.test(b.textContent || '')) {
                                        try { b.click(); } catch (e) {}
                                        break;
                                    }
                                }
                            }
                            el.style.display = 'none';
                            el.style.pointerEvents = 'none';
                        });
                    }"""
                )

        await page.wait_for_timeout(2_000)
        await _dismiss_tiktok_modals()

        caption_box = upload_scope.locator(
            "div.public-DraftEditor-content[contenteditable='true'], [contenteditable='true']"
        ).first
        await caption_box.wait_for(state="visible", timeout=60_000)
        await _dismiss_tiktok_modals()
        try:
            await caption_box.click(timeout=10_000)
        except Exception:
            await _dismiss_tiktok_modals()
            await caption_box.click(timeout=15_000)
        await caption_box.press("Control+A")
        await caption_box.press("Backspace")
        try:
            await caption_box.fill(caption[:2200])
        except Exception:
            await page.keyboard.type(caption[:2200])

        post_btn = upload_scope.locator("button[data-e2e='post_video_button']").first
        if await post_btn.count() == 0:
            post_btn = upload_scope.get_by_role("button", name="Post", exact=True).first
        await post_btn.wait_for(state="visible", timeout=120_000)
        for _ in range(60):
            await _dismiss_tiktok_modals()
            if await post_btn.is_enabled():
                break
            await page.wait_for_timeout(2_000)
        await _dismiss_tiktok_modals()
        await post_btn.scroll_into_view_if_needed()
        await post_btn.click(timeout=30_000)

        async def _confirm_tiktok_publish() -> bool:
            for confirm_label in ("Post now", "Continue to post", "Continue"):
                confirm_btn = page.get_by_role("button", name=confirm_label, exact=False).first
                try:
                    if await confirm_btn.is_visible(timeout=800):
                        await confirm_btn.click(timeout=10_000)
                        return True
                except Exception:
                    pass
            for modal_sel in (
                ".TUXModal-overlay button:has-text('Post'):visible",
                "[data-floating-ui-portal] button:has-text('Post now'):visible",
            ):
                modal_post_btn = page.locator(modal_sel).first
                try:
                    if await modal_post_btn.count() > 0 and await modal_post_btn.is_visible(timeout=800):
                        await modal_post_btn.click(timeout=10_000)
                        return True
                except Exception:
                    pass
            return False

        await page.wait_for_timeout(2_000)
        await _confirm_tiktok_publish()

        clean_handle = handle.strip().lstrip("@").lower()
        settle_phrases = (
            "your video has been uploaded",
            "manage your posts",
            "upload another video",
        )
        reclicked_post = False
        for step in range(15):
            await page.wait_for_timeout(2_000)
            await _confirm_tiktok_publish()
            cur_raw_url = page.url or ""
            cur_url = cur_raw_url.lower()
            direct_m = _TIKTOK_VIDEO_RE.search(cur_raw_url)
            if direct_m and (not clean_handle or f"/@{clean_handle}/video/" in direct_m.group(0).lower()):
                break
            if "/upload" not in cur_url:
                break
            try:
                body_text = (await page.locator("body").inner_text(timeout=1_000)).lower()
            except Exception:
                body_text = ""
            if any(phrase in body_text for phrase in settle_phrases):
                break
            if step == 7 and not reclicked_post:
                reclicked_post = True
                try:
                    loading_attr = (await post_btn.get_attribute("data-loading") or "").strip().lower()
                    if (
                        await post_btn.is_visible()
                        and await post_btn.is_enabled()
                        and loading_attr != "true"
                    ):
                        await _dismiss_tiktok_modals()
                        await post_btn.scroll_into_view_if_needed()
                        await post_btn.click(timeout=15_000)
                        await page.wait_for_timeout(1_500)
                        await _confirm_tiktok_publish()
                except Exception:
                    pass

        direct_match = _TIKTOK_VIDEO_RE.search(page.url or "")
        if direct_match and (
            not clean_handle or f"/@{clean_handle}/video/" in direct_match.group(0).lower()
        ):
            return {"post_url": direct_match.group(0), "mode": "live"}

        if "/upload" not in (page.url or "").lower():
            for candidate in await _collect_tiktok_video_urls(page, handle=handle):
                if candidate not in existing_urls:
                    return {"post_url": candidate, "mode": "live"}

        for attempt in range(6):
            target_url = studio_content_url if attempt % 2 == 0 else profile_url
            await page.goto(target_url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(5_000)
            current_urls = await _collect_tiktok_video_urls(page, handle=handle)
            for candidate in current_urls:
                if candidate not in existing_urls:
                    return {"post_url": candidate, "mode": "live"}

        raise RuntimeError(
            "TikTok post submitted, but real live video URL could not be confirmed"
        )


async def upload_to_tiktok_api(
    account: dict[str, Any],
    mp4_path: Path,
    handle: str,
    caption: str,
    token_data: dict[str, Any],
) -> dict[str, Any]:
    """Upload a video via TikTok Content Posting API v2 (Inbox Draft or Direct Post)."""
    video_bytes = mp4_path.read_bytes()
    video_size = len(video_bytes)
    access_token = str(token_data["access_token"])

    max_single_chunk = 64 * 1024 * 1024
    if video_size <= max_single_chunk:
        chunk_size = video_size
        total_chunks = 1
    else:
        chunk_size = 10 * 1024 * 1024
        total_chunks = (video_size + chunk_size - 1) // chunk_size

    source_info = {
        "source": "FILE_UPLOAD",
        "video_size": video_size,
        "chunk_size": chunk_size,
        "total_chunk_count": total_chunks,
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    direct_mode = settings.tiktok_post_mode.lower() == "direct"
    if direct_mode:
        init_url = "https://open.tiktokapis.com/v2/post/publish/video/init/"
        init_body: dict[str, Any] = {
            "post_info": {
                "title": caption[:2200],
                "privacy_level": "PUBLIC_TO_EVERYONE",
            },
            "source_info": source_info,
        }
    else:
        init_url = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
        init_body = {"source_info": source_info}

    async with build_http_client(timeout=180.0) as client:
        init_resp = await client.post(init_url, headers=headers, json=init_body)
        init_resp.raise_for_status()
        init_json = init_resp.json()
        err = init_json.get("error") or {}
        if err.get("code", "ok") != "ok":
            raise RuntimeError(
                f"TikTok Content Posting init error: {err.get('message') or err.get('code')}"
            )
        data = init_json.get("data") or {}
        publish_id = str(data.get("publish_id") or "").strip()
        upload_url = str(data.get("upload_url") or "").strip()
        if not publish_id or not upload_url:
            raise RuntimeError(f"TikTok init response missing publish_id/upload_url: {init_json}")

        for idx in range(total_chunks):
            start = idx * chunk_size
            end = min(start + chunk_size, video_size) - 1
            slice_bytes = video_bytes[start : end + 1]
            put_resp = await client.put(
                upload_url,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{video_size}",
                    "Content-Type": "video/mp4",
                },
                content=slice_bytes,
            )
            put_resp.raise_for_status()

        status_data: dict[str, Any] = {}
        for attempt in range(10):
            status_resp = await client.post(
                "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
                headers=headers,
                json={"publish_id": publish_id},
            )
            status_resp.raise_for_status()
            status_json = status_resp.json()
            status_data = status_json.get("data") or {}
            pub_status = str(status_data.get("status") or "").upper()
            if pub_status == "FAILED":
                raise RuntimeError(
                    f"TikTok publish failed: {status_data.get('fail_reason') or status_json}"
                )
            if pub_status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                break
            if attempt < 9:
                await asyncio.sleep(2.0)

    public_ids = (
        status_data.get("publicaly_available_post_id")
        or status_data.get("publicly_available_post_id")
        or []
    )
    if isinstance(public_ids, list) and public_ids:
        post_id = str(public_ids[0])
        return {
            "post_url": f"https://www.tiktok.com/@{handle}/video/{post_id}",
            "mode": "api_direct",
            "publish_id": publish_id,
        }

    return {
        "post_url": f"https://www.tiktok.com/tiktokstudio/content?publish_id={publish_id}",
        "mode": "api_inbox_draft",
        "publish_id": publish_id,
        "is_draft": True,
    }


async def upload_to_tiktok(
    account: dict[str, Any],
    clip: dict[str, Any],
    caption: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload a vertical MP4 to TikTok (Official API when OAuth connected, else browser)."""
    handle = str(account["handle"]).strip().lstrip("@")
    if dry_run:
        return {
            "post_url": f"https://www.tiktok.com/@{handle}/video/74000000{clip['id']}",
            "mode": "dry_run",
        }

    mp4_path = Path(str(clip.get("rendered_mp4_path") or ""))
    if not mp4_path.exists():
        raise FileNotFoundError(f"Rendered clip file missing for upload: {mp4_path}")

    token_data = await ensure_valid_access_token(account)
    if token_data:
        return await upload_to_tiktok_api(account, mp4_path, handle, caption, token_data)

    return await run_with_proactor_fallback(
        _live_upload_to_tiktok(account, mp4_path, handle, caption)
    )
