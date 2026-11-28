"""YouTube Studio Shorts uploader using persistent Playwright browser contexts."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

from app.config import settings
from app.publisher.oauth_manager import build_http_client, ensure_valid_access_token
from app.publisher.profile_manager import open_persistent_context, run_with_proactor_fallback

logger = logging.getLogger(__name__)

_YT_ID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/shorts/|v=)([A-Za-z0-9_-]{11})")
_YT_STUDIO_VIDEO_RE = re.compile(r"/video/([A-Za-z0-9_-]{11})")
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def classify_upload_progress_text(status_text: str) -> str:
    """Classify YouTube Studio footer/dialog progress text into 'uploading', 'ready', 'processing', or 'unknown'."""
    lower = " ".join((status_text or "").lower().split())
    if not lower:
        return "unknown"
    if any(
        token in lower
        for token in (
            "uploading",
            "starting upload",
            "keep this tab open",
            "left",
            "abandon",
        )
    ):
        return "uploading"
    if any(
        token in lower
        for token in (
            "checks complete",
            "no issues found",
            "finished processing",
            "processing complete",
            "hd processing complete",
            "sd processing complete",
        )
    ):
        return "ready"
    if any(
        token in lower
        for token in (
            "upload complete",
            "processing",
            "checks will begin",
            "checking",
        )
    ):
        return "processing"
    return "unknown"


def parse_youtube_playability_html(html: str) -> tuple[str, str]:
    """Extract (playabilityStatus.status, reason) from a YouTube watch page HTML payload."""
    match = re.search(
        r'"playabilityStatus":\{"status":"([^"]+)"(?:,"reason":"([^"]*)")?',
        html or "",
    )
    if not match:
        return ("UNKNOWN", "")
    return (match.group(1), match.group(2) or "")


def verify_youtube_playable(video_id: str, timeout_sec: int = 45) -> tuple[bool, str]:
    """Poll public YouTube watch URL until playabilityStatus == OK or timeout expires."""
    deadline = time.monotonic() + max(5, int(timeout_sec))
    last_status = "UNKNOWN"
    last_reason = ""
    while True:
        try:
            req = urllib.request.Request(
                f"https://www.youtube.com/watch?v={video_id}",
                headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            last_status, last_reason = parse_youtube_playability_html(html)
            if last_status == "OK":
                return True, "OK"
        except Exception as exc:
            last_status = "ERROR"
            last_reason = str(exc)

        if time.monotonic() >= deadline:
            return False, f"{last_status}: {last_reason}".strip(": ")
        time.sleep(5)


async def _read_upload_progress_text(page: Any) -> str:
    """Read visible upload/processing status text inside YouTube Studio dialogs."""
    parts: list[str] = []
    selectors = (
        "ytcp-uploads-dialog span.progress-label",
        "ytcp-uploads-dialog .progress-label",
        "ytcp-video-upload-progress .progress-label",
        "ytcp-uploads-dialog ytcp-video-upload-progress",
        "ytcp-uploads-still-processing-dialog",
    )
    for sel in selectors:
        loc = page.locator(sel)
        try:
            cnt = min(await loc.count(), 4)
            for idx in range(cnt):
                txt = (await loc.nth(idx).inner_text(timeout=400) or "").strip()
                if txt and txt not in parts:
                    parts.append(txt)
        except Exception:
            pass
    return " | ".join(parts)


async def _wait_for_upload_and_processing(page: Any, timeout_sec: int = 180) -> str:
    """Block before clicking Done until byte upload completes and checks/processing settle."""
    start = time.monotonic()
    processing_started_at: float | None = None
    last_text = ""

    while (time.monotonic() - start) < timeout_sec:
        last_text = await _read_upload_progress_text(page)
        state = classify_upload_progress_text(last_text)
        if state == "ready":
            return last_text
        if state == "uploading":
            processing_started_at = None
        elif state == "processing":
            if processing_started_at is None:
                processing_started_at = time.monotonic()
            # Once bytes are fully uploaded ("Upload complete ... Processing"), allow up to 60s for checks
            elif (time.monotonic() - processing_started_at) >= 60:
                return last_text
        elif processing_started_at is None and (time.monotonic() - start) >= 12:
            # No progress banner at all after upload file selection & wizard steps -> upload likely complete
            return last_text

        await page.wait_for_timeout(2_000)

    if classify_upload_progress_text(last_text) == "uploading":
        raise RuntimeError(f"YouTube upload still uploading after {timeout_sec}s: {last_text}")
    return last_text


async def _extract_shorts_url(
    page: Any,
    exclude_ids: set[str] | None = None,
) -> str | None:
    """Scan upload/share dialogs and page URL for a confirmed 11-character YouTube video ID."""
    excluded = exclude_ids or set()
    match = _YT_ID_RE.search(page.url or "")
    if match and match.group(1) not in excluded:
        return f"https://www.youtube.com/shorts/{match.group(1)}"

    dialog_links = page.locator(
        "ytcp-uploads-dialog a[href*='youtu.be/'], "
        "ytcp-uploads-dialog a[href*='youtube.com/shorts/'], "
        "ytcp-uploads-dialog a.video-url-fadeable, "
        "ytcp-video-share-dialog a[href*='youtu.be/'], "
        "ytcp-video-share-dialog a[href*='youtube.com/shorts/'], "
        "ytcp-video-share-dialog #share-url"
    )
    count = await dialog_links.count()
    for idx in range(count):
        node = dialog_links.nth(idx)
        candidates: list[str] = []
        try:
            href = await node.get_attribute("href")
            if href:
                candidates.append(href)
        except Exception:
            pass
        try:
            text_val = (await node.inner_text(timeout=500) or "").strip()
            if text_val:
                candidates.append(text_val)
        except Exception:
            pass
        for raw in candidates:
            m = _YT_ID_RE.search(raw)
            if m and m.group(1) not in excluded:
                return f"https://www.youtube.com/shorts/{m.group(1)}"
    return None


async def _live_upload_to_youtube(
    account: dict[str, Any],
    mp4_path: Path,
    title: str,
    description: str,
) -> dict[str, Any]:
    clean_title = title.strip()[:98] or "Stream Highlight"
    if "#shorts" not in clean_title.lower() and len(clean_title) + 8 <= 98:
        clean_title = f"{clean_title} #Shorts"
    clean_desc = description.strip()[:4500]
    if "#shorts" not in clean_desc.lower():
        clean_desc = f"{clean_desc}\n#Shorts".strip()[:4500]

    async with open_persistent_context(account, headless=False) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60_000)

        if "accounts.google.com" in (page.url or "").lower():
            raise RuntimeError("YouTube session expired — re-login via login_accounts.bat")

        await page.wait_for_timeout(2_500)
        skip_btn = page.get_by_text("SKIP TO YOUTUBE STUDIO", exact=False).first
        try:
            if await skip_btn.count() > 0 and await skip_btn.is_visible(timeout=2_000):
                await skip_btn.click(timeout=10_000)
                await page.wait_for_timeout(2_500)
        except Exception:
            pass

        studio_channel_id: str | None = None
        if "/channel/" in (page.url or ""):
            studio_channel_id = (page.url or "").split("/channel/", 1)[1].split("/", 1)[0] or None

        existing_ids: set[str] = set()
        dash_links = page.locator(
            "a[href*='youtu.be/'], a[href*='youtube.com/shorts/'], a[href*='youtube.com/watch'], a[href*='/video/']"
        )
        try:
            dash_count = await dash_links.count()
            for idx in range(min(dash_count, 50)):
                href = await dash_links.nth(idx).get_attribute("href")
                if not href:
                    continue
                for pat in (_YT_ID_RE, _YT_STUDIO_VIDEO_RE):
                    m = pat.search(href)
                    if m:
                        existing_ids.add(m.group(1))
        except Exception:
            pass

        file_input = page.locator("input[type='file']").first
        if await file_input.count() == 0:
            create_btn = page.locator("#upload-icon, #create-icon, button[aria-label='Create']").first
            await create_btn.click(timeout=30_000)
            upload_item = page.get_by_text("Upload videos").first
            try:
                if await upload_item.is_visible(timeout=4_000):
                    await upload_item.click(timeout=15_000)
            except Exception:
                pass
            file_input = page.locator("input[type='file']").first

        await file_input.set_input_files(str(mp4_path), timeout=30_000)

        async def _assert_no_upload_limit() -> str:
            try:
                txt = await page.locator("ytcp-uploads-dialog").first.inner_text(timeout=1_500)
            except Exception:
                txt = ""
            low = txt.lower()
            if any(
                tok in low
                for tok in (
                    "daily upload limit",
                    "upload limit reached",
                    "verify your account",
                    "upload more videos daily",
                )
            ):
                raise RuntimeError(
                    "YOUTUBE_UPLOAD_LIMIT: YouTube daily upload limit reached — wait 24h or complete one-time Verify in YouTube Studio"
                )
            return txt

        await page.wait_for_timeout(4_000)
        await _assert_no_upload_limit()

        title_box = page.locator("#textbox[aria-label*='Add a title' i], div#title-textarea #textbox, #textbox").first
        await title_box.wait_for(state="visible", timeout=60_000)
        await _assert_no_upload_limit()
        await title_box.click()
        await title_box.press("Control+A")
        await title_box.fill(clean_title)

        desc_box = page.locator("#textbox[aria-label*='Tell viewers' i], div#description-textarea #textbox").first
        if await desc_box.count() == 0:
            desc_box = page.locator("#textbox").nth(1)
        if await desc_box.count() > 0:
            await desc_box.click()
            await desc_box.fill(clean_desc)

        not_kids = page.locator(
            "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']"
        ).first
        if await not_kids.count() > 0:
            await not_kids.scroll_into_view_if_needed()
            await not_kids.click(timeout=15_000)
        else:
            not_kids_text = page.get_by_text("No, it's not made for kids", exact=False).first
            if await not_kids_text.count() > 0:
                await not_kids_text.scroll_into_view_if_needed()
                await not_kids_text.click(timeout=15_000)

        live_url = await _extract_shorts_url(page, exclude_ids=existing_ids)

        done_btn = page.locator("#done-button").first
        for _ in range(6):
            if await done_btn.count() > 0 and await done_btn.is_visible():
                break
            try:
                if await not_kids.count() > 0 and await not_kids.is_visible():
                    aria_chk = (await not_kids.get_attribute("aria-checked") or "").strip().lower()
                    if aria_chk != "true":
                        await not_kids.scroll_into_view_if_needed()
                        await not_kids.click(timeout=10_000)
                        await page.wait_for_timeout(400)
            except Exception:
                pass
            advanced = False
            next_btn = page.locator("#next-button").first
            try:
                if await next_btn.count() > 0 and await next_btn.is_visible():
                    aria_dis = (await next_btn.get_attribute("aria-disabled") or "").strip().lower()
                    if aria_dis != "true":
                        await next_btn.click(timeout=15_000)
                        await page.wait_for_timeout(1_500)
                        advanced = True
            except Exception:
                pass
            if not advanced:
                review_tab = page.locator("button[test-id='REVIEW']").first
                try:
                    if await review_tab.count() > 0 and await review_tab.is_visible():
                        await review_tab.click(timeout=10_000)
                        await page.wait_for_timeout(1_500)
                except Exception:
                    pass
            await page.wait_for_timeout(1_000)

        # Ensure PUBLIC visibility radio is explicitly checked
        public_radio = page.locator("tp-yt-paper-radio-button[name='PUBLIC'], [name='PUBLIC']").first
        for _ in range(3):
            if await public_radio.count() > 0:
                await public_radio.scroll_into_view_if_needed()
                await public_radio.click(timeout=15_000)
                await page.wait_for_timeout(500)
                checked = (await public_radio.get_attribute("aria-checked") or "").strip().lower()
                if checked == "true":
                    break

        if not live_url:
            live_url = await _extract_shorts_url(page, exclude_ids=existing_ids)

        # Wait BEFORE clicking Publish so YouTube finishes uploading bytes (preventing "processing check back later")
        progress_note = await _wait_for_upload_and_processing(page, timeout_sec=180)
        logger.info("YouTube upload ready before publish (%s): %s", mp4_path.name, progress_note)

        if not await done_btn.is_visible():
            full_dlg = await _assert_no_upload_limit()
            err_txt = " | ".join(full_dlg.split())[:350]
            raise RuntimeError(
                f"YouTube #done-button stayed hidden after visibility step ({err_txt or 'unknown dialog state'})"
            )

        await done_btn.wait_for(state="visible", timeout=30_000)
        for _ in range(25):
            aria_dis = (await done_btn.get_attribute("aria-disabled") or "").strip().lower()
            if await done_btn.is_enabled() and aria_dis != "true":
                break
            await page.wait_for_timeout(1_000)
        await done_btn.click(timeout=30_000)

        # Confirm upload actually published & no active transfer remains before closing Chrome
        for _ in range(45):
            await page.wait_for_timeout(2_000)
            if not live_url:
                live_url = await _extract_shorts_url(page, exclude_ids=existing_ids)

            progress_text = await _read_upload_progress_text(page)
            if classify_upload_progress_text(progress_text) == "uploading":
                continue

            still_proc_visible = False
            try:
                still_proc = page.locator("ytcp-uploads-still-processing-dialog").first
                if await still_proc.count() > 0 and await still_proc.is_visible():
                    still_proc_visible = True
            except Exception:
                pass
            if still_proc_visible:
                # If YouTube popped "still processing" only after publish, give it time or close its dialog if processing
                if "uploading" in progress_text.lower() or "keep this tab open" in progress_text.lower():
                    continue

            published_confirmed = (
                await page.get_by_text("Video published", exact=False).count() > 0
                or await page.get_by_text("Shorts published", exact=False).count() > 0
                or await page.locator("ytcp-video-share-dialog").count() > 0
            )
            uploads_dialog_gone = False
            try:
                uploads_dialog_gone = await page.locator("ytcp-uploads-dialog").count() == 0
            except Exception:
                pass

            if live_url and (published_confirmed or uploads_dialog_gone):
                break

        await page.wait_for_timeout(3_000)

        if not live_url:
            live_url = await _extract_shorts_url(page, exclude_ids=existing_ids)

        if not live_url and studio_channel_id:
            try:
                await page.goto(
                    f"https://studio.youtube.com/channel/{studio_channel_id}/videos/short",
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )
                await page.wait_for_timeout(4_000)
                short_links = page.locator("a[href*='/video/']")
                for idx in range(min(await short_links.count(), 25)):
                    href = await short_links.nth(idx).get_attribute("href")
                    if not href:
                        continue
                    m = _YT_STUDIO_VIDEO_RE.search(href)
                    if m and m.group(1) not in existing_ids:
                        live_url = f"https://www.youtube.com/shorts/{m.group(1)}"
                        break
            except Exception:
                pass

        if not live_url:
            raise RuntimeError(
                "YouTube upload completed/stalled without confirming a real live Shorts URL"
            )

    # Post-upload public playability verification (catches abandoned/deleted/private Shorts before claiming!)
    id_match = _YT_ID_RE.search(live_url)
    if id_match:
        vid_id = id_match.group(1)
        playable, status_msg = await asyncio.to_thread(verify_youtube_playable, vid_id, 45)
        if not playable:
            raise RuntimeError(
                f"YouTube Short {vid_id} failed live playability verification ({status_msg}) — skipping Whop claim"
            )

    return {
        "post_url": live_url,
        "mode": "live",
    }


async def upload_to_youtube_api(
    account: dict[str, Any],
    mp4_path: Path,
    title: str,
    description: str,
    token_data: dict[str, Any],
) -> dict[str, Any]:
    """Upload a Short directly via YouTube Data API v3 resumable upload."""
    video_bytes = mp4_path.read_bytes()
    file_size = len(video_bytes)
    access_token = str(token_data["access_token"])

    clean_title = title.strip()[:98] or "Stream Highlight"
    if "#shorts" not in clean_title.lower() and len(clean_title) + 8 <= 98:
        clean_title = f"{clean_title} #Shorts"
    clean_desc = description.strip()[:4500]
    if "#shorts" not in clean_desc.lower():
        clean_desc = f"{clean_desc}\n#Shorts".strip()[:4500]

    metadata = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "categoryId": "20",
        },
        "status": {
            "privacyStatus": settings.youtube_default_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    async with build_http_client(timeout=180.0) as client:
        init_resp = await client.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": "video/mp4",
                "X-Upload-Content-Length": str(file_size),
            },
            json=metadata,
        )
        init_resp.raise_for_status()
        upload_url = init_resp.headers.get("Location") or init_resp.headers.get("location")
        if not upload_url:
            raise RuntimeError("YouTube Data API did not return a resumable upload Location header")

        put_resp = await client.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(file_size),
            },
            content=video_bytes,
        )
        put_resp.raise_for_status()
        result = put_resp.json()

    video_id = str(result.get("id") or "").strip()
    if not video_id:
        raise RuntimeError(f"YouTube upload response missing video id: {result}")
    return {
        "post_url": f"https://www.youtube.com/shorts/{video_id}",
        "mode": "api",
        "video_id": video_id,
    }


async def upload_to_youtube(
    account: dict[str, Any],
    clip: dict[str, Any],
    title: str,
    description: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload a vertical Short to YouTube (Official API when OAuth connected, else browser)."""
    if dry_run:
        return {
            "post_url": f"https://www.youtube.com/shorts/yt_short_{clip['id']}",
            "mode": "dry_run",
        }

    mp4_path = Path(str(clip.get("rendered_mp4_path") or ""))
    if not mp4_path.exists():
        raise FileNotFoundError(f"Rendered clip file missing for YouTube upload: {mp4_path}")

    token_data = await ensure_valid_access_token(account)
    if token_data:
        return await upload_to_youtube_api(account, mp4_path, title, description, token_data)

    return await run_with_proactor_fallback(
        _live_upload_to_youtube(account, mp4_path, title, description)
    )
