"""Linear workspace membership scan and suspend.

Ignores *.linear.app identities; wrong org is misconfig.
Paginates users via GraphQL cursor pagination (backward-compatible when mocks
omit pageInfo).
"""
from __future__ import annotations

from typing import Any

import requests

from http_util import finding, request_with_retry, truncate_error

SEAT_TYPE = "workspace_member"
ACTION_HINT = "suspend_user"
DEFAULT_ORG_UUID = "2cb9e2d3-f42b-42a1-a066-8bc4006c2624"
GRAPHQL_URL = "https://api.linear.app/graphql"
QUERY = """
query LicenseScanUsers($after: String) {
  organization { id }
  users(first: 100, after: $after) {
    nodes {
      id
      email
      active
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""

SUSPEND_MUTATION = """
mutation UserSuspend($id: String!) {
  userSuspend(id: $id) {
    success
  }
}
"""


def _linear_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": api_key,
        "Content-Type": "application/json",
    }


def _linear_post(api_key: str, payload: dict[str, Any], timeout: int = 15):
    return request_with_retry(
        "POST",
        GRAPHQL_URL,
        headers=_linear_headers(api_key),
        json=payload,
        timeout=timeout,
    )


def _linear_http_error(resp: requests.Response) -> dict[str, Any]:
    if resp.status_code in (401, 403):
        return finding(
            app="linear",
            status="error",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            error_class="misconfig",
            http_status=resp.status_code,
            retryable=False,
            error=truncate_error(resp.text) or f"Linear HTTP {resp.status_code}",
        )
    if resp.status_code == 429 or resp.status_code >= 500:
        return finding(
            app="linear",
            status="error",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            error_class="retryable",
            http_status=resp.status_code,
            retryable=True,
            error=truncate_error(resp.text) or f"Linear HTTP {resp.status_code}",
        )
    return finding(
        app="linear",
        status="error",
        seat_type=SEAT_TYPE,
        action_hint=ACTION_HINT,
        error_class="misconfig",
        http_status=resp.status_code,
        retryable=False,
        error=truncate_error(resp.text) or f"Linear HTTP {resp.status_code}",
    )


def _fetch_all_users(
    api_key: str,
    expected_org_uuid: str,
) -> tuple[list[dict[str, Any]] | None, int | None, dict[str, Any] | None]:
    """Fetch all Linear users across GraphQL pages.

    Returns (nodes, last_http_status, error_finding).
    """
    nodes: list[dict[str, Any]] = []
    after: str | None = None
    last_status = 200

    for _ in range(50):
        variables: dict[str, Any] = {}
        if after is not None:
            variables["after"] = after
        try:
            resp = _linear_post(api_key, {"query": QUERY, "variables": variables})
        except (requests.Timeout, requests.ConnectionError) as exc:
            return None, None, finding(
                app="linear",
                status="error",
                seat_type=SEAT_TYPE,
                action_hint=ACTION_HINT,
                error_class="retryable",
                retryable=True,
                error=str(exc),
            )

        last_status = resp.status_code
        if resp.status_code != 200:
            return None, last_status, _linear_http_error(resp)

        try:
            body = resp.json()
        except ValueError:
            return None, last_status, finding(
                app="linear",
                status="error",
                seat_type=SEAT_TYPE,
                action_hint=ACTION_HINT,
                error_class="retryable",
                http_status=resp.status_code,
                retryable=True,
                error="Linear GraphQL transport failure: non-JSON body",
            )

        gql_errors = body.get("errors") or []
        data = body.get("data") or {}
        if gql_errors and not data:
            return None, last_status, finding(
                app="linear",
                status="error",
                seat_type=SEAT_TYPE,
                action_hint=ACTION_HINT,
                error_class="retryable",
                http_status=resp.status_code,
                retryable=True,
                error=truncate_error(str(gql_errors[0])) or "Linear GraphQL transport failure",
            )

        org_id = (data.get("organization") or {}).get("id")
        if org_id and org_id != expected_org_uuid:
            return None, last_status, finding(
                app="linear",
                status="error",
                seat_type=SEAT_TYPE,
                action_hint=ACTION_HINT,
                error_class="misconfig",
                http_status=resp.status_code,
                retryable=False,
                error=f"Linear viewer org {org_id} != {expected_org_uuid}",
            )

        users_conn = data.get("users") or {}
        nodes.extend(users_conn.get("nodes") or [])
        page_info = users_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            return nodes, last_status, None
        next_cursor = page_info.get("endCursor")
        if not next_cursor or next_cursor == after:
            return nodes, last_status, None
        after = next_cursor

    return None, last_status, finding(
        app="linear",
        status="error",
        seat_type=SEAT_TYPE,
        action_hint=ACTION_HINT,
        error_class="retryable",
        http_status=last_status,
        retryable=True,
        error="Linear pagination exceeded 50 pages",
    )


def scan_linear(
    *,
    api_key: str,
    email: str,
    expected_org_uuid: str = DEFAULT_ORG_UUID,
) -> dict[str, Any]:
    nodes, http_status, err_finding = _fetch_all_users(api_key, expected_org_uuid)
    if err_finding is not None:
        return err_finding

    email_l = email.lower()
    for node in nodes or []:
        node_email = (node.get("email") or "").lower()
        if not node_email or node_email.endswith(".linear.app"):
            continue
        if node_email == email_l and node.get("active"):
            return finding(
                app="linear",
                status="active",
                seat_type=SEAT_TYPE,
                action_hint=ACTION_HINT,
                http_status=http_status,
            )
    return finding(
        app="linear",
        status="not_member",
        seat_type=SEAT_TYPE,
        action_hint=ACTION_HINT,
        http_status=http_status,
    )


def suspend_user(
    *,
    api_key: str,
    email: str,
    expected_org_uuid: str = DEFAULT_ORG_UUID,
) -> dict[str, Any]:
    """Look up the human by email, then userSuspend. Already inactive is idempotent."""
    nodes, http_status, err_finding = _fetch_all_users(api_key, expected_org_uuid)
    if err_finding is not None:
        return err_finding

    email_l = email.lower()
    match = None
    for node in nodes or []:
        node_email = (node.get("email") or "").lower()
        if not node_email or node_email.endswith(".linear.app"):
            continue
        if node_email == email_l:
            match = node
            break

    if not match or not match.get("id"):
        return finding(
            app="linear",
            status="reclaimed",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            http_status=http_status,
            error="Linear user already absent",
        )
    if match.get("active") is False:
        return finding(
            app="linear",
            status="reclaimed",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            http_status=http_status,
            error="Linear user already suspended",
        )

    try:
        mut = _linear_post(
            api_key,
            {"query": SUSPEND_MUTATION, "variables": {"id": match["id"]}},
        )
    except (requests.Timeout, requests.ConnectionError) as exc:
        return finding(
            app="linear",
            status="error",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            error_class="retryable",
            retryable=True,
            error=str(exc),
        )

    if mut.status_code != 200:
        return _linear_http_error(mut)

    try:
        mut_body = mut.json()
    except ValueError:
        return finding(
            app="linear",
            status="error",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            error_class="retryable",
            http_status=mut.status_code,
            retryable=True,
            error="Linear GraphQL transport failure: non-JSON body",
        )

    mut_errors = mut_body.get("errors") or []
    success = ((mut_body.get("data") or {}).get("userSuspend") or {}).get("success")
    if success:
        return finding(
            app="linear",
            status="reclaimed",
            seat_type=SEAT_TYPE,
            action_hint=ACTION_HINT,
            http_status=mut.status_code,
        )
    err = mut_errors[0] if mut_errors else "Linear userSuspend did not succeed"
    return finding(
        app="linear",
        status="error",
        seat_type=SEAT_TYPE,
        action_hint=ACTION_HINT,
        error_class="misconfig",
        http_status=mut.status_code,
        retryable=False,
        error=truncate_error(str(err)),
    )
