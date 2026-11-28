"""Official OAuth 2.0 token management and authorization flows for YouTube, TikTok, and Instagram."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import persist_env_keys, settings
from app.db.repositories import get_social_account, update_social_account

_PENDING_STATES: dict[str, dict[str, Any]] = {}
_STATE_TTL_SEC = 900


def build_http_client(timeout: float = 60.0) -> httpx.AsyncClient:
    """Create an AsyncClient for OAuth and official platform upload requests."""
    return httpx.AsyncClient(timeout=timeout)


def _token_file(account: dict[str, Any]) -> Path:
    return Path(str(account["profile_dir"])) / "oauth_tokens.json"


def load_account_tokens(account: dict[str, Any]) -> dict[str, Any] | None:
    """Load saved OAuth tokens from the account's profile directory if present."""
    path = _token_file(account)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_account_tokens(account: dict[str, Any], token_data: dict[str, Any]) -> dict[str, Any]:
    """Persist OAuth tokens cleanly into the account's profile directory."""
    profile_dir = Path(str(account["profile_dir"]))
    profile_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(token_data)
    payload.setdefault("connected_at", time.time())
    _token_file(account).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def clear_account_tokens(account: dict[str, Any]) -> bool:
    """Delete saved OAuth tokens for an account."""
    path = _token_file(account)
    if path.exists():
        path.unlink()
        return True
    return False


def _has_browser_session(account: dict[str, Any]) -> bool:
    profile_dir = Path(str(account["profile_dir"]))
    return (profile_dir / "session_state.json").exists() or (
        profile_dir / "Default" / "Network" / "Cookies"
    ).exists()


def get_account_oauth_status(account: dict[str, Any]) -> dict[str, Any]:
    """Return non-sensitive OAuth and authentication mode metadata for an account."""
    tokens = load_account_tokens(account)
    has_api = bool(tokens and str(tokens.get("access_token") or "").strip())
    if has_api:
        auth_mode = "API"
    elif _has_browser_session(account):
        auth_mode = "BROWSER"
    else:
        auth_mode = "NONE"

    oauth_meta: dict[str, Any] = {}
    if tokens:
        oauth_meta = {
            "ig_user_id": tokens.get("ig_user_id"),
            "ig_username": tokens.get("ig_username"),
            "open_id": tokens.get("open_id"),
            "expires_at": tokens.get("expires_at"),
            "has_refresh_token": bool(tokens.get("refresh_token")),
            "connected_at": tokens.get("connected_at"),
            "mode": tokens.get("mode", "oauth"),
        }
    return {
        "oauth_connected": has_api,
        "auth_mode": auth_mode,
        "oauth_meta": oauth_meta,
    }


def _redirect_uri(platform: str) -> str:
    base = settings.oauth_redirect_base_url.rstrip("/")
    return f"{base}/api/oauth/{platform.lower()}/callback"


def get_oauth_app_config() -> dict[str, Any]:
    """Return configured booleans and redirect URIs without exposing raw client secrets."""
    return {
        "youtube_configured": bool(
            settings.youtube_client_id.strip() and settings.youtube_client_secret.strip()
        ),
        "tiktok_configured": bool(
            settings.tiktok_client_key.strip() and settings.tiktok_client_secret.strip()
        ),
        "instagram_configured": bool(
            settings.instagram_app_id.strip() and settings.instagram_app_secret.strip()
        ),
        "youtube_default_privacy": settings.youtube_default_privacy,
        "tiktok_post_mode": settings.tiktok_post_mode,
        "oauth_redirect_base_url": settings.oauth_redirect_base_url,
        "redirect_uris": {
            "youtube": _redirect_uri("youtube"),
            "tiktok": _redirect_uri("tiktok"),
            "instagram": _redirect_uri("instagram"),
        },
    }


def save_oauth_app_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Update OAuth client credentials & modes in runtime settings and .env."""
    env_updates: dict[str, str] = {}
    field_map = {
        "youtube_client_id": "YOUTUBE_CLIENT_ID",
        "youtube_client_secret": "YOUTUBE_CLIENT_SECRET",
        "youtube_default_privacy": "YOUTUBE_DEFAULT_PRIVACY",
        "tiktok_client_key": "TIKTOK_CLIENT_KEY",
        "tiktok_client_secret": "TIKTOK_CLIENT_SECRET",
        "tiktok_post_mode": "TIKTOK_POST_MODE",
        "instagram_app_id": "INSTAGRAM_APP_ID",
        "instagram_app_secret": "INSTAGRAM_APP_SECRET",
        "oauth_redirect_base_url": "OAUTH_REDIRECT_BASE_URL",
    }
    for attr, env_key in field_map.items():
        val = payload.get(attr)
        if val is None:
            continue
        cleaned = str(val).strip()
        if attr == "oauth_redirect_base_url":
            cleaned = cleaned.rstrip("/") or "http://127.0.0.1:8000"
        elif attr == "youtube_default_privacy":
            cleaned = cleaned.lower()
            if cleaned not in ("public", "private", "unlisted"):
                raise ValueError("youtube_default_privacy must be public, private, or unlisted")
        elif attr == "tiktok_post_mode":
            cleaned = cleaned.lower()
            if cleaned not in ("inbox", "direct"):
                raise ValueError("tiktok_post_mode must be inbox or direct")
        setattr(settings, attr, cleaned)
        env_updates[env_key] = cleaned

    if env_updates:
        persist_env_keys(env_updates)
    return get_oauth_app_config()


def _prune_expired_states() -> None:
    now = time.time()
    expired = [k for k, v in _PENDING_STATES.items() if now - float(v["created_at"]) > _STATE_TTL_SEC]
    for k in expired:
        _PENDING_STATES.pop(k, None)


def build_authorize_url(platform: str, account_id: int) -> dict[str, str]:
    """Generate an official OAuth 2.0 authorization URL and track state/PKCE."""
    _prune_expired_states()
    plat = platform.strip().upper()
    if plat not in ("YOUTUBE", "TIKTOK", "INSTAGRAM"):
        raise ValueError(f"OAuth authorization is not supported for platform: {platform}")

    state = secrets.token_urlsafe(24)
    redirect_uri = _redirect_uri(plat)
    code_verifier = ""

    if plat == "YOUTUBE":
        client_id = settings.youtube_client_id.strip()
        if not client_id:
            raise ValueError("YOUTUBE_CLIENT_ID is not configured yet")
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    elif plat == "TIKTOK":
        client_key = settings.tiktok_client_key.strip()
        if not client_key:
            raise ValueError("TIKTOK_CLIENT_KEY is not configured yet")
        code_verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        scope = (
            "user.info.basic,video.upload,video.publish"
            if settings.tiktok_post_mode == "direct"
            else "user.info.basic,video.upload"
        )
        params = {
            "client_key": client_key,
            "scope": scope,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        auth_url = f"https://www.tiktok.com/v2/auth/authorize/?{urlencode(params)}"
    else:
        app_id = settings.instagram_app_id.strip()
        if not app_id:
            raise ValueError("INSTAGRAM_APP_ID is not configured yet")
        params = {
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "scope": "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement",
            "response_type": "code",
            "state": state,
        }
        auth_url = f"https://www.facebook.com/v21.0/dialog/oauth?{urlencode(params)}"

    _PENDING_STATES[state] = {
        "platform": plat,
        "account_id": int(account_id),
        "created_at": time.time(),
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
    }
    return {
        "auth_url": auth_url,
        "state": state,
        "redirect_uri": redirect_uri,
        "platform": plat,
    }


async def _exchange_youtube_code(
    code: str, redirect_uri: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    resp = await client.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": settings.youtube_client_id.strip(),
            "client_secret": settings.youtube_client_secret.strip(),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    resp.raise_for_status()
    data = resp.json()
    expires_in = int(data.get("expires_in") or 3600)
    return {
        "platform": "YOUTUBE",
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token", ""),
        "token_type": data.get("token_type", "Bearer"),
        "scope": data.get("scope", ""),
        "expires_at": time.time() + expires_in,
        "mode": "oauth",
    }


async def _exchange_tiktok_code(
    code: str, redirect_uri: str, code_verifier: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    resp = await client.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": settings.tiktok_client_key.strip(),
            "client_secret": settings.tiktok_client_secret.strip(),
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError(f"TikTok OAuth error: {data.get('error_description') or data['error']}")
    expires_in = int(data.get("expires_in") or 86400)
    return {
        "platform": "TIKTOK",
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token", ""),
        "open_id": data.get("open_id", ""),
        "scope": data.get("scope", ""),
        "expires_at": time.time() + expires_in,
        "mode": "oauth",
    }


async def _exchange_instagram_code(
    code: str, redirect_uri: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    app_id = settings.instagram_app_id.strip()
    app_secret = settings.instagram_app_secret.strip()
    resp = await client.get(
        "https://graph.facebook.com/v21.0/oauth/access_token",
        params={
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "client_secret": app_secret,
            "code": code,
        },
    )
    resp.raise_for_status()
    short_data = resp.json()
    access_token = short_data["access_token"]
    expires_in = int(short_data.get("expires_in") or 3600)

    long_resp = await client.get(
        "https://graph.facebook.com/v21.0/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": access_token,
        },
    )
    if long_resp.status_code == 200 and long_resp.json().get("access_token"):
        long_data = long_resp.json()
        access_token = long_data["access_token"]
        expires_in = int(long_data.get("expires_in") or 5184000)

    ig_user_id = ""
    ig_username = ""
    acct_resp = await client.get(
        "https://graph.facebook.com/v21.0/me/accounts",
        params={
            "fields": "instagram_business_account{id,username}",
            "access_token": access_token,
        },
    )
    if acct_resp.status_code == 200:
        for page in acct_resp.json().get("data", []):
            ig_acct = page.get("instagram_business_account")
            if isinstance(ig_acct, dict) and ig_acct.get("id"):
                ig_user_id = str(ig_acct["id"])
                ig_username = str(ig_acct.get("username") or "")
                break

    return {
        "platform": "INSTAGRAM",
        "access_token": access_token,
        "ig_user_id": ig_user_id,
        "ig_username": ig_username,
        "expires_at": time.time() + expires_in,
        "mode": "oauth",
    }


async def handle_oauth_callback(
    platform: str,
    code: str,
    state: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Verify OAuth state, exchange authorization code for tokens, and activate account."""
    _prune_expired_states()
    entry = _PENDING_STATES.pop(state, None)
    plat = platform.strip().upper()
    if not entry or entry["platform"] != plat:
        raise ValueError("Invalid or expired OAuth state parameter")

    account_id = int(entry["account_id"])
    account = await get_social_account(account_id, db_path=db_path)
    if not account:
        raise ValueError(f"Social account {account_id} not found")

    redirect_uri = str(entry["redirect_uri"])
    async with build_http_client(timeout=30.0) as client:
        if plat == "YOUTUBE":
            token_data = await _exchange_youtube_code(code, redirect_uri, client)
        elif plat == "TIKTOK":
            token_data = await _exchange_tiktok_code(
                code, redirect_uri, str(entry.get("code_verifier") or ""), client
            )
        elif plat == "INSTAGRAM":
            token_data = await _exchange_instagram_code(code, redirect_uri, client)
        else:
            raise ValueError(f"Unsupported OAuth platform: {plat}")

    save_account_tokens(account, token_data)
    updated = await update_social_account(account_id, {"status": "ACTIVE"}, db_path=db_path)
    return {
        "account": updated or account,
        "oauth": get_account_oauth_status(account),
    }


async def ensure_valid_access_token(account: dict[str, Any]) -> dict[str, Any] | None:
    """Return valid OAuth token data for an account, refreshing automatically when needed."""
    tokens = load_account_tokens(account)
    if not tokens or not str(tokens.get("access_token") or "").strip():
        return None

    expires_at = tokens.get("expires_at")
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    platform = str(account.get("platform") or "").upper()

    needs_refresh = (
        expires_at is not None
        and time.time() >= float(expires_at) - 120.0
        and bool(refresh_token)
    )
    if not needs_refresh:
        return tokens

    async with build_http_client(timeout=30.0) as client:
        if platform == "YOUTUBE" and settings.youtube_client_id.strip():
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": settings.youtube_client_id.strip(),
                    "client_secret": settings.youtube_client_secret.strip(),
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            resp.raise_for_status()
            refreshed = resp.json()
            tokens["access_token"] = refreshed["access_token"]
            if refreshed.get("refresh_token"):
                tokens["refresh_token"] = refreshed["refresh_token"]
            tokens["expires_at"] = time.time() + int(refreshed.get("expires_in") or 3600)
            save_account_tokens(account, tokens)
        elif platform == "TIKTOK" and settings.tiktok_client_key.strip():
            resp = await client.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": settings.tiktok_client_key.strip(),
                    "client_secret": settings.tiktok_client_secret.strip(),
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            resp.raise_for_status()
            refreshed = resp.json()
            if refreshed.get("error"):
                raise RuntimeError(
                    f"TikTok token refresh error: {refreshed.get('error_description') or refreshed['error']}"
                )
            tokens["access_token"] = refreshed["access_token"]
            if refreshed.get("refresh_token"):
                tokens["refresh_token"] = refreshed["refresh_token"]
            tokens["expires_at"] = time.time() + int(refreshed.get("expires_in") or 86400)
            save_account_tokens(account, tokens)

    return tokens
