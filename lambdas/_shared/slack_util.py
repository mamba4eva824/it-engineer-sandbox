"""Shared Slack Web API helpers for AWS Lambda handlers (vendored at build time).

Kept dependency-minimal (requests only) and self-contained so build.sh can copy
this single module directly into each Lambda deployment zip without Lambda Layers.
"""
from __future__ import annotations

import time
from typing import Any

import requests

# Warm-container cache: (team_id, channel_name) -> channel_id.
_CHANNEL_CACHE: dict[tuple[str, str], str] = {}
_MAX_RETRY_AFTER_SECONDS = 5


def clear_channel_cache() -> None:
    """Clear the warm-container channel cache (used by tests)."""
    _CHANNEL_CACHE.clear()


def _request_json(method: str, url: str, *, timeout: int = 10, **kwargs: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Perform an HTTP request with one capped 429 retry and safe JSON parsing."""
    for attempt in range(2):
        try:
            resp = requests.request(method, url, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            return None, str(exc)[:200] or exc.__class__.__name__

        if resp.status_code == 429 and attempt == 0:
            raw_wait = resp.headers.get("Retry-After", "1")
            try:
                wait = min(max(float(raw_wait), 0.1), _MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                wait = 1.0
            time.sleep(wait)
            continue

        if resp.status_code >= 400:
            return None, f"http_{resp.status_code}"

        try:
            body = resp.json()
        except ValueError:
            return None, f"invalid_json_http_{resp.status_code}"

        if not isinstance(body, dict):
            return None, "unexpected_response_shape"
        return body, None

    return None, "http_429"


def _join_channel(bot_token: str, channel_id: str, timeout: int = 10) -> None:
    """Best-effort conversations.join so bot tokens can post to public channels."""
    _request_json(
        "POST",
        "https://slack.com/api/conversations.join",
        headers={
            "Authorization": f"Bearer {bot_token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        json={"channel": channel_id},
        timeout=timeout,
    )


def resolve_or_create_channel(
    bot_token: str,
    channel_name: str,
    team_id: str,
    *,
    timeout: int = 10,
    list_timeout: int = 15,
) -> tuple[bool, str]:
    """Resolve a public channel by name, creating (and joining) it if needed.

    Returns (ok, channel_id | error_code). Never raises on network/JSON errors.
    """
    if not team_id:
        return False, "missing_team_id_env"

    cache_key = (team_id, channel_name)
    cached = _CHANNEL_CACHE.get(cache_key)
    if cached:
        return True, cached

    headers = {"Authorization": f"Bearer {bot_token}"}
    create_resp, err = _request_json(
        "POST",
        "https://slack.com/api/conversations.create",
        headers={**headers, "Content-Type": "application/json; charset=utf-8"},
        json={"name": channel_name, "is_private": False, "team_id": team_id},
        timeout=timeout,
    )
    if err is not None:
        return False, err
    assert create_resp is not None
    if create_resp.get("ok"):
        channel_id = create_resp["channel"]["id"]
        _CHANNEL_CACHE[cache_key] = channel_id
        return True, channel_id
    if create_resp.get("error") not in ("name_taken", "channel_name_already_taken"):
        return False, create_resp.get("error", "create_failed")

    cursor = ""
    while True:
        params = {
            "limit": "200",
            "types": "public_channel",
            "team_id": team_id,
        }
        if cursor:
            params["cursor"] = cursor
        list_resp, err = _request_json(
            "GET",
            "https://slack.com/api/conversations.list",
            headers=headers,
            params=params,
            timeout=list_timeout,
        )
        if err is not None:
            return False, err
        assert list_resp is not None
        if not list_resp.get("ok"):
            return False, list_resp.get("error", "list_failed")
        for ch in list_resp.get("channels", []):
            if ch.get("name") == channel_name:
                channel_id = ch["id"]
                _join_channel(bot_token, channel_id, timeout=timeout)
                _CHANNEL_CACHE[cache_key] = channel_id
                return True, channel_id
        cursor = list_resp.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            return False, "channel_not_found"


def post_slack(
    bot_token: str,
    channel_id: str,
    text: str,
    blocks: list[dict[str, Any]] | None = None,
    *,
    timeout: int = 10,
) -> tuple[bool, str]:
    """Send a chat.postMessage call. Returns (ok, ts | error_code). Never raises."""
    payload: dict[str, Any] = {"channel": channel_id, "text": text}
    if blocks is not None:
        payload["blocks"] = blocks

    body, err = _request_json(
        "POST",
        "https://slack.com/api/chat.postMessage",
        headers={
            "Authorization": f"Bearer {bot_token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        json=payload,
        timeout=timeout,
    )
    if err is not None:
        return False, err
    assert body is not None
    if not body.get("ok"):
        return False, body.get("error", "unknown")
    return True, body.get("ts", "")


def format_user_meta(user: dict[str, Any]) -> str:
    """Safely format optional role_title and department without KeyError or stray commas."""
    parts = [p for p in (user.get("role_title"), user.get("department")) if p]
    return f" — {', '.join(parts)}" if parts else ""
