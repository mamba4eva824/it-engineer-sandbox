"""High-level Slack notification helpers for CLI JML lifecycle events.

Channel split:
  #joiner-it-ops  — welcome email sent
  #leaver-it-ops  — Okta account deactivated

Lambda batch summaries and activation posts use lambdas/_shared/slack_util.py.
"""

from __future__ import annotations

import os

from _client import SlackAPIError, api_url
from _post import bot_session_if_configured, post, post_message

JOINER_CHANNEL = "joiner-it-ops"
LEAVER_CHANNEL = "leaver-it-ops"


def _resolve_channel_id_with_team(bot_session, name: str, team_id: str) -> str:
    """conversations.list with explicit team_id (required for org-installed bots)."""
    cursor = ""
    while True:
        params = {"limit": "200", "types": "public_channel", "team_id": team_id}
        if cursor:
            params["cursor"] = cursor
        resp = bot_session.get(api_url("conversations.list"), params=params, timeout=30)
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            raise SlackAPIError("conversations.list", body.get("error", "unknown"), body)
        for ch in body.get("channels", []):
            if ch.get("name") == name:
                return ch["id"]
        cursor = body.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            break
    raise SlackAPIError("conversations.list", "channel_not_found", {"name": name, "team_id": team_id})


def _workspace_team_id() -> str:
    team_id = (os.getenv("SLACK_TEAM_ID", "") or "").strip().strip('"')
    if not team_id:
        raise SlackAPIError(
            "conversations.create",
            "missing_team_id_env",
            {"hint": "Set SLACK_TEAM_ID=T... (workspace id, NOT enterprise id) in .env"},
        )
    return team_id


def ensure_channel(bot_session, name: str) -> str:
    """Resolve a public channel by name, creating and joining it if needed."""
    wanted = name.lstrip("#")
    team_id = _workspace_team_id()
    try:
        payload = post(
            bot_session,
            "conversations.create",
            {"name": wanted, "is_private": False, "team_id": team_id},
        )
        return payload["channel"]["id"]
    except SlackAPIError as e:
        if e.error not in ("name_taken", "channel_name_already_taken"):
            raise
    channel_id = _resolve_channel_id_with_team(bot_session, wanted, team_id)
    try:
        post(bot_session, "conversations.join", {"channel": channel_id})
    except SlackAPIError as e:
        if e.error not in ("already_in_channel", "method_not_supported_for_channel_type"):
            raise
    return channel_id


def _post_block(bot_session, channel_id: str, text: str, fields: list[tuple[str, str]]) -> str:
    section_fields = [{"type": "mrkdwn", "text": f"*{k}:*\n{v}"} for k, v in fields]
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "section", "fields": section_fields},
        {"type": "context", "elements": [
            {"type": "mrkdwn", "text": "Posted by NovaTech IT Ops automation"},
        ]},
    ]
    return post_message(bot_session, channel_id, text, blocks=blocks)


def _send_notification(
    bot_session,
    channel_name: str,
    text: str,
    fields: list[tuple[str, str]],
    *,
    dry_run: bool = False,
) -> dict:
    if dry_run:
        return {"skipped": False, "dry_run": True, "channel_name": channel_name, "text": text}
    if bot_session is None:
        return {"skipped": True, "reason": "no_bot_token"}
    try:
        channel_id = ensure_channel(bot_session, channel_name)
        ts = _post_block(bot_session, channel_id, text, fields)
    except SlackAPIError as e:
        return {"skipped": True, "reason": e.error}
    return {"skipped": False, "channel": channel_id, "ts": ts, "text": text}


def post_joiner_welcome_sent(
    bot_session,
    full_name: str,
    login: str,
    department: str,
    role_title: str,
    *,
    dry_run: bool = False,
    channel_name: str = JOINER_CHANNEL,
) -> dict:
    """Post to #joiner-it-ops when the activation email is dispatched."""
    text = f":incoming_envelope: *Welcome email sent to new hire:* {full_name} ({login})"
    fields = [
        ("Department", department),
        ("Role", role_title),
        ("Login", login),
        ("Status", "Activation email dispatched — awaiting password set"),
    ]
    return _send_notification(bot_session, channel_name, text, fields, dry_run=dry_run)


def post_leaver_deactivated(
    bot_session,
    full_name: str,
    login: str,
    department: str,
    manager_email: str,
    *,
    dry_run: bool = False,
    channel_name: str = LEAVER_CHANNEL,
) -> dict:
    """Post to #leaver-it-ops when the Okta account is deactivated."""
    text = f":no_entry: *Leaver Okta account deactivated:* {full_name} ({login})"
    fields = [
        ("Department", department),
        ("Manager", manager_email or "(unset)"),
        ("Login", login),
        ("Status", "DEPROVISIONED — sessions revoked, SCIM cascade fired to Slack"),
    ]
    return _send_notification(bot_session, channel_name, text, fields, dry_run=dry_run)


if __name__ == "__main__":
    import json
    import sys

    bot = bot_session_if_configured()
    if bot is None:
        print("ERROR: SLACK_BOT_TOKEN not set; cannot smoke-test notify.py")
        sys.exit(1)

    print("Smoke test 1/2: post_joiner_welcome_sent → #joiner-it-ops")
    print(json.dumps(post_joiner_welcome_sent(
        bot, "Smoke Test Joiner", "smoke.test@ohmgym.com", "Engineering", "Smoke Tester",
    ), indent=2))
    print()

    print("Smoke test 2/2: post_leaver_deactivated → #leaver-it-ops")
    print(json.dumps(post_leaver_deactivated(
        bot, "Smoke Test Leaver", "smoke.leaver@ohmgym.com", "Engineering", "manager@ohmgym.com",
    ), indent=2))
