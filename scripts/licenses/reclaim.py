#!/usr/bin/env python3
"""License reclaim CLI (Phase 3) — dry-run by default."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
LICENSES_DIR = Path(__file__).resolve().parent


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_apps(raw: str) -> list[str]:
    return list(dict.fromkeys(a.strip().lower() for a in raw.split(",") if a.strip()))


def _dynamodb_table():
    import boto3

    region = os.environ.get("AWS_REGION", "us-west-1")
    table_name = os.environ.get("DYNAMODB_TABLE_NAME", "ohmgym-license-reclaim-logs")
    return boto3.resource("dynamodb", region_name=region).Table(table_name)


def _query_by_issue_key(issue_key: str) -> dict[str, Any] | None:
    table = _dynamodb_table()
    index_name = os.environ.get("DYNAMODB_ISSUE_KEY_INDEX", "jira_issue_key-index")
    resp = table.query(
        IndexName=index_name,
        KeyConditionExpression="jira_issue_key = :k",
        ExpressionAttributeValues={":k": issue_key},
    )
    items = resp.get("Items") or []
    if not items:
        return None
    items.sort(key=lambda r: r.get("run_date", ""), reverse=True)
    return items[0]


def _finding_for_app(row: dict[str, Any], app_key: str) -> dict[str, Any] | None:
    for f in row.get("apps") or []:
        if f.get("app") == app_key:
            return f
    return None


def _existing_reclaim(row: dict[str, Any], app_key: str) -> dict[str, Any] | None:
    for r in row.get("reclaim") or []:
        if r.get("app") == app_key:
            return r
    return None


def _plan_for_app(app_key: str, row: dict[str, Any]) -> dict[str, Any]:
    existing = _existing_reclaim(row, app_key)
    if existing and existing.get("status") == "reclaimed":
        return {"app": app_key, "outcome": "already_reclaimed"}
    finding = _finding_for_app(row, app_key)
    if not finding or finding.get("status") != "active":
        return {"app": app_key, "outcome": "not_active_in_findings"}
    return {"app": app_key, "outcome": "eligible"}


def _load_apps_config() -> dict[str, Any]:
    path = ROOT / "config" / "licenses" / "apps.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _revoke_one_local(app_key: str, row: dict[str, Any], apps_config: dict[str, Any]) -> dict[str, Any]:
    sys.path.insert(0, str(LICENSES_DIR))
    from github_client import remove_org_member
    from jira_client import deactivate_user, remove_product_access
    from linear_client import DEFAULT_ORG_UUID, suspend_user

    if app_key == "github":
        write_token = os.environ.get("GITHUB_WRITE_TOKEN") or os.environ.get("GITHUB_READ_TOKEN", "")
        return remove_org_member(
            org=os.environ.get("GITHUB_ORG", "ohmgym-sandbox"),
            token=write_token,
            login=row.get("github_username") or None,
        )
    if app_key == "linear":
        write_key = os.environ.get("LINEAR_WRITE_KEY") or os.environ.get("LINEAR_API_KEY", "")
        return suspend_user(
            api_key=write_key,
            email=row["login"],
            expected_org_uuid=os.environ.get("LINEAR_ORG_UUID", DEFAULT_ORG_UUID),
        )
    if app_key == "jira":
        write_token = os.environ.get("JIRA_WRITE_TOKEN") or os.environ.get("JIRA_API_TOKEN", "")
        read_token = os.environ.get("JIRA_API_TOKEN", "")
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
                    auth_email=os.environ.get("JIRA_EMAIL", ""),
                    cloud_id=os.environ.get("JIRA_CLOUD_ID", ""),
                    group_name=group_name,
                    group_id=group_id,
                )
            elif action == "deactivate_user":
                result = deactivate_user(
                    email=row["login"],
                    write_token=write_token,
                    read_token=read_token,
                    auth_email=os.environ.get("JIRA_EMAIL", ""),
                    cloud_id=os.environ.get("JIRA_CLOUD_ID", ""),
                )
            else:
                continue
            if result.get("status") == "reclaimed":
                return result
            last = result
        return last or {"app": "jira", "status": "error", "error_class": "misconfig", "error": "no jira action configured"}
    return {"app": app_key, "status": "error", "error_class": "misconfig", "error": f"no revoke action for {app_key}"}


def _update_reclaim_local(row: dict[str, Any], results: list[dict[str, Any]], requested_by: str) -> str:
    table = _dynamodb_table()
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

    table.update_item(
        Key={"run_date": row["run_date"], "user_id": row["user_id"]},
        UpdateExpression="SET reclaim = :r, #s = :s, reclaimed_by = :rb, reclaimed_at = :ra",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":r": merged, ":s": new_status, ":rb": requested_by, ":ra": _now_iso()},
    )
    return new_status


def _run_local(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    apps_config = _load_apps_config()
    requested_apps = _parse_apps(args.apps)
    if not requested_apps:
        return {"error": "apps must include at least one app key"}, 1
    unknown = [a for a in requested_apps if a not in apps_config]
    if unknown:
        return {"error": f"unknown app(s): {unknown}"}, 1
    disabled = [a for a in requested_apps if not apps_config[a].get("enabled")]
    if disabled:
        return {"error": f"disabled app(s): {disabled}"}, 1

    row = _query_by_issue_key(args.issue)
    if not row:
        return {"error": f"no findings for issue_key {args.issue}"}, 1

    plan = [_plan_for_app(a, row) for a in requested_apps]

    if not args.apply:
        return {
            "event": "license_reclaim_plan",
            "dry_run": True,
            "issue_key": args.issue,
            "plan": plan,
        }, 0

    eligible = {p["app"] for p in plan if p["outcome"] == "eligible"}
    results = []
    for p in plan:
        if p["app"] not in eligible:
            results.append({"app": p["app"], "outcome": p["outcome"]})
            continue
        try:
            outcome = _revoke_one_local(p["app"], row, apps_config)
        except Exception as exc:
            outcome = {
                "status": "error",
                "error_class": "retryable",
                "retryable": True,
                "error": str(exc)[:500],
            }
        results.append({**outcome, "app": p["app"], "requested_by": args.requested_by, "at": _now_iso()})

    row_status = None
    if eligible:
        row_status = _update_reclaim_local(row, [r for r in results if r["app"] in eligible], args.requested_by)

    return {
        "event": "license_reclaim_complete",
        "dry_run": False,
        "issue_key": args.issue,
        "requested_by": args.requested_by,
        "row_status": row_status,
        "results": results,
    }, 0


def _run_invoke(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    import requests

    requested_apps = _parse_apps(args.apps)
    if not requested_apps:
        return {"error": "apps must include at least one app key"}, 1

    url = os.environ.get("BROKER_FUNCTION_URL", "")
    secret = os.environ.get("BROKER_WEBHOOK_SECRET", "")
    if not url:
        return {"error": "BROKER_FUNCTION_URL is not set (see terraform output broker_function_url)"}, 1
    if not secret:
        return {"error": "BROKER_WEBHOOK_SECRET is not set (see terraform output broker_webhook_secret_name)"}, 1

    payload = {
        "issue_key": args.issue,
        "requested_by": args.requested_by,
        "apps": requested_apps,
        "dry_run": not args.apply,
    }
    resp = requests.post(
        url,
        headers={"Authorization": secret, "Content-Type": "application/json"},
        json=payload,
        timeout=95,
    )
    try:
        body = resp.json()
    except ValueError:
        body = {"http_status": resp.status_code, "raw": resp.text}
    exit_code = 1 if resp.status_code >= 400 or (isinstance(body, dict) and "error" in body) else 0
    return body, exit_code


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="License reclaim broker CLI (Phase 3)")
    parser.add_argument("--issue", required=True, help="JSM issue key, e.g. SUP-2")
    parser.add_argument("--apps", required=True, help="Comma-separated app keys, e.g. github,linear")
    parser.add_argument(
        "--requested-by",
        default=os.environ.get("JIRA_EMAIL", "cli"),
        help="Recorded on the reclaim row / broker log as the human who requested this.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Perform the live revoke. Without this flag the command always dry-runs (repo convention).",
    )
    parser.add_argument(
        "--invoke",
        action="store_true",
        help="Call the deployed broker Function URL instead of running connectors locally.",
    )
    args = parser.parse_args()

    result, exit_code = _run_invoke(args) if args.invoke else _run_local(args)
    print(json.dumps(result, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
