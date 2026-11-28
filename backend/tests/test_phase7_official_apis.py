"""Phase 7 Official OAuth 2.0 & Direct Platform API publishing tests."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_social_account,
    create_source,
    get_publication,
)
from app.main import app
from app.publisher import (
    instagram_uploader,
    oauth_manager,
    tiktok_uploader,
    youtube_uploader,
)
from app.publisher.scheduler import publish_or_schedule_clip


def _patch_mock_http(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = httpx.MockTransport(handler)
    for mod in (oauth_manager, youtube_uploader, tiktok_uploader, instagram_uploader):
        monkeypatch.setattr(
            mod,
            "build_http_client",
            lambda timeout=60.0, _t=transport: httpx.AsyncClient(transport=_t, timeout=timeout),
        )


@pytest.mark.asyncio
async def test_oauth_config_authorize_pkce_and_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase7_oauth.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "project_root", tmp_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    seen_requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8", errors="ignore")
        seen_requests.append((request.method, str(request.url), body))
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(
                200,
                json={
                    "access_token": "yt_access_123",
                    "refresh_token": "yt_refresh_abc",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if url.startswith("https://open.tiktokapis.com/v2/oauth/token/"):
            return httpx.Response(
                200,
                json={
                    "access_token": "tt_access_456",
                    "refresh_token": "tt_refresh_def",
                    "open_id": "tt_open_99",
                    "expires_in": 86400,
                },
            )
        if url.startswith("https://graph.facebook.com/v21.0/oauth/access_token"):
            if "fb_exchange_token" in url:
                return httpx.Response(200, json={"access_token": "ig_long_789", "expires_in": 5184000})
            return httpx.Response(200, json={"access_token": "ig_short_111", "expires_in": 3600})
        if url.startswith("https://graph.facebook.com/v21.0/me/accounts"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "page_1",
                            "instagram_business_account": {
                                "id": "17841400000123",
                                "username": "livepulseclips",
                            },
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.method} {url}")

    _patch_mock_http(monkeypatch, handler)

    try:
        with TestClient(app) as client:
            cfg_resp = client.post(
                "/api/oauth/config",
                json={
                    "youtube_client_id": "yt-cid",
                    "youtube_client_secret": "yt-csec",
                    "youtube_default_privacy": "public",
                    "tiktok_client_key": "tt-ckey",
                    "tiktok_client_secret": "tt-csec",
                    "tiktok_post_mode": "inbox",
                    "instagram_app_id": "ig-aid",
                    "instagram_app_secret": "ig-asec",
                    "oauth_redirect_base_url": "http://127.0.0.1:8000",
                },
            )
            assert cfg_resp.status_code == 200
            cfg_body = cfg_resp.json()
            assert cfg_body["youtube_configured"] is True
            assert cfg_body["tiktok_configured"] is True
            assert cfg_body["instagram_configured"] is True
            assert (tmp_path / ".env").exists()

            yt_id = client.post(
                "/api/accounts", json={"platform": "YOUTUBE", "handle": "@tv.pulseclips"}
            ).json()["id"]
            tt_id = client.post(
                "/api/accounts", json={"platform": "TIKTOK", "handle": "@livepulseclips"}
            ).json()["id"]
            ig_id = client.post(
                "/api/accounts", json={"platform": "INSTAGRAM", "handle": "@livepulseclips"}
            ).json()["id"]

            # 1. TikTok authorize URL uses PKCE S256
            tt_auth = client.get(f"/api/oauth/tiktok/authorize?account_id={tt_id}")
            assert tt_auth.status_code == 200
            tt_qs = parse_qs(urlparse(tt_auth.json()["auth_url"]).query)
            assert tt_qs["code_challenge_method"] == ["S256"]
            tt_state = tt_auth.json()["state"]
            expected_verifier = oauth_manager._PENDING_STATES[tt_state]["code_verifier"]
            expected_challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(expected_verifier.encode("ascii")).digest())
                .decode("ascii")
                .rstrip("=")
            )
            assert tt_qs["code_challenge"] == [expected_challenge]

            tt_cb = client.get(f"/api/oauth/tiktok/callback?code=tt_code_1&state={tt_state}")
            assert tt_cb.status_code == 200
            assert "Connected TIKTOK" in tt_cb.text
            assert f"code_verifier={expected_verifier}" in seen_requests[-1][2]

            # 2. YouTube authorize + callback
            yt_auth = client.get(f"/api/oauth/youtube/authorize?account_id={yt_id}")
            assert yt_auth.status_code == 200
            yt_cb = client.get(
                f"/api/oauth/youtube/callback?code=yt_code_1&state={yt_auth.json()['state']}"
            )
            assert yt_cb.status_code == 200
            assert "Connected YOUTUBE" in yt_cb.text

            # 3. Instagram authorize + callback discovers ig_user_id
            ig_auth = client.get(f"/api/oauth/instagram/authorize?account_id={ig_id}")
            assert ig_auth.status_code == 200
            ig_cb = client.get(
                f"/api/oauth/instagram/callback?code=ig_code_1&state={ig_auth.json()['state']}"
            )
            assert ig_cb.status_code == 200
            assert "Connected INSTAGRAM" in ig_cb.text

            accts = client.get("/api/accounts").json()
            assert len(accts) == 3
            assert all(a["oauth_connected"] is True and a["auth_mode"] == "API" for a in accts)
            ig_acct = next(a for a in accts if a["platform"] == "INSTAGRAM")
            assert ig_acct["oauth_meta"]["ig_user_id"] == "17841400000123"
    finally:
        oauth_manager._PENDING_STATES.clear()
        cfg.settings.youtube_client_id = ""
        cfg.settings.youtube_client_secret = ""
        cfg.settings.tiktok_client_key = ""
        cfg.settings.tiktok_client_secret = ""
        cfg.settings.instagram_app_id = ""
        cfg.settings.instagram_app_secret = ""


@pytest.mark.asyncio
async def test_youtube_api_upload_and_token_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "youtube_client_id", "yt-cid")
    monkeypatch.setattr(cfg.settings, "youtube_client_secret", "yt-csec")
    monkeypatch.setattr(cfg.settings, "youtube_default_privacy", "public")

    profile_dir = tmp_path / "yt_prof"
    acct = {"id": 1, "platform": "YOUTUBE", "handle": "@tv.pulseclips", "profile_dir": str(profile_dir)}
    oauth_manager.save_account_tokens(
        acct,
        {
            "access_token": "expired_tok",
            "refresh_token": "yt_refresh_tok",
            "expires_at": time.time() - 60,
        },
    )

    mp4 = tmp_path / "short.mp4"
    mp4.write_bytes(b"fake-youtube-mp4-bytes")

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(f"{request.method} {url}")
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "fresh_yt_tok", "expires_in": 3600})
        if url.startswith("https://www.googleapis.com/upload/youtube/v3/videos"):
            assert request.headers["Authorization"] == "Bearer fresh_yt_tok"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["status"]["privacyStatus"] == "public"
            assert payload["status"]["selfDeclaredMadeForKids"] is False
            return httpx.Response(
                200,
                headers={"Location": "https://upload.example.invalid/yt-session-1"},
            )
        if url == "https://upload.example.invalid/yt-session-1":
            assert request.method == "PUT"
            assert request.content == b"fake-youtube-mp4-bytes"
            return httpx.Response(200, json={"id": "dQw4w9WgXcQ"})
        raise AssertionError(f"Unexpected call: {url}")

    _patch_mock_http(monkeypatch, handler)

    res = await youtube_uploader.upload_to_youtube(
        acct,
        {"id": 10, "rendered_mp4_path": str(mp4)},
        title="Clix Insane Clutch",
        description="Watch till the end #clix",
        dry_run=False,
    )
    assert res["mode"] == "api"
    assert res["post_url"] == "https://www.youtube.com/shorts/dQw4w9WgXcQ"
    assert oauth_manager.load_account_tokens(acct)["access_token"] == "fresh_yt_tok"
    assert any("oauth2.googleapis.com/token" in c for c in calls)


@pytest.mark.asyncio
async def test_tiktok_inbox_draft_vs_direct_and_whop_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase7_tt.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "tiktok_client_key", "tt-key")
    monkeypatch.setattr(cfg.settings, "tiktok_client_secret", "tt-sec")

    camp = await create_campaign(
        {
            "name": "Clix Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "COPILOT",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#clix",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/tt-test",
            "rpm_rate": 1.5,
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/clix",
            "streamer_name": "Clix",
        },
        db_path=db_path,
    )
    mp4 = tmp_path / "tt_clip.mp4"
    mp4.write_bytes(b"tiktok-video-binary")
    clip = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Clix 1v3",
            "virality_score": 95,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 22.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 22.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    tt_acct = await create_social_account(
        {
            "platform": "TIKTOK",
            "handle": "@livepulseclips",
            "profile_dir": str(tmp_path / "tt_prof"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 1,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    oauth_manager.save_account_tokens(
        tt_acct,
        {"access_token": "tt_tok_valid", "expires_at": time.time() + 3600},
    )

    mode_holder = {"mode": "inbox"}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/":
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok"},
                    "data": {
                        "publish_id": "v_inbox~123",
                        "upload_url": "https://open-upload.tiktokapis.com/up/1",
                    },
                },
            )
        if url == "https://open.tiktokapis.com/v2/post/publish/video/init/":
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok"},
                    "data": {
                        "publish_id": "v_direct~456",
                        "upload_url": "https://open-upload.tiktokapis.com/up/2",
                    },
                },
            )
        if url.startswith("https://open-upload.tiktokapis.com/up/"):
            assert request.headers["Content-Range"] == f"bytes 0-{len(b'tiktok-video-binary') - 1}/{len(b'tiktok-video-binary')}"
            return httpx.Response(201)
        if url == "https://open.tiktokapis.com/v2/post/publish/status/fetch/":
            if mode_holder["mode"] == "inbox":
                return httpx.Response(200, json={"data": {"status": "SEND_TO_USER_INBOX"}})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "status": "PUBLISH_COMPLETE",
                        "publicaly_available_post_id": ["7448912345678901234"],
                    }
                },
            )
        raise AssertionError(f"Unexpected call: {url}")

    _patch_mock_http(monkeypatch, handler)

    # 1. Inbox mode -> sets Whop status to PENDING instead of submitting draft URL
    monkeypatch.setattr(cfg.settings, "tiktok_post_mode", "inbox")
    pub = await publish_or_schedule_clip(clip["id"], tt_acct["id"], immediate=True, dry_run=False, db_path=db_path)
    assert pub["post_url"] == "https://www.tiktok.com/tiktokstudio/content?publish_id=v_inbox~123"
    assert pub["whop_submission_status"] == "PENDING"

    # 2. Direct mode -> returns real public URL
    mode_holder["mode"] = "direct"
    monkeypatch.setattr(cfg.settings, "tiktok_post_mode", "direct")
    direct_res = await tiktok_uploader.upload_to_tiktok(
        tt_acct,
        {"id": clip["id"], "rendered_mp4_path": str(mp4)},
        caption="Live clutch #clix",
        dry_run=False,
    )
    assert direct_res["mode"] == "api_direct"
    assert direct_res["post_url"] == "https://www.tiktok.com/@livepulseclips/video/7448912345678901234"

    # 3. Retry Whop with live URL override via API
    with TestClient(app) as client:
        retry = client.post(
            f"/api/publications/{pub['id']}/retry-whop",
            json={
                "dry_run": True,
                "post_url": "https://www.tiktok.com/@livepulseclips/video/7448912345678901234",
            },
        )
        assert retry.status_code == 200
        assert retry.json()["whop_submission_status"] == "SUBMITTED"
        assert retry.json()["post_url"] == "https://www.tiktok.com/@livepulseclips/video/7448912345678901234"
    saved_pub = await get_publication(pub["id"], db_path=db_path)
    assert saved_pub is not None and saved_pub["whop_submission_status"] == "SUBMITTED"


@pytest.mark.asyncio
async def test_instagram_graph_api_resumable_upload_and_manual_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase7_ig.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    ig_acct = await create_social_account(
        {
            "platform": "INSTAGRAM",
            "handle": "@livepulseclips",
            "profile_dir": str(tmp_path / "ig_prof"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 1,
            "status": "NEEDS_LOGIN",
        },
        db_path=db_path,
    )

    with TestClient(app) as client:
        save_tok = client.post(
            f"/api/accounts/{ig_acct['id']}/oauth-token",
            json={"access_token": "ig_manual_tok", "ig_user_id": "17841499999"},
        )
        assert save_tok.status_code == 200
        assert save_tok.json()["account"]["status"] == "ACTIVE"
        assert save_tok.json()["account"]["oauth_connected"] is True

    mp4 = tmp_path / "ig_reel.mp4"
    mp4.write_bytes(b"ig-reel-mp4")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://graph.facebook.com/v21.0/17841499999/media":
            return httpx.Response(
                200,
                json={
                    "id": "container_88",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/container_88",
                },
            )
        if url == "https://rupload.facebook.com/ig-api-upload/v21.0/container_88":
            assert request.headers["Authorization"] == "OAuth ig_manual_tok"
            assert request.headers["offset"] == "0"
            assert request.headers["file_size"] == str(len(b"ig-reel-mp4"))
            return httpx.Response(200, json={"success": True})
        if url.startswith("https://graph.facebook.com/v21.0/container_88"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if url == "https://graph.facebook.com/v21.0/17841499999/media_publish":
            return httpx.Response(200, json={"id": "media_777"})
        if url.startswith("https://graph.facebook.com/v21.0/media_777"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/C9RealShortcode/"})
        raise AssertionError(f"Unexpected call: {url}")

    _patch_mock_http(monkeypatch, handler)

    res = await instagram_uploader.upload_to_instagram(
        ig_acct,
        {"id": 55, "rendered_mp4_path": str(mp4)},
        caption="Crazy stream highlight #clips",
        dry_run=False,
    )
    assert res["mode"] == "api"
    assert res["post_url"] == "https://www.instagram.com/reel/C9RealShortcode/"

    with TestClient(app) as client:
        del_resp = client.delete(f"/api/accounts/{ig_acct['id']}/oauth-token")
        assert del_resp.status_code == 200
        assert del_resp.json()["cleared"] is True
        assert del_resp.json()["account"]["oauth_connected"] is False
