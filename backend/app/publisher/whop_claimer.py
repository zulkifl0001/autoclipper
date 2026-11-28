"""Whop / Clipster Content Rewards automated bounty URL submission."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from app.publisher.profile_manager import open_persistent_context, run_with_proactor_fallback

_PLACEHOLDER_PATTERNS = ("yt_short_", "ig_reel_", "/video/74000000", "/tiktokstudio/content")
_HTTP_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


def is_real_post_url(url: str) -> bool:
    """Return True only if URL is a valid external post link and not a dry-run placeholder."""
    cleaned = (url or "").strip()
    if not _HTTP_URL_RE.match(cleaned):
        return False
    lower = cleaned.lower()
    return not any(marker in lower for marker in _PLACEHOLDER_PATTERNS)


async def _live_submit_whop_claim(
    whop_campaign_url: str,
    post_url: str,
    whop_account: dict[str, Any],
) -> dict[str, Any]:
    url_selector = (
        "input[type='url'], input[placeholder*='http'], input[placeholder*='link' i], "
        "input[placeholder*='url' i], input[placeholder*='tiktok' i], "
        "input[name*='url' i], input[name*='link' i]"
    )
    opener_selector = (
        "button:has-text('Submit clip'):visible, button:has-text('Submit Content'):visible, "
        "button:has-text('Submit Video'):visible, button:has-text('Submit'):visible"
    )
    modal_scope = "[role='dialog']:not(:has-text('Content Rewards Support'))"

    async with open_persistent_context(whop_account, headless=False) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(whop_campaign_url, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(3_500)

        got_it = page.locator("button:has-text('Got it'):visible").first
        try:
            if await got_it.count() > 0:
                await got_it.click(timeout=5_000)
                await page.wait_for_timeout(500)
        except Exception:
            pass

        sign_in_btn = page.locator("a:has-text('Sign in'):visible, button:has-text('Sign in'):visible").first
        try:
            needs_signin = await sign_in_btn.count() > 0
        except Exception:
            needs_signin = False
        if "/login" in (page.url or "").lower() or needs_signin:
            raise RuntimeError(
                "Content Rewards session not signed in — run .\\login_accounts.bat WHOP"
            )

        try:
            body_lower = (await page.locator("body").inner_text(timeout=2_500)).lower()
        except Exception:
            body_lower = ""
        if "this page needs" in body_lower or ("404" in body_lower and "back home" in body_lower):
            raise RuntimeError("Content Rewards campaign returned 404 (ended or removed)")
        if "submissions closed" in body_lower or "campaign ended" in body_lower:
            raise RuntimeError("Content Rewards campaign submissions are closed")
        if "out of budget" in body_lower:
            raise RuntimeError("Content Rewards campaign is paused / out of budget")

        join_btn = page.locator(
            "button:has-text('Join Campaign'):visible, a:has-text('Join Campaign'):visible"
        ).first
        if await join_btn.count() > 0:
            if await join_btn.is_disabled():
                raise RuntimeError(
                    "Content Rewards campaign is paused or out of budget (Join Campaign disabled)"
                )
            await join_btn.click(timeout=15_000)
            await page.wait_for_timeout(2_500)
            join_modal = page.locator(f"{modal_scope}:visible").first
            if (
                await join_modal.count() > 0
                and await page.locator(f"{modal_scope} {url_selector}:visible").count() == 0
            ):
                join_checkbox = page.locator(f"{modal_scope} input[type='checkbox']").first
                if await join_checkbox.count() > 0:
                    try:
                        if not await join_checkbox.is_checked():
                            await join_checkbox.check(force=True, timeout=5_000)
                    except Exception:
                        await join_checkbox.click(force=True, timeout=5_000)
                join_confirm = page.locator(
                    f"{modal_scope} button:has-text('Join'):visible, "
                    f"{modal_scope} button:has-text('Confirm'):visible, "
                    f"{modal_scope} button:has-text('Agree'):visible, "
                    f"{modal_scope} button:has-text('Continue'):visible"
                ).first
                if await join_confirm.count() > 0:
                    await join_confirm.click(timeout=10_000)
                    await page.wait_for_timeout(2_000)

        url_input = page.locator(f"{modal_scope} {url_selector}, {url_selector}:visible").first
        input_visible = False
        try:
            input_visible = await url_input.count() > 0 and await url_input.is_visible(timeout=2_000)
        except Exception:
            input_visible = False

        if not input_visible:
            opener = page.locator(opener_selector).first
            if await opener.count() > 0:
                if await opener.is_disabled():
                    raise RuntimeError(
                        "Content Rewards campaign 'Submit clip' button is disabled (submissions closed)"
                    )
                await opener.click(timeout=20_000)
                await page.wait_for_timeout(1_500)

        dialogs = page.locator(modal_scope)
        for idx in range(await dialogs.count()):
            try:
                dlg_text = (await dialogs.nth(idx).inner_text(timeout=1_500)).lower()
            except Exception:
                dlg_text = ""
            if "your account is not linked" in dlg_text or "link your accounts to submit" in dlg_text:
                raise RuntimeError(
                    "Content Rewards account not linked — connect YouTube/Instagram/TikTok at https://contentrewards.com/c/settings (Accounts tab) first"
                )

        campaign_id = ""
        camp_match = re.search(r"/campaigns/([^/?#]+)", whop_campaign_url or "")
        if camp_match:
            campaign_id = camp_match.group(1).strip()

        target_post_id = ""
        for pat in (
            r"/video/(\d+)",
            r"/(?:reel|p)/([^/?#]+)",
            r"(?:shorts/|youtu\.be/|v=)([A-Za-z0-9_-]{11})",
        ):
            m = re.search(pat, post_url or "")
            if m:
                target_post_id = m.group(1).strip()
                break

        matched_candidate: dict[str, Any] | None = None
        if campaign_id and target_post_id:
            try:
                cands_payload = await page.evaluate(
                    """async (cid) => {
                        try {
                            const r = await fetch(`/api/submission/submissions/candidate-videos?campaignId=${encodeURIComponent(cid)}`);
                            return await r.json();
                        } catch (e) {
                            return null;
                        }
                    }""",
                    campaign_id,
                )
            except Exception:
                cands_payload = None
            blocked_states = {"too_old", "submitted_here", "submitted_elsewhere", "ineligible"}
            for vid in ((cands_payload or {}).get("data") or {}).get("videos") or []:
                vid_post_id = str(vid.get("postId") or "").strip()
                vid_url = str(vid.get("url") or "").strip()
                vid_state = str(vid.get("state") or "").strip().lower()
                if vid_state in blocked_states:
                    continue
                if (vid_post_id and vid_post_id == target_post_id) or (
                    target_post_id and target_post_id in vid_url
                ):
                    matched_candidate = vid
                    break

        modal_loc = page.locator(modal_scope).first
        checkbox = page.locator(f"{modal_scope} input[type='checkbox']").first
        if await checkbox.count() == 0:
            checkbox = page.locator("input[type='checkbox']:visible").first
        if await checkbox.count() > 0:
            try:
                if not await checkbox.is_checked():
                    await checkbox.check(force=True, timeout=5_000)
            except Exception:
                await checkbox.click(force=True, timeout=5_000)

        submit_btn = None
        submit_text_re = re.compile(r"^\s*submit(?:\s+\d+)?\s+clips?\s*$|^\s*submit\s*$", re.I)
        if await modal_loc.count() > 0:
            for candidate in (
                modal_loc.locator("button:visible").filter(has_text=submit_text_re).first,
                modal_loc.get_by_role("button", name="Submit clip", exact=True).first,
                modal_loc.get_by_role("button", name="Submit", exact=True).first,
                modal_loc.locator("button[type='submit']:visible").first,
            ):
                if await candidate.count() > 0:
                    cand_txt = " ".join((await candidate.inner_text(timeout=500)).split()).lower()
                    if "can't be submitted" not in cand_txt and "cannot be submitted" not in cand_txt:
                        submit_btn = candidate
                        break
        else:
            submit_btn = page.get_by_role("button", name="Submit clip", exact=True).last

        if submit_btn is None or await submit_btn.count() == 0:
            raise RuntimeError("Could not locate Content Rewards 'Submit clip' button inside modal")

        async def _selected_clip_count(btn: Any) -> int:
            if not await btn.is_enabled():
                return 0
            aria_dis = (await btn.get_attribute("aria-disabled") or "").strip().lower()
            if aria_dis == "true":
                return 0
            try:
                txt_low = " ".join((await btn.inner_text(timeout=500)).split()).strip().lower()
            except Exception:
                txt_low = ""
            cnt_m = re.search(r"submit\s+(\d+)\s+clip", txt_low)
            if cnt_m:
                return int(cnt_m.group(1))
            if "submit" in txt_low:
                return 1
            return 0

        async def _fill_post_url() -> None:
            scoped_input = page.locator(f"{modal_scope} {url_selector}").first
            if await scoped_input.count() > 0:
                url_input = scoped_input
            else:
                url_input = page.locator(f"{url_selector}:visible").first
            await url_input.wait_for(state="visible", timeout=30_000)
            await url_input.fill(post_url)

        selected_candidate_card = False
        if matched_candidate is not None and await modal_loc.count() > 0:
            norm_title = re.sub(r"\s+", " ", str(matched_candidate.get("title") or "")).strip().lower()
            modal_btns = modal_loc.locator("button:visible")
            eligible_btns: list[tuple[Any, str]] = []
            for b_idx in range(await modal_btns.count()):
                btn_loc = modal_btns.nth(b_idx)
                try:
                    btn_txt = " ".join((await btn_loc.inner_text(timeout=500)).split()).strip()
                except Exception:
                    btn_txt = ""
                low_txt = btn_txt.lower()
                if not low_txt:
                    continue
                if submit_text_re.match(low_txt):
                    continue
                if any(
                    skip_phrase in low_txt
                    for skip_phrase in (
                        "can't be submitted",
                        "cannot be submitted",
                        "open tiktok",
                        "open youtube",
                        "open instagram",
                    )
                ):
                    continue
                eligible_btns.append((btn_loc, low_txt))

            chosen_idx: int | None = None
            for snip_len in (25, 15):
                snippet = norm_title[:snip_len]
                if not snippet:
                    continue
                for idx, (_, low_txt) in enumerate(eligible_btns):
                    if snippet in low_txt:
                        chosen_idx = idx
                        break
                if chosen_idx is not None:
                    break
            if chosen_idx is None and len(eligible_btns) == 1:
                chosen_idx = 0

            if chosen_idx is not None:
                for idx, (btn_loc, _) in enumerate(eligible_btns):
                    if idx == chosen_idx:
                        continue
                    before = await _selected_clip_count(submit_btn)
                    await btn_loc.click(timeout=5_000)
                    await page.wait_for_timeout(300)
                    after = await _selected_clip_count(submit_btn)
                    if after > before:
                        await btn_loc.click(timeout=5_000)
                        await page.wait_for_timeout(300)

                cur = await _selected_clip_count(submit_btn)
                if cur == 0:
                    await eligible_btns[chosen_idx][0].click(timeout=5_000)
                    await page.wait_for_timeout(400)
                    cur = await _selected_clip_count(submit_btn)

                try:
                    final_btn_txt = " ".join((await submit_btn.inner_text(timeout=500)).split()).strip().lower()
                except Exception:
                    final_btn_txt = ""
                if cur != 1 or "submit clip" not in final_btn_txt:
                    raise RuntimeError(
                        f"Refusing to submit: expected exactly 1 selected clip for {post_url}, got count={cur} (button={final_btn_txt!r})"
                    )
                selected_candidate_card = True

        if not selected_candidate_card:
            await _fill_post_url()

        btn_ready = False
        for _ in range(20):
            enabled = await submit_btn.is_enabled()
            aria_dis = (await submit_btn.get_attribute("aria-disabled") or "").strip().lower()
            if enabled and aria_dis != "true":
                btn_ready = True
                break
            await page.wait_for_timeout(500)
        if not btn_ready:
            raise RuntimeError(
                "Content Rewards 'Submit clip' button stayed disabled (check URL validity or checkbox)"
            )

        try:
            counts_before = await page.evaluate(
                "async () => { try { const r = await fetch('/api/submission/submissions/counts?creatorView=true'); return await r.json(); } catch (e) { return null; } }"
            )
        except Exception:
            counts_before = None
        before_all = int(((counts_before or {}).get("data") or {}).get("all") or 0)

        submission_responses: list[dict[str, Any]] = []
        other_mutations: list[dict[str, Any]] = []
        pending_tasks: set[asyncio.Task[Any]] = set()

        async def _capture_response(resp: Any) -> None:
            try:
                method = (resp.request.method or "").upper()
                url_str = str(resp.url or "")
                url_lower = url_str.lower()
                if method in ("POST", "PUT") and "/api/submission" in url_lower:
                    try:
                        body_text = (await resp.text())[:500]
                    except Exception:
                        body_text = ""
                    submission_responses.append(
                        {"status": int(resp.status), "url": url_str, "body": body_text}
                    )
                elif method in ("POST", "PUT") and "contentrewards.com/api/" in url_lower:
                    try:
                        body_text = (await resp.text())[:300]
                    except Exception:
                        body_text = ""
                    other_mutations.append(
                        {"status": int(resp.status), "url": url_str, "body": body_text}
                    )
            except Exception:
                pass

        def _on_response(resp: Any) -> None:
            task = asyncio.create_task(_capture_response(resp))
            pending_tasks.add(task)
            task.add_done_callback(pending_tasks.discard)

        page.on("response", _on_response)
        api_confirmed = False
        succeeded_in_modal = False
        active_modal = page.locator(f"{modal_scope}:visible").first
        success_phrases = (
            "submission received",
            "clip submitted",
            "successfully submitted",
            "under review",
        )

        def _check_captured_responses() -> bool:
            for r in submission_responses:
                compact_body = (r.get("body") or "").replace(" ", "").lower()
                if int(r["status"]) >= 400 or '"success":false' in compact_body:
                    raise RuntimeError(
                        f"Content Rewards API rejected submission ({r['status']}): {r['body'][:300]}"
                    )
            for r in submission_responses:
                compact_body = (r.get("body") or "").replace(" ", "").lower()
                if 200 <= int(r["status"]) < 300 and (
                    '"success":true' in compact_body or '"id":' in compact_body
                ):
                    return True
            return False

        try:
            await submit_btn.click(timeout=20_000)

            for _ in range(15):
                await page.wait_for_timeout(1_000)
                if pending_tasks:
                    await asyncio.gather(*list(pending_tasks), return_exceptions=True)
                if _check_captured_responses():
                    api_confirmed = True
                    await page.wait_for_timeout(1_000)
                    break
                if await active_modal.count() > 0:
                    try:
                        cur_text = (await active_modal.inner_text(timeout=1_000)).lower()
                    except Exception:
                        cur_text = ""
                    if any(phrase in cur_text for phrase in success_phrases):
                        succeeded_in_modal = True
                if await active_modal.count() == 0 and api_confirmed:
                    break

            if pending_tasks:
                await asyncio.gather(*list(pending_tasks), return_exceptions=True)
            if not api_confirmed and _check_captured_responses():
                api_confirmed = True
        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

        if not api_confirmed:
            try:
                counts_after = await page.evaluate(
                    "async () => { try { const r = await fetch('/api/submission/submissions/counts?creatorView=true'); return await r.json(); } catch (e) { return null; } }"
                )
            except Exception:
                counts_after = None
            after_all = int(((counts_after or {}).get("data") or {}).get("all") or 0)
            if after_all > before_all:
                api_confirmed = True
            elif await active_modal.count() > 0:
                modal_text = (await active_modal.inner_text()).strip()
                snippet = " | ".join(
                    line.strip() for line in modal_text.splitlines() if line.strip()
                )[:300]
                raise RuntimeError(f"Content Rewards claim failed in modal: {snippet}")
            else:
                diag = other_mutations[-2:] if other_mutations else []
                raise RuntimeError(
                    "Content Rewards submission was not confirmed by API "
                    f"(no 2xx /api/submission POST and submission count stayed at {after_all}; mutations={diag})"
                )

        if not (api_confirmed or succeeded_in_modal):
            raise RuntimeError("Content Rewards submission confirmation flag not set")

        return {
            "whop_submission_status": "SUBMITTED",
            "whop_campaign_url": whop_campaign_url,
            "post_url": post_url,
            "mode": "live",
        }


async def submit_whop_bounty_claim(
    whop_campaign_url: str,
    post_url: str,
    whop_account: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Submit a live published clip URL to the linked Whop Content Rewards bounty campaign."""
    if not whop_campaign_url or not post_url:
        raise ValueError("Both whop_campaign_url and post_url are required to submit a claim.")

    if dry_run or not whop_account:
        return {
            "whop_submission_status": "SUBMITTED",
            "whop_campaign_url": whop_campaign_url,
            "post_url": post_url,
            "mode": "dry_run" if dry_run else "no_whop_account_fallback",
        }

    if not is_real_post_url(post_url):
        return {
            "whop_submission_status": "FAILED",
            "whop_campaign_url": whop_campaign_url,
            "post_url": post_url,
            "mode": "rejected_placeholder_url",
            "error": "Refusing to submit placeholder URL to Whop",
        }

    return await run_with_proactor_fallback(
        _live_submit_whop_claim(whop_campaign_url, post_url, whop_account)
    )
