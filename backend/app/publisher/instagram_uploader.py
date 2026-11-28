"""Instagram Reels uploader using persistent Playwright browser contexts."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from app.publisher.oauth_manager import build_http_client, ensure_valid_access_token
from app.publisher.profile_manager import open_persistent_context, run_with_proactor_fallback

_IG_POST_RE = re.compile(r"/(reel|p)/([A-Za-z0-9_-]+)")


async def _collect_ig_post_paths(page: Any) -> list[str]:
    paths: list[str] = []
    anchors = page.locator("a[href*='/reel/'], a[href*='/p/']")
    count = await anchors.count()
    for idx in range(min(count, 25)):
        href = await anchors.nth(idx).get_attribute("href")
        if not href:
            continue
        m = _IG_POST_RE.search(href)
        if m:
            norm = f"/{m.group(1)}/{m.group(2)}/"
            if norm not in paths:
                paths.append(norm)
    return paths


async def _open_ig_create_modal_and_attach(page: Any, mp4_path: Path) -> None:
    """Open Instagram's Create -> Post modal and attach the MP4 file (never hitting profile inputs)."""
    create_btn = page.locator(
        "a:has(svg[aria-label='New post']), div[role='button']:has(svg[aria-label='New post']), a:has-text('Create'), svg[aria-label='New post']"
    ).first
    await create_btn.click(timeout=30_000)
    await page.wait_for_timeout(1_200)

    select_btn = page.get_by_text("Select from computer", exact=False).first
    dialog_file = page.locator("[role='dialog'] input[type='file']").last

    async def _modal_ready() -> bool:
        try:
            if await select_btn.count() > 0 and await select_btn.is_visible():
                return True
        except Exception:
            pass
        try:
            if await page.locator("[role='dialog'] input[type='file']").count() > 0:
                return True
        except Exception:
            pass
        return False

    if not await _modal_ready():
        posts = page.get_by_text("Post", exact=True)
        post_count = await posts.count()
        for idx in range(post_count):
            el = posts.nth(idx)
            try:
                if not await el.is_visible():
                    continue
                await el.click(timeout=10_000)
                await page.wait_for_timeout(1_200)
                if await _modal_ready():
                    break
            except Exception:
                continue

    if await select_btn.count() > 0:
        try:
            if await select_btn.is_visible(timeout=5_000):
                async with page.expect_file_chooser(timeout=15_000) as fc_info:
                    await select_btn.click(timeout=10_000)
                chooser = await fc_info.value
                await chooser.set_files(str(mp4_path))
                return
        except Exception:
            pass

    if await page.locator("[role='dialog'] input[type='file']").count() > 0:
        await dialog_file.set_input_files(str(mp4_path), timeout=45_000)
        return

    raise RuntimeError("Instagram Create Post modal did not open a file picker or file input")


async def _live_upload_to_instagram(
    account: dict[str, Any],
    mp4_path: Path,
    handle: str,
    caption: str,
) -> dict[str, Any]:
    profile_url = f"https://www.instagram.com/{handle}/"
    reels_url = f"https://www.instagram.com/{handle}/reels/"

    async with open_persistent_context(account, headless=False) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(2_500)
        cur_url_low = (page.url or "").lower()
        if "/accounts/login" in cur_url_low:
            raise RuntimeError("Instagram session expired — re-login via login_accounts.bat INSTAGRAM")
        if "/accounts/suspended" in cur_url_low or "/challenge/" in cur_url_low:
            raise RuntimeError(
                "INSTAGRAM_HUMAN_VERIFICATION: Instagram requires manual human verification — complete in browser via login_accounts.bat INSTAGRAM"
            )
        try:
            body_low = (await page.locator("body").inner_text(timeout=2_000)).lower()
        except Exception:
            body_low = ""
        if "confirm you're human" in body_low or "suspended" in body_low:
            raise RuntimeError(
                "INSTAGRAM_HUMAN_VERIFICATION: Instagram requires manual human verification — complete in browser via login_accounts.bat INSTAGRAM"
            )
        existing_paths = set(await _collect_ig_post_paths(page))

        await _open_ig_create_modal_and_attach(page, mp4_path)
        await page.wait_for_timeout(2_500)

        dialog = page.locator("[role='dialog']").last

        ok_btn = dialog.locator("button:has-text('OK'), [role='button']:has-text('OK')").first
        try:
            if await ok_btn.count() > 0 and await ok_btn.is_visible(timeout=3_000):
                await ok_btn.click(timeout=10_000)
        except Exception:
            pass

        crop_btn = dialog.locator("svg[aria-label='Select crop'], button[aria-label='Select crop']").first
        try:
            if await crop_btn.count() > 0 and await crop_btn.is_visible(timeout=2_500):
                await crop_btn.click(timeout=10_000)
                orig_btn = dialog.get_by_text("Original", exact=True).first
                if await orig_btn.is_visible(timeout=2_500):
                    await orig_btn.click(timeout=10_000)
        except Exception:
            pass

        for _ in range(2):
            next_btn = dialog.locator("button:has-text('Next'), [role='button']:has-text('Next')").first
            await next_btn.wait_for(state="visible", timeout=30_000)
            await next_btn.click(timeout=30_000)
            await page.wait_for_timeout(1_200)

        cap_box = dialog.locator("[aria-label='Write a caption...'], [role='textbox'][contenteditable='true']").first
        await cap_box.wait_for(state="visible", timeout=30_000)
        await cap_box.click()
        await cap_box.fill(caption[:2100])

        share_btn = dialog.locator("button:has-text('Share'), [role='button']:has-text('Share')").first
        await share_btn.wait_for(state="visible", timeout=30_000)
        await share_btn.click(timeout=30_000)

        shared_notice = page.get_by_text("shared", exact=False).first
        try:
            await shared_notice.wait_for(state="visible", timeout=90_000)
        except Exception:
            await page.wait_for_timeout(8_000)

        for target_url in (reels_url, profile_url, reels_url, profile_url):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(5_000)
            for path in await _collect_ig_post_paths(page):
                if path not in existing_paths:
                    return {"post_url": f"https://www.instagram.com{path}", "mode": "live"}

        raise RuntimeError(
            "Instagram Reel submitted, but real live Reel URL could not be confirmed"
        )


async def upload_to_instagram_api(
    account: dict[str, Any],
    mp4_path: Path,
    caption: str,
    token_data: dict[str, Any],
) -> dict[str, Any]:
    """Upload and publish a Reel via Meta Instagram Graph API resumable upload."""
    access_token = str(token_data["access_token"])
    ig_user_id = str(token_data.get("ig_user_id") or "").strip()
    if not ig_user_id:
        raise RuntimeError(
            "Instagram Graph API requires ig_user_id — paste it in Accounts Vault or connect a Facebook-linked Instagram Creator account"
        )

    video_bytes = mp4_path.read_bytes()
    file_size = len(video_bytes)

    async with build_http_client(timeout=180.0) as client:
        init_resp = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
            data={
                "access_token": access_token,
                "upload_type": "resumable",
                "media_type": "REELS",
                "caption": caption[:2100],
            },
        )
        init_resp.raise_for_status()
        init_data = init_resp.json()
        container_id = str(init_data.get("id") or "").strip()
        upload_uri = str(init_data.get("uri") or "").strip()
        if not container_id or not upload_uri:
            raise RuntimeError(f"Instagram media init missing container id/uri: {init_data}")

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                up_resp = await client.post(
                    upload_uri,
                    headers={
                        "Authorization": f"OAuth {access_token}",
                        "offset": "0",
                        "file_size": str(file_size),
                        "Content-Type": "application/octet-stream",
                    },
                    content=video_bytes,
                )
                up_resp.raise_for_status()
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
        if last_err is not None:
            raise last_err

        for attempt in range(25):
            st_resp = await client.get(
                f"https://graph.facebook.com/v21.0/{container_id}",
                params={"fields": "status_code,status", "access_token": access_token},
            )
            st_resp.raise_for_status()
            st_data = st_resp.json()
            code = str(st_data.get("status_code") or "").upper()
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram container processing failed: {st_data}")
            if attempt < 24:
                await asyncio.sleep(3.0)

        pub_resp = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
            data={"creation_id": container_id, "access_token": access_token},
        )
        pub_resp.raise_for_status()
        media_id = str(pub_resp.json().get("id") or "").strip()
        if not media_id:
            raise RuntimeError(f"Instagram media_publish missing id: {pub_resp.text}")

        link_resp = await client.get(
            f"https://graph.facebook.com/v21.0/{media_id}",
            params={"fields": "permalink", "access_token": access_token},
        )
        link_resp.raise_for_status()
        permalink = str(link_resp.json().get("permalink") or "").strip()
        if not permalink:
            raise RuntimeError(f"Instagram Graph API did not return permalink for media {media_id}")

    return {
        "post_url": permalink,
        "mode": "api",
        "media_id": media_id,
    }


async def upload_to_instagram(
    account: dict[str, Any],
    clip: dict[str, Any],
    caption: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload a vertical Reel to Instagram (Graph API when OAuth+IG ID connected, else browser)."""
    if dry_run:
        return {
            "post_url": f"https://www.instagram.com/reel/ig_reel_{clip['id']}/",
            "mode": "dry_run",
        }

    mp4_path = Path(str(clip.get("rendered_mp4_path") or ""))
    if not mp4_path.exists():
        raise FileNotFoundError(f"Rendered clip file missing for Instagram upload: {mp4_path}")

    token_data = await ensure_valid_access_token(account)
    if token_data and token_data.get("ig_user_id"):
        return await upload_to_instagram_api(account, mp4_path, caption, token_data)

    handle = str(account["handle"]).strip().lstrip("@")
    return await run_with_proactor_fallback(
        _live_upload_to_instagram(account, mp4_path, handle, caption)
    )
