"""Shared Slack API client used by scripts/slack/ and dashboard/collectors/."""

from __future__ import annotations

import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(REPO_ROOT / ".env")

SLACK_ENTERPRISE_ID = os.getenv("SLACK_ENTERPRISE_ID", "").strip().strip('"')
WEB_API_BASE = "https://slack.com/api"
AUDIT_API_BASE = "https://api.slack.com/audit/v1"
_MAX_RETRY_AFTER_SECONDS = 15


class SlackConfigError(RuntimeError):
    """Raised when Slack credentials are missing or invalid token type."""


class SlackAPIError(Exception):
    """Slack returned HTTP 200 but {'ok': false}."""

    def __init__(self, method: str, error: str, response_body: dict):
        self.method = method
        self.error = error
        self.response_body = response_body
        super().__init__(f"Slack API {method} failed: {error}")


def get_user_token() -> str:
    return os.getenv("SLACK_USER_TOKEN", "").strip().strip('"')


def get_session() -> requests.Session:
    """Build an authenticated requests.Session for Slack API calls."""
    token = get_user_token()
    if not token:
        raise SlackConfigError("SLACK_USER_TOKEN missing from .env")
    if not token.startswith("xoxp-"):
        raise SlackConfigError(
            f"SLACK_USER_TOKEN must start with xoxp- (got {token[:5]}-); "
            "bot tokens (xoxb-) cannot call admin.* or auditlogs:read APIs."
        )
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    })
    return session


def api_url(path: str, audit: bool = False) -> str:
    """Compose a Slack API URL. audit=True routes to the Audit Logs API base."""
    base = AUDIT_API_BASE if audit else WEB_API_BASE
    return f"{base}/{path.lstrip('/')}"


def call(
    session: requests.Session,
    method_path: str,
    params: dict | None = None,
    audit: bool = False,
    max_retries: int = 3,
) -> dict:
    """Execute a GET request against Slack's API with ok-envelope and capped 429 retry."""
    url = api_url(method_path, audit=audit)
    for attempt in range(max_retries + 1):
        resp = session.get(url, params=params, timeout=30)
        if resp.status_code == 429:
            if attempt >= max_retries:
                resp.raise_for_status()
            try:
                retry_after = min(max(int(resp.headers.get("Retry-After", "1")), 1), _MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                retry_after = 1
            time.sleep(retry_after)
            continue
        resp.raise_for_status()
        body = resp.json()
        if audit:
            return body
        if not body.get("ok"):
            raise SlackAPIError(method_path, body.get("error", "unknown"), body)
        return body
    return {}  # unreachable


def paginate(
    session: requests.Session,
    method_path: str,
    params: dict | None = None,
    audit: bool = False,
    items_key: str = "entries",
):
    """Yield items from a cursor-paginated Slack endpoint."""
    next_params = dict(params or {})
    while True:
        body = call(session, method_path, params=next_params, audit=audit)
        yield from body.get(items_key, [])
        cursor = body.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            return
        next_params["cursor"] = cursor
