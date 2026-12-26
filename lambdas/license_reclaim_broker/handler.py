"""AWS Lambda handler for the ohmgym license reclaim broker.

Invoked via Function URL (IAM auth=NONE; caller authenticates with a shared
secret in the Authorization header — same pattern as okta_activation_handler).
The broker is the ONLY component in the system with GitHub/Linear/Jira write
secrets (ADR-005 / ADR-006). Cursor / CLI skills call it with dry_run=true
first, wait for explicit human confirmation, then call dry_run=false.

Write secrets are loaded LAZILY (only when dry_run=false and an app is
actually eligible for revoke) — so a dry-run request never touches Secrets
Manager for revoke tokens. Only the webhook shared secret is fetched at
module load.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

_HERE = Path(__file__).resolve().parent
_SCRIPTS_LICENSES = _HERE.parent.parent / "scripts" / "licenses"
if _SCRIPTS_LICENSES.is_dir():
    sys.path.insert(0, str(_SCRIPTS_LICENSES))

from github_client import remove_org_member
from jira_client import add_comment, deactivate_user, remove_product_access
from linear_client import DEFAULT_ORG_UUID, suspend_user

SECRETS_REGION = os.environ.get("SECRETS_REGION", "us-west-1")
WEBHOOK_SECRET_NAME = os.environ["WEBHOOK_SECRET_NAME"]
GITHUB_WRITE_SECRET_NAME = os.environ["GITHUB_WRITE_SECRET_NAME"]
LINEAR_WRITE_SECRET_NAME = os.environ["LINEAR_WRITE_SECRET_NAME"]
JIRA_WRITE_SECRET_NAME = os.environ["JIRA_WRITE_SECRET_NAME"]
JIRA_READ_SECRET_NAME = os.environ["JIRA_READ_SECRET_NAME"]
GITHUB_ORG = os.environ.get("GITHUB_ORG", "ohmgym-sandbox")
JIRA_CLOUD_ID = os.environ.get("JIRA_CLOUD_ID", "")
JIRA_EMAIL = os.environ.get("JIRA_EMAIL", "")
LINEAR_ORG_UUID = os.environ.get("LINEAR_ORG_UUID", DEFAULT_ORG_UUID)
DYNAMODB_TABLE_NAME = os.environ["DYNAMODB_TABLE_NAME"]
JIRA_ISSUE_KEY_INDEX = os.environ.get("JIRA_ISSUE_KEY_INDEX", "jira_issue_key-index")

_secrets_client = boto3.client("secretsmanager", region_name=SECRETS_REGION)
_dynamodb = boto3.resource("dynamodb", region_name=SECRETS_REGION)
_table = _dynamodb.Table(DYNAMODB_TABLE_NAME)
_secret_cache: dict[str, str] = {}


def _fetch_secret(name: str) -> str:
    if name not in _secret_cache:
        _secret_cache[name] = _secrets_client.get_secret_value(SecretId=name)["SecretString"]
    return _secret_cache[name]


_WEBHOOK_SECRET = _fetch_secret(WEBHOOK_SECRET_NAME)


def _load_apps_config() -> dict[str, Any]:
    candidates = [
        _HERE / "config" / "licenses" / "apps.json",
        _HERE.parent.parent / "config" / "licenses" / "apps.json",
    ]
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError("config/licenses/apps.json not found")


def _log(payload: dict[str, Any]) -> None:
    print(json.dumps(payload))


def _http_response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _decode_event_body(event: dict[str, Any]) -> str:
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded") and isinstance(raw, str):
        return base64.b64decode(raw).decode("utf-8")
    return raw


def query_by_issue_key(issue_key: str) -> dict[str, Any] | None:
    """Look up the latest scanner row for `issue_key` via the GSI."""
    resp = _table.query(
        IndexName=JIRA_ISSUE_KEY_INDEX,
        KeyConditionExpression=Key("jira_issue_key").eq(issue_key),
    )
    items = resp.get("Items") or []
    if not items:
        return None
    items.sort(key=lambda r: r.get("run_date", ""), reverse=True)
    return items[0]


def _finding_for_app(row: dict[str, Any], app_key: str) -> dict[str, Any] | None:
    for item in row.get("apps") or []:
        if item.get("app") == app_key:
            return item
    return None


def _existing_reclaim(row: dict[str, Any], app_key: str) -> dict[str, Any] | None:
    for item in row.get("reclaim") or []:
        if item.get("app") == app_key:
            return item
    return None


def plan_for_app(app_key: str, row: dict[str, Any]) -> dict[str, Any]:
    """Return a dry-run plan entry for one requested app (never writes).

    Refuses to mark an app eligible when the scan finding is anything other
    than "active" — so `error`, `identity_unresolved`, `not_member`, and
    `skipped` findings are never revoked (P3-R5).
    """
    existing = _existing_reclaim(row, app_key)
    if existing and existing.get("status") == "reclaimed":
        return {"app": app_key, "outcome": "already_reclaimed"}
    finding = _finding_for_app(row, app_key)
    if not finding or finding.get("status") != "active":
        return {
            "app": app_key,
            "outcome": "not_active_in_findings",
            "finding_status": finding.get("status") if finding else None,
        }
    return {
        "app": app_key,
        "outcome": "eligible",
        "action_hint": finding.get("action_hint"),
    }


def validate_request(
    body: dict[str, Any], apps_config: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[str] | None]:
    """Returns (error_response, request, requested_apps). Exactly one of
    error_response or (request, requested_apps) is non-None.
    """
    issue_key = str(body.get("issue_key") or "").strip()
    if not issue_key:
        return _http_response(400, {"error": "issue_key is required"}), None, None
    raw_apps = body.get("apps")
    if not isinstance(raw_apps, list) or not raw_apps:
        return _http_response(400, {"error": "apps must be a non-empty list"}), None, None
    if not all(isinstance(a, str) and a.strip() for a in raw_apps):
        return _http_response(400, {"error": "apps entries must be non-empty strings"}), None, None
    apps = list(dict.fromkeys(a.strip().lower() for a in raw_apps))
    unknown = [a for a in apps if a not in apps_config]
    if unknown:
        return _http_response(400, {"error": f"unknown app(s): {unknown}"}), None, None
    disabled = [a for a in apps if not apps_config[a].get("enabled")]
    if disabled:
        return _http_response(400, {"error": f"disabled app(s): {disabled}"}), None, None
    return None, {
        "issue_key": issue_key,
        "requested_by": str(body.get("requested_by") or "").strip() or "unknown",
        "dry_run": bool(body.get("dry_run", True)),
    }, apps


def _write_secret_name_for(app_key: str) -> str:
    return {
        "github": GITHUB_WRITE_SECRET_NAME,
        "linear": LINEAR_WRITE_SECRET_NAME,
        "jira": JIRA_WRITE_SECRET_NAME,
    }[app_key]


def _revoke_github(row: dict[str, Any], write_token: str) -> dict[str, Any]:
    return remove_org_member(
        org=GITHUB_ORG,
        token=write_token,
        login=row.get("github_username") or None,
    )


def _revoke_linear(row: dict[str, Any], write_token: str) -> dict[str, Any]:
    return suspend_user(
        api_key=write_token,
        email=row["login"],
        expected_org_uuid=LINEAR_ORG_UUID,
    )


def _revoke_jira(row: dict[str, Any], write_token: str, apps_config: dict[str, Any]) -> dict[str, Any]:
    """Try each configured Jira action in order; stop at the first "reclaimed"."""
    read_token = _fetch_secret(JIRA_READ_SECRET_NAME)
    spec = apps_config.get("jira") or {}
    group_name = spec.get("product_group") or "jira-users-buffett-dev"
    group_id = spec.get("product_group_id")
    last: dict[str, Any] | None = None
    for action in spec.get("actions") or ["remove_product_access"]:
        if action == "remove_product_access":
            result = remove_product_access(
                email=row["login"],
                write_token=write_token,
                read_token=read_token,
                auth_email=JIRA_EMAIL,
                cloud_id=JIRA_CLOUD_ID,
                group_name=group_name,
                group_id=group_id,
            )
        elif action == "deactivate_user":
            result = deactivate_user(
                email=row["login"],
                write_token=write_token,
                read_token=read_token,
                auth_email=JIRA_EMAIL,
                cloud_id=JIRA_CLOUD_ID,
            )
        else:
            continue
        if result.get("status") == "reclaimed":
            return result
        last = result
    return last or {
        "app": "jira",
        "status": "error",
        "error_class": "misconfig",
        "retryable": False,
        "error": "no jira write action configured",
    }


def revoke_one(app_key: str, row: dict[str, Any], apps_config: dict[str, Any]) -> dict[str, Any]:
    write_token = _fetch_secret(_write_secret_name_for(app_key))
    if app_key == "jira":
        return _revoke_jira(row, write_token, apps_config)
    if app_key == "linear":
        return _revoke_linear(row, write_token)
    if app_key == "github":
        return _revoke_github(row, write_token)
    return {
        "app": app_key,
        "status": "error",
        "error_class": "misconfig",
        "retryable": False,
        "error": f"no revoke action wired for {app_key}",
    }


def update_reclaim(row: dict[str, Any], results: list[dict[str, Any]], requested_by: str) -> str:
    """Merge new per-app outcomes onto the row's `reclaim` list; return the
    row's new overall status (`reclaimed` if every active app succeeded and
    no unresolved scan errors remain, else `partial`).
    """
    merged_by_app = {r["app"]: r for r in (row.get("reclaim") or [])}
    for res in results:
        merged_by_app[res["app"]] = res
    merged = list(merged_by_app.values())

    active_apps = [a["app"] for a in row.get("apps") or [] if a.get("status") == "active"]
    has_scan_errors = any(a.get("status") == "error" for a in row.get("apps") or [])
    all_reclaimed = (
        bool(active_apps)
        and not has_scan_errors
        and all((merged_by_app.get(a) or {}).get("status") == "reclaimed" for a in active_apps)
    )
    new_status = "reclaimed" if all_reclaimed else "partial"

    _table.update_item(
        Key={"run_date": row["run_date"], "user_id": row["user_id"]},
        UpdateExpression="SET reclaim = :r, #s = :s, reclaimed_by = :rb, reclaimed_at = :ra",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":r": merged,
            ":s": new_status,
            ":rb": requested_by,
            ":ra": _now_iso(),
        },
    )
    return new_status


def post_jira_comment(issue_key: str, results: list[dict[str, Any]]) -> None:
    try:
        read_token = _fetch_secret(JIRA_READ_SECRET_NAME)
        lines = [f"{r['app']}: {r.get('status', r.get('outcome'))}" for r in results]
        status, body = add_comment(
            cloud_id=JIRA_CLOUD_ID,
            auth_email=JIRA_EMAIL,
            token=read_token,
            issue_key=issue_key,
            text="License reclaim broker results:\n" + "\n".join(lines),
        )
        if status not in (200, 201):
            _log({
                "event": "broker_comment_failed",
                "issue_key": issue_key,
                "http_status": status,
                "error": str(body)[:500],
            })
    except Exception as exc:  # best-effort; never raises (mirrors scanner Slack contract)
        _log({"event": "broker_comment_failed", "issue_key": issue_key, "error": str(exc)[:500]})


def lambda_handler(event, context):  # noqa: ARG001
    """Lambda Function URL entry point. `event` is the Lambda URL event format."""
    method = event.get("requestContext", {}).get("http", {}).get("method", "POST").upper()
    if method != "POST":
        return _http_response(405, {"error": f"method {method} not allowed"})

    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if not hmac.compare_digest(headers.get("authorization", ""), _WEBHOOK_SECRET):
        return _http_response(401, {"error": "unauthorized"})

    try:
        body = json.loads(_decode_event_body(event))
    except (json.JSONDecodeError, ValueError) as exc:
        return _http_response(400, {"error": f"invalid json: {exc}"})

    if not isinstance(body, dict):
        return _http_response(400, {"error": "json body must be an object"})

    apps_config = _load_apps_config()
    error_response, req, requested_apps = validate_request(body, apps_config)
    if error_response:
        return error_response

    row = query_by_issue_key(req["issue_key"])
    if not row:
        return _http_response(404, {"error": f"no findings for issue_key {req['issue_key']}"})

    plan = [plan_for_app(app_key, row) for app_key in requested_apps]

    if req["dry_run"]:
        result = {
            "event": "license_reclaim_plan",
            "dry_run": True,
            "issue_key": req["issue_key"],
            "plan": plan,
        }
        _log(result)
        return _http_response(200, result)

    eligible = {p["app"] for p in plan if p["outcome"] == "eligible"}
    results: list[dict[str, Any]] = []
    for p in plan:
        if p["app"] not in eligible:
            results.append({"app": p["app"], "outcome": p["outcome"]})
            continue
        try:
            outcome = revoke_one(p["app"], row, apps_config)
        except Exception as exc:
            outcome = {
                "status": "error",
                "error_class": "retryable",
                "retryable": True,
                "error": str(exc)[:500],
            }
            _log({
                "event": "broker_connector_error",
                "app": p["app"],
                "issue_key": req["issue_key"],
                "error": str(exc)[:500],
            })
        results.append({**outcome, "app": p["app"], "requested_by": req["requested_by"], "at": _now_iso()})

    new_status = None
    if eligible:
        new_status = update_reclaim(row, [r for r in results if r["app"] in eligible], req["requested_by"])
        post_jira_comment(req["issue_key"], results)

    response = {
        "event": "license_reclaim_complete",
        "dry_run": False,
        "issue_key": req["issue_key"],
        "requested_by": req["requested_by"],
        "row_status": new_status,
        "results": results,
    }
    _log(response)
    return _http_response(200, response)
