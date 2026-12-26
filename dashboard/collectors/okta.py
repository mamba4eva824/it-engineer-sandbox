"""Okta license usage and JML pipeline collectors."""

from __future__ import annotations

from collections.abc import Callable
import os

from dashboard.collectors._utils import (
    LICENSE_STATUSES,
    OFFBOARDING_STATUSES,
    ONBOARDING_STATUSES,
    CollectorError,
    build_license_card,
    days_until,
    normalize_okta_user,
    today_pt,
)
from scripts.okta import _client as _okta


def _okta_session():
    if not os.getenv("OKTA_ORG_URL"):
        raise CollectorError("OKTA_ORG_URL missing from .env")
    try:
        session, _ = _okta.get_session()
        return session
    except (_okta.OktaAuthError, SystemExit) as exc:
        raise CollectorError(str(exc) or "Okta credentials incomplete in .env") from exc


def _search_users(session, search: str) -> list[dict]:
    return list(
        _okta.paginate(
            session,
            _okta.api_url("/api/v1/users"),
            params={"search": search, "limit": 200},
        )
    )


def _status_search(statuses: tuple[str, ...]) -> str:
    parts = [f'status eq "{s}"' for s in statuses]
    return " or ".join(parts)


def collect_okta_license(purchased: int, label: str = "Okta") -> dict:
    try:
        with _okta_session() as session:
            users = _search_users(session, _status_search(LICENSE_STATUSES))
        return build_license_card("okta", label, len(users), purchased)
    except CollectorError as exc:
        return build_license_card("okta", label, None, purchased, error=str(exc))
    except Exception as exc:
        return build_license_card("okta", label, None, purchased, error=f"Okta API error: {exc}")


def _collect_pipeline(
    statuses: tuple[str, ...],
    date_field: str,
    days_key: str,
    badge_fn: Callable[[dict, int], str | None],
) -> dict:
    ref = today_pt()
    try:
        with _okta_session() as session:
            raw = _search_users(session, _status_search(statuses))
        users = []
        for user in raw:
            normalized = normalize_okta_user(user)
            if normalized["status"] not in statuses:
                continue
            raw_date = normalized.get(date_field)
            if not raw_date:
                continue
            try:
                days = days_until(raw_date, ref)
            except ValueError:
                continue
            users.append({**normalized, days_key: days, "badge": badge_fn(normalized, days)})
        users.sort(key=lambda u: u[date_field])
        return {"users": users, "count": len(users)}
    except CollectorError as exc:
        return {"users": [], "count": 0, "error": str(exc)}
    except Exception as exc:
        return {"users": [], "count": 0, "error": f"Okta API error: {exc}"}


def collect_onboarding_pipeline() -> dict:
    return _collect_pipeline(
        ONBOARDING_STATUSES,
        "startDate",
        "daysUntilStart",
        lambda u, days: "missed_activation" if u["status"] == "STAGED" and days < 0 else None,
    )


def collect_offboarding_pipeline() -> dict:
    return _collect_pipeline(
        OFFBOARDING_STATUSES,
        "endDate",
        "daysUntilEnd",
        lambda _u, days: "due_today_or_overdue" if days <= 0 else None,
    )


def okta_health() -> str:
    try:
        with _okta_session():
            return "ok"
    except Exception:
        return "error"
