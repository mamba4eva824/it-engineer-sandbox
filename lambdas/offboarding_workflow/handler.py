"""AWS Lambda handler for the ohmgym offboarding workflow.

Invoked by EventBridge Scheduler at 17:00 America/Los_Angeles daily.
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
LEAVER_CHANNEL_NAME = os.environ.get("LEAVER_CHANNEL_NAME", "leaver-it-ops")
DEACTIVATE_PACE_SECONDS = float(os.environ.get("DEACTIVATE_PACE_SECONDS", "0.2"))

_PT = ZoneInfo("America/Los_Angeles")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_secrets_client = boto3.client("secretsmanager", region_name=SECRETS_REGION)
_dynamodb = boto3.resource("dynamodb", region_name=SECRETS_REGION)
_table = _dynamodb.Table(DYNAMODB_TABLE_NAME)
_events = boto3.client("events", region_name=SECRETS_REGION)

LEAVER_COMPLETED_SOURCE = "ohmgym.offboarding"
LEAVER_COMPLETED_DETAIL_TYPE = "leaver.completed"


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


def _search_active_leavers(today_pt: str) -> list[dict]:
    token = _okta_access_token()
    search = (
        f'(status eq "ACTIVE" or status eq "PROVISIONED") '
        f'and profile.endDate eq "{today_pt}"'
    )
    return search_okta_users(org_url=OKTA_ORG_URL, token=token, search=search)


def _already_deactivated_today(run_date: str, user_id: str) -> bool:
    resp = _table.get_item(
        Key={"run_date": run_date, "user_id": user_id},
        ConsistentRead=True,
    )
    item = resp.get("Item")
    return bool(item and item.get("status") == "success")


def _revoke_sessions(user_id: str) -> tuple[int, str]:
    token = _okta_access_token()
    try:
        resp = requests.delete(
            f"{OKTA_ORG_URL}/api/v1/users/{user_id}/sessions",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=10,
        )
    except requests.RequestException as exc:
        return 0, str(exc)[:500]
    if resp.status_code in (200, 204, 404):
        return resp.status_code, ""
    if resp.status_code == 403:
        print(json.dumps({
            "event": "session_revoke_forbidden",
            "user_id": user_id,
            "http_status": 403,
        }))
        return resp.status_code, ""
    try:
        body = resp.json()
        summary = body.get("errorSummary") or body.get("errorCode") or resp.text
    except ValueError:
        summary = resp.text
    return resp.status_code, summary[:500]


def _deactivate_user(user_id: str) -> tuple[int, str]:
    token = _okta_access_token()
    try:
        resp = requests.post(
            f"{OKTA_ORG_URL}/api/v1/users/{user_id}/lifecycle/deactivate",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=30,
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
    leaver_event_emitted: bool | None = None,
) -> None:
    profile = user.get("profile") or {}
    now_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ttl_epoch = int((datetime.now(timezone.utc) + timedelta(days=DYNAMODB_TTL_DAYS)).timestamp())
    item: dict[str, Any] = {
        "run_date": run_date,
        "user_id": user["id"],
        "login": profile.get("login", ""),
        "first_name": profile.get("firstName", ""),
        "last_name": profile.get("lastName", ""),
        "department": profile.get("department", ""),
        "role_title": profile.get("role_title", "") or profile.get("title", ""),
        # Parity with ohmgym-onboarding-logs attribute name (see public-docs/11).
        "start_date": profile.get("endDate", ""),
        "status": status,
        "okta_response_status": okta_response_status,
        "error_message": error_message,
        "timestamp_utc": now_utc,
        "batch_run_id": batch_run_id,
        "ttl_epoch": ttl_epoch,
    }
    if leaver_event_emitted is not None:
        item["leaver_event_emitted"] = leaver_event_emitted
    _table.put_item(Item=item)


def _emit_leaver_completed(
    *,
    user_email: str,
    okta_id: str,
    run_id: str,
    run_date: str,
    github_username: str | None,
    first_name: str = "",
    last_name: str = "",
) -> None:
    """Publish leaver.completed for the license scanner. Raises on failed entries."""
    detail = {
        "user_email": user_email,
        "okta_id": okta_id,
        "run_id": run_id,
        "run_date": run_date,
        "github_username": github_username or None,
        "first_name": first_name or "",
        "last_name": last_name or "",
    }
    resp = _events.put_events(
        Entries=[{
            "Source": LEAVER_COMPLETED_SOURCE,
            "DetailType": LEAVER_COMPLETED_DETAIL_TYPE,
            "Detail": json.dumps(detail),
        }]
    )
    if resp.get("FailedEntryCount", 0):
        entries = resp.get("Entries") or []
        reason = entries[0].get("ErrorMessage", "put_events failed") if entries else "put_events failed"
        raise RuntimeError(reason[:500])


def _build_batch_summary_blocks(
    run_date: str,
    deactivated: list[dict],
    errors: list[dict],
    skipped: list[dict],
    batch_run_id: str,
) -> tuple[str, list]:
    n_act = len(deactivated)
    n_err = len(errors)
    text = f":no_entry: Daily leaver deactivations — {run_date}: {n_act} deactivated, {n_err} errors"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"🚪 Daily leaver deactivations — {run_date}"},
        }
    ]

    if deactivated:
        lines = [
            f"• {u.get('first_name', '')} {u.get('last_name', '')}".strip()
            + format_user_meta(u)
            + f" ({u.get('login', '')})"
            for u in deactivated
        ]
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Deactivated ({n_act}):*\n" + "\n".join(lines)},
        })
    else:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*Deactivated (0):*\n_No ACTIVE users with today's endDate._"},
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
    deactivated: list[dict],
    errors: list[dict],
    skipped: list[dict],
    batch_run_id: str,
) -> dict:
    ok, channel_id = resolve_or_create_channel(
        _SLACK_BOT_TOKEN, LEAVER_CHANNEL_NAME, SLACK_TEAM_ID
    )
    if not ok:
        return {"posted": False, "reason": f"channel:{channel_id}"}
    text, blocks = _build_batch_summary_blocks(run_date, deactivated, errors, skipped, batch_run_id)
    ok, detail = post_slack(_SLACK_BOT_TOKEN, channel_id, text, blocks)
    if ok:
        return {"posted": True, "channel": channel_id, "ts": detail}
    return {"posted": False, "reason": f"post:{detail}"}


def lambda_handler(event, context):  # noqa: ARG001
    batch_run_id = uuid.uuid4().hex
    override = (event or {}).get("override_date")
    run_date = _today_pt(override)

    deactivated: list[dict] = []
    errors: list[dict] = []
    skipped: list[dict] = []

    try:
        users = _search_active_leavers(run_date)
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
        user_email = profile.get("email") or login
        user_id = user.get("id", "")
        if not user_id:
            errors.append({"login": login, "error": "missing_user_id"})
            continue

        if _already_deactivated_today(run_date, user_id):
            skipped.append({"login": login, "user_id": user_id, "reason": "already_deactivated_today"})
            continue

        try:
            sess_status, sess_err = _revoke_sessions(user_id)
        except requests.RequestException as exc:
            sess_status, sess_err = 0, str(exc)[:500]
        if sess_status not in (200, 204, 403, 404):
            errors.append({
                "login": login,
                "user_id": user_id,
                "error": f"session_revoke: {sess_err}",
                "http_status": sess_status,
            })
            _record_attempt(
                run_date=run_date,
                batch_run_id=batch_run_id,
                user=user,
                status="error",
                okta_response_status=sess_status,
                error_message=f"session_revoke: {sess_err}",
            )
            continue

        try:
            http_status, err_msg = _deactivate_user(user_id)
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
            deactivated.append(entry)
            github_username = (profile.get("githubUsername") or "").strip() or None
            event_emitted = False
            emit_error = ""
            try:
                _emit_leaver_completed(
                    user_email=user_email,
                    okta_id=user_id,
                    run_id=batch_run_id,
                    run_date=run_date,
                    github_username=github_username,
                    first_name=profile.get("firstName", ""),
                    last_name=profile.get("lastName", ""),
                )
                event_emitted = True
            except Exception as exc:
                emit_error = f"leaver_completed_emit: {exc}"[:500]
                print(json.dumps({
                    "event": "leaver_completed_emit_failed",
                    "run_date": run_date,
                    "batch_run_id": batch_run_id,
                    "okta_id": user_id,
                    "login": login,
                    "error": str(exc)[:500],
                }))
                errors.append({
                    "login": login,
                    "user_id": user_id,
                    "error": emit_error,
                })
            _record_attempt(
                run_date=run_date,
                batch_run_id=batch_run_id,
                user=user,
                status="success",
                okta_response_status=http_status,
                error_message=emit_error,
                leaver_event_emitted=event_emitted,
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

        if DEACTIVATE_PACE_SECONDS > 0:
            time.sleep(DEACTIVATE_PACE_SECONDS)

    slack_result = _post_batch_summary(run_date, deactivated, errors, skipped, batch_run_id)

    summary = {
        "event": "offboarding_batch_complete",
        "run_date": run_date,
        "batch_run_id": batch_run_id,
        "deactivated_count": len(deactivated),
        "error_count": len(errors),
        "skipped_count": len(skipped),
        "deactivated": deactivated,
        "errors": errors,
        "skipped": skipped,
        "slack": slack_result,
    }
    print(json.dumps(summary))
    return summary
