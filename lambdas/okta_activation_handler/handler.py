"""AWS Lambda handler for Okta event hooks → Slack #joiner-it-ops post.

Wired to a Lambda Function URL (HTTPS, IAM auth=NONE — Okta authenticates with
a shared secret in the Authorization header). Subscribes to one Okta event:

    user.account.update_password

Returns 200 fast even on Slack errors so Okta doesn't redeliver — CloudWatch
captures the post failure for the operator.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import sys
from pathlib import Path

import boto3
import requests

_HERE = Path(__file__).resolve().parent
_SHARED = _HERE.parent / "_shared"
if _SHARED.is_dir():
    sys.path.insert(0, str(_SHARED))

from okta_auth import OktaTokenCache, get_okta_access_token
from slack_util import post_slack, resolve_or_create_channel

SECRETS_REGION = os.environ.get("SECRETS_REGION", "us-west-1")
OKTA_SECRET_NAME = os.environ["OKTA_SECRET_NAME"]
SLACK_BOT_TOKEN_SECRET_NAME = os.environ["SLACK_BOT_TOKEN_SECRET_NAME"]
OKTA_API_CLIENT_ID_SECRET_NAME = os.environ["OKTA_API_CLIENT_ID_SECRET_NAME"]
OKTA_API_PRIVATE_KEY_SECRET_NAME = os.environ["OKTA_API_PRIVATE_KEY_SECRET_NAME"]
OKTA_API_KEY_ID_SECRET_NAME = os.environ["OKTA_API_KEY_ID_SECRET_NAME"]
OKTA_ORG_URL = os.environ["OKTA_ORG_URL"]
SLACK_TEAM_ID = os.environ.get("SLACK_TEAM_ID", "")
JOINER_CHANNEL_NAME = os.environ.get("JOINER_CHANNEL_NAME", "joiner-it-ops")

WATCHED_EVENT_TYPES = {"user.account.update_password"}

_secrets_client = boto3.client("secretsmanager", region_name=SECRETS_REGION)


def _fetch_secret(name: str) -> str:
    return _secrets_client.get_secret_value(SecretId=name)["SecretString"]


_OKTA_SHARED_SECRET = _fetch_secret(OKTA_SECRET_NAME)
_SLACK_BOT_TOKEN = _fetch_secret(SLACK_BOT_TOKEN_SECRET_NAME)
_OKTA_API_CLIENT_ID = _fetch_secret(OKTA_API_CLIENT_ID_SECRET_NAME)
_OKTA_API_PRIVATE_KEY = _fetch_secret(OKTA_API_PRIVATE_KEY_SECRET_NAME)
_OKTA_API_KEY_ID = _fetch_secret(OKTA_API_KEY_ID_SECRET_NAME)

_okta_token_cache = OktaTokenCache()


def _http_response(status: int, body: dict | None = None) -> dict:
    """Lambda Function URL response envelope."""
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body or {}),
    }


def _decode_event_body(event: dict) -> str:
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded") and isinstance(raw, str):
        return base64.b64decode(raw).decode("utf-8")
    return raw


def _okta_access_token() -> str:
    return get_okta_access_token(
        org_url=OKTA_ORG_URL,
        client_id=_OKTA_API_CLIENT_ID,
        key_id=_OKTA_API_KEY_ID,
        private_key=_OKTA_API_PRIVATE_KEY,
        scopes="okta.users.read",
        cache=_okta_token_cache,
    )


def _is_first_activation(user_id: str) -> tuple[bool, str]:
    """Return (is_first_activation, reason). True when lastLogin is empty."""
    try:
        token = _okta_access_token()
        resp = requests.get(
            f"{OKTA_ORG_URL.rstrip('/')}/api/v1/users/{user_id}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=10,
        )
    except requests.RequestException as exc:
        return False, f"okta_lookup_error:{str(exc)[:120]}"
    if resp.status_code != 200:
        return False, f"okta_lookup_http_{resp.status_code}"
    user = resp.json()
    last_login = user.get("lastLogin")
    if not last_login:
        return True, "no_lastLogin_yet"
    return False, f"already_logged_in_at_{last_login}"


def _build_activation_message(login: str, full_name: str, event_time: str) -> tuple[str, list]:
    text = f":white_check_mark: *New hire activated Okta:* {full_name} ({login})"
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*Login:*\n{login}"},
            {"type": "mrkdwn", "text": f"*Activated at:*\n{event_time}"},
            {"type": "mrkdwn", "text": "*Source:*\nOkta event hook → AWS Lambda"},
            {"type": "mrkdwn", "text": "*Status:*\nAccount active — full identity-layer access live"},
        ]},
        {"type": "context", "elements": [
            {"type": "mrkdwn", "text": "Posted by NovaTech IT Ops automation"},
        ]},
    ]
    return text, blocks


def _handle_event_post(event_payload: dict) -> dict:
    """Walk data.events[], dispatch a Slack post for each matching activation event."""
    events = (event_payload.get("data") or {}).get("events", []) or []
    posted = []
    skipped = []
    for ev in events:
        evtype = ev.get("eventType", "")
        if evtype not in WATCHED_EVENT_TYPES:
            skipped.append({"eventType": evtype, "reason": "not_watched"})
            continue

        outcome = (ev.get("outcome") or {}).get("result", "")
        if outcome and outcome != "SUCCESS":
            actor_for_log = ev.get("actor", {}) or {}
            skipped.append({
                "eventType": evtype,
                "login": actor_for_log.get("alternateId", "(unknown)"),
                "reason": "outcome_failure" if outcome == "FAILURE" else f"outcome_{outcome.lower()}",
            })
            continue

        actor = ev.get("actor", {}) or {}
        user_id = actor.get("id", "")
        login = actor.get("alternateId") or actor.get("displayName", "(unknown)")
        full_name = actor.get("displayName") or login
        event_time = ev.get("published", "(unknown)")

        if not user_id:
            skipped.append({"login": login, "reason": "no_actor_id"})
            continue

        is_first, why = _is_first_activation(user_id)
        if not is_first:
            skipped.append({"login": login, "reason": f"not_first_activation:{why}"})
            continue

        ok, channel_id = resolve_or_create_channel(
            _SLACK_BOT_TOKEN, JOINER_CHANNEL_NAME, SLACK_TEAM_ID
        )
        if not ok:
            skipped.append({"login": login, "reason": f"channel:{channel_id}"})
            continue
        text, blocks = _build_activation_message(login, full_name, event_time)
        ok, detail = post_slack(_SLACK_BOT_TOKEN, channel_id, text, blocks)
        if ok:
            posted.append({"login": login, "ts": detail})
        else:
            skipped.append({"login": login, "reason": f"post:{detail}"})
    return {"posted": posted, "skipped": skipped}


def lambda_handler(event, context):  # noqa: ARG001
    """Lambda Function URL entry point."""
    method = (
        event.get("requestContext", {})
        .get("http", {})
        .get("method", "POST")
        .upper()
    )
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if method == "GET":
        challenge = headers.get("x-okta-verification-challenge")
        if not challenge:
            return _http_response(400, {"error": "missing x-okta-verification-challenge header"})
        return _http_response(200, {"verification": challenge})

    if method != "POST":
        return _http_response(405, {"error": f"method {method} not allowed"})

    auth = headers.get("authorization", "")
    if not hmac.compare_digest(auth, _OKTA_SHARED_SECRET):
        return _http_response(401, {"error": "unauthorized"})

    try:
        payload = json.loads(_decode_event_body(event))
    except (json.JSONDecodeError, ValueError) as exc:
        return _http_response(400, {"error": f"invalid json: {exc}"})

    if not isinstance(payload, dict):
        return _http_response(400, {"error": "json body must be an object"})

    result = _handle_event_post(payload)
    print(json.dumps({"event": "okta_hook_processed", **result}))
    return _http_response(200, result)
