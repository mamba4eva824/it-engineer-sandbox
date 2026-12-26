"""AWS Lambda handler for the ohmgym onboarding workflow.

Invoked by EventBridge Scheduler at 09:00 America/Los_Angeles daily.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import boto3
import requests

_HERE = Path(__file__).resolve().parent
_SHARED = _HERE.parent / "_shared"
if _SHARED.is_dir():
    sys.path.insert(0, str(_SHARED))

from okta_auth import OktaTokenCache, get_okta_access_token, search_okta_users
from slack_util import format_user_meta, post_slack, resolve_or_create_channel

SECRETS_REGION = os.environ.get("SECRETS_REGION", "us-west-1")
SLACK_BOT_TOKEN_SECRET_NAME = os.environ["SLACK_BOT_TOKEN_SECRET_NAME"]
OKTA_API_CLIENT_ID_SECRET_NAME = os.environ["OKTA_API_CLIENT_ID_SECRET_NAME"]
OKTA_API_KEY_ID_SECRET_NAME = os.environ["OKTA_API_KEY_ID_SECRET_NAME"]
OKTA_API_PRIVATE_KEY_SECRET_NAME = os.environ["OKTA_API_PRIVATE_KEY_SECRET_NAME"]
OKTA_ORG_URL = os.environ["OKTA_ORG_URL"].rstrip("/")
DYNAMODB_TABLE_NAME = os.environ["DYNAMODB_TABLE_NAME"]
DYNAMODB_TTL_DAYS = int(os.environ.get("DYNAMODB_TTL_DAYS", "90"))
SLACK_TEAM_ID = os.environ.get("SLACK_TEAM_ID", "")
JOINER_CHANNEL_NAME = os.environ.get("JOINER_CHANNEL_NAME", "joiner-it-ops")
ACTIVATE_PACE_SECONDS = float(os.environ.get("ACTIVATE_PACE_SECONDS", "0.2"))

_PT = ZoneInfo("America/Los_Angeles")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_secrets_client = boto3.client("secretsmanager", region_name=SECRETS_REGION)
_dynamodb = boto3.resource("dynamodb", region_name=SECRETS_REGION)
_table = _dynamodb.Table(DYNAMODB_TABLE_NAME)


def _fetch_secret(name: str) -> str:
    return _secrets_client.get_secret_value(SecretId=name)["SecretString"]


_SLACK_BOT_TOKEN = _fetch_secret(SLACK_BOT_TOKEN_SECRET_NAME)
_OKTA_API_CLIENT_ID = _fetch_secret(OKTA_API_CLIENT_ID_SECRET_NAME)
_OKTA_API_PRIVATE_KEY = _fetch_secret(OKTA_API_PRIVATE_KEY_SECRET_NAME)
_OKTA_API_KEY_ID = _fetch_secret(OKTA_API_KEY_ID_SECRET_NAME)

_okta_token_cache = OktaTokenCache()


def _today_pt(override: str | None) -> str:
    """Return strict YYYY-MM-DD in America/Los_Angeles, honoring an override."""
    if override:
        if not _DATE_RE.match(override):
            raise ValueError(f"override_date must be YYYY-MM-DD, got {override!r}")
        date.fromisoformat(override)
        return override
    return datetime.now(_PT).date().isoformat()


def _okta_access_token() -> str:
    return get_okta_access_token(
        org_url=OKTA_ORG_URL,
        client_id=_OKTA_API_CLIENT_ID,
        key_id=_OKTA_API_KEY_ID,
        private_key=_OKTA_API_PRIVATE_KEY,
        scopes="okta.users.read okta.users.manage",
        cache=_okta_token_cache,
    )


def _search_staged_users(today_pt: str) -> list[dict]:
    """Server-side filter Okta users by STAGED or DEPROVISIONED + today's startDate."""
    token = _okta_access_token()
    search = (
        f'(status eq "STAGED" or status eq "DEPROVISIONED") '
        f'and profile.startDate eq "{today_pt}"'
    )
    return search_okta_users(org_url=OKTA_ORG_URL, token=token, search=search)


def _already_activated_today(run_date: str, user_id: str) -> bool:
    resp = _table.get_item(
        Key={"run_date": run_date, "user_id": user_id},
        ConsistentRead=True,
    )
    item = resp.get("Item")
    return bool(item and item.get("status") == "success")


def _activate_user(user_id: str) -> tuple[int, str]:
    """POST to Okta's activate endpoint with sendEmail=true."""
    token = _okta_access_token()
    try:
        resp = requests.post(
            f"{OKTA_ORG_URL}/api/v1/users/{user_id}/lifecycle/activate",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            params={"sendEmail": "true"},
            timeout=10,
        )
    except requests.RequestException as exc:
        return 0, str(exc)[:500]
    if resp.status_code in (200, 204):
        return resp.status_code, ""
    try:
        body = resp.json()
        summary = body.get("errorSummary") or body.get("errorCode") or resp.text
    except ValueError:
        summary = resp.text
    return resp.status_code, summary[:500]


def _record_attempt(
    *,
    run_date: str,
    batch_run_id: str,
    user: dict,
    status: str,
    okta_response_status: int,
    error_message: str,
) -> None:
    profile = user.get("profile") or {}
    now_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ttl_epoch = int((datetime.now(timezone.utc) + timedelta(days=DYNAMODB_TTL_DAYS)).timestamp())
    item = {
        "run_date": run_date,
        "user_id": user["id"],
        "login": profile.get("login", ""),
        "first_name": profile.get("firstName", ""),
        "last_name": profile.get("lastName", ""),
        "department": profile.get("department", ""),
        "role_title": profile.get("role_title", "") or profile.get("title", ""),
        "start_date": profile.get("startDate", ""),
        "status": status,
        "okta_response_status": okta_response_status,
        "error_message": error_message,
        "timestamp_utc": now_utc,
        "batch_run_id": batch_run_id,
        "ttl_epoch": ttl_epoch,
    }
    _table.put_item(Item=item)


def _build_batch_summary_blocks(
    run_date: str,
    activated: list[dict],
    errors: list[dict],
    skipped: list[dict],
    batch_run_id: str,
) -> tuple[str, list]:
    n_act = len(activated)
    n_err = len(errors)
    text = f":rocket: Daily joiner activations — {run_date}: {n_act} activated, {n_err} errors"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"🚀 Daily joiner activations — {run_date}"},
        }
    ]

    if activated:
        lines = [
            f"• {u.get('first_name', '')} {u.get('last_name', '')}".strip()
            + format_user_meta(u)
            + f" ({u.get('login', '')})"
            for u in activated
        ]
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Activated ({n_act}):*\n" + "\n".join(lines)},
        })
    else:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*Activated (0):*\n_No STAGED users with today's startDate._"},
        })

    if errors:
        err_lines = [f"• `{e.get('login', '?')}` — {e.get('error', '?')}" for e in errors]
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Errors ({n_err}):*\n" + "\n".join(err_lines)},
        })

    if skipped:
        skip_lines = [f"• `{s.get('login', '?')}` — {s.get('reason', '?')}" for s in skipped]
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Skipped ({len(skipped)}):*\n" + "\n".join(skip_lines)},
        })

    blocks.append({
        "type": "context",
        "elements": [
            {"type": "mrkdwn", "text": f"batch_run_id: `{batch_run_id}` • run_date_pt: `{run_date}` • Posted by NovaTech IT Ops automation"},
        ],
    })
    return text, blocks


def _post_batch_summary(
    run_date: str,
    activated: list[dict],
    errors: list[dict],
    skipped: list[dict],
    batch_run_id: str,
) -> dict:
    ok, channel_id = resolve_or_create_channel(
        _SLACK_BOT_TOKEN, JOINER_CHANNEL_NAME, SLACK_TEAM_ID
    )
    if not ok:
        return {"posted": False, "reason": f"channel:{channel_id}"}
    text, blocks = _build_batch_summary_blocks(run_date, activated, errors, skipped, batch_run_id)
    ok, detail = post_slack(_SLACK_BOT_TOKEN, channel_id, text, blocks)
    if ok:
        return {"posted": True, "channel": channel_id, "ts": detail}
    return {"posted": False, "reason": f"post:{detail}"}


def lambda_handler(event, context):  # noqa: ARG001
    """Entry point. `event` may contain `override_date` for manual replays."""
    batch_run_id = uuid.uuid4().hex
    override = (event or {}).get("override_date")
    run_date = _today_pt(override)

    activated: list[dict] = []
    errors: list[dict] = []
    skipped: list[dict] = []

    try:
        users = _search_staged_users(run_date)
    except requests.RequestException as exc:
        resp = getattr(exc, "response", None)
        print(json.dumps({
            "event": "okta_search_failed",
            "run_date": run_date,
            "batch_run_id": batch_run_id,
            "http_status": getattr(resp, "status_code", None),
            "error": str(exc)[:500],
        }))
        raise

    for user in users:
        profile = user.get("profile") or {}
        login = profile.get("login", "(unknown)")
        user_id = user.get("id", "")
        if not user_id:
            errors.append({"login": login, "error": "missing_user_id"})
            continue

        if _already_activated_today(run_date, user_id):
            skipped.append({"login": login, "user_id": user_id, "reason": "already_activated_today"})
            continue

        try:
            http_status, err_msg = _activate_user(user_id)
        except requests.RequestException as exc:
            http_status, err_msg = 0, str(exc)[:500]
        if http_status in (200, 204):
            entry = {
                "user_id": user_id,
                "login": login,
                "first_name": profile.get("firstName", ""),
                "last_name": profile.get("lastName", ""),
                "department": profile.get("department", ""),
                "role_title": profile.get("role_title", "") or profile.get("title", ""),
            }
            activated.append(entry)
            _record_attempt(
                run_date=run_date,
                batch_run_id=batch_run_id,
                user=user,
                status="success",
                okta_response_status=http_status,
                error_message="",
            )
        else:
            errors.append({"login": login, "user_id": user_id, "error": err_msg, "http_status": http_status})
            _record_attempt(
                run_date=run_date,
                batch_run_id=batch_run_id,
                user=user,
                status="error",
                okta_response_status=http_status,
                error_message=err_msg,
            )

        if ACTIVATE_PACE_SECONDS > 0:
            time.sleep(ACTIVATE_PACE_SECONDS)

    slack_result = _post_batch_summary(run_date, activated, errors, skipped, batch_run_id)

    summary = {
        "event": "onboarding_batch_complete",
        "run_date": run_date,
        "batch_run_id": batch_run_id,
        "activated_count": len(activated),
        "error_count": len(errors),
        "skipped_count": len(skipped),
        "activated": activated,
        "errors": errors,
        "skipped": skipped,
        "slack": slack_result,
    }
    print(json.dumps(summary))
    return summary
