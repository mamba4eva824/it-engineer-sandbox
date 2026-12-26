"""Unit tests for SaaS License Dashboard collectors."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.collectors import gws, okta, slack
from dashboard.collectors._utils import (
    build_license_card,
    days_until,
    normalize_okta_user,
)
from dashboard.collectors.okta import collect_offboarding_pipeline, collect_onboarding_pipeline
from scripts.okta._client import OktaAuthError
from scripts.slack._client import SlackAPIError


class TestBuildLicenseCard:
    def test_available_and_utilization(self):
        card = build_license_card("okta", "Okta", 7, 10)
        assert card["available"] == 3
        assert card["utilizationPct"] == 70.0
        assert card["status"] == "ok"

    def test_critical_at_cap(self):
        card = build_license_card("slack", "Slack", 8, 8)
        assert card["available"] == 0
        assert card["status"] == "critical"

    def test_warning_at_ninety_percent(self):
        card = build_license_card("okta", "Okta", 9, 10)
        assert card["status"] == "warning"

    def test_null_purchased_shows_used_only(self):
        card = build_license_card("gws_workspace", "Google Workspace", 1, None)
        assert card["available"] is None
        assert card["utilizationPct"] is None
        assert card["status"] == "ok"

    def test_zero_purchased_and_zero_used_is_ok(self):
        card = build_license_card("gws_cloud_identity", "Cloud Identity", 0, 0)
        assert card["available"] == 0
        assert card["utilizationPct"] is None
        assert card["status"] == "ok"

    def test_error_card(self):
        card = build_license_card("slack", "Slack", None, 8, error="token missing")
        assert card["status"] == "error"
        assert card["detail"] == "token missing"


class TestDaysUntil:
    def test_future_date(self):
        assert days_until("2099-01-01", date(2098, 12, 31)) == 1

    def test_past_date(self):
        assert days_until("2020-01-01", date(2020, 1, 10)) == -9


class TestNormalizeOktaUser:
    def test_maps_profile_fields(self):
        user = {
            "id": "u1",
            "status": "STAGED",
            "profile": {
                "firstName": "Priya",
                "lastName": "Patel",
                "email": "priya@ohmgym.com",
                "department": "Data",
                "role_title": "Data Engineer",
                "startDate": "2026-06-15",
            },
        }
        normalized = normalize_okta_user(user)
        assert normalized["name"] == "Priya Patel"
        assert normalized["roleTitle"] == "Data Engineer"
        assert normalized["startDate"] == "2026-06-15"

    def test_handles_null_names(self):
        user = {
            "id": "u2",
            "status": "ACTIVE",
            "profile": {"firstName": None, "lastName": None, "login": "nullname@ohmgym.com"},
        }
        normalized = normalize_okta_user(user)
        assert normalized["name"] == ""
        assert normalized["email"] == "nullname@ohmgym.com"


def _okta_user(status: str, start_date: str | None = None, end_date: str | None = None) -> dict:
    profile = {
        "firstName": "Test",
        "lastName": "User",
        "email": "test@ohmgym.com",
        "department": "Engineering",
        "role_title": "Engineer",
    }
    if start_date:
        profile["startDate"] = start_date
    if end_date:
        profile["endDate"] = end_date
    return {"id": "u-test", "status": status, "profile": profile}


class TestOnboardingPipeline:
    @patch("dashboard.collectors.okta._search_users")
    @patch("dashboard.collectors.okta._okta_session")
    @patch("dashboard.collectors.okta.today_pt", return_value=date(2026, 6, 12))
    def test_filters_and_sorts_by_start_date(self, _today, _session, search):
        search.return_value = [
            _okta_user("STAGED", start_date="2026-06-20"),
            _okta_user("PROVISIONED", start_date="2026-06-15"),
            _okta_user("STAGED"),  # no startDate — excluded
            _okta_user("ACTIVE", start_date="2026-06-10"),  # wrong status — excluded by collector status filter
        ]
        result = collect_onboarding_pipeline()
        assert result["count"] == 2
        assert result["users"][0]["startDate"] == "2026-06-15"
        assert result["users"][1]["startDate"] == "2026-06-20"

    @patch("dashboard.collectors.okta._search_users")
    @patch("dashboard.collectors.okta._okta_session")
    @patch("dashboard.collectors.okta.today_pt", return_value=date(2026, 6, 12))
    def test_missed_activation_badge(self, _today, _session, search):
        search.return_value = [_okta_user("STAGED", start_date="2026-06-01")]
        result = collect_onboarding_pipeline()
        assert result["users"][0]["badge"] == "missed_activation"
        assert result["users"][0]["daysUntilStart"] < 0

    @patch("dashboard.collectors.okta._search_users")
    @patch("dashboard.collectors.okta._okta_session")
    @patch("dashboard.collectors.okta.today_pt", return_value=date(2026, 6, 12))
    def test_skips_malformed_start_date_without_failing_valid_users(self, _today, _session, search):
        search.return_value = [
            _okta_user("STAGED", start_date="not-a-date"),
            _okta_user("PROVISIONED", start_date="2026-06-18"),
        ]
        result = collect_onboarding_pipeline()
        assert "error" not in result
        assert result["count"] == 1
        assert result["users"][0]["startDate"] == "2026-06-18"

    def test_okta_auth_error_surfaces_message(self, monkeypatch):
        monkeypatch.setenv("OKTA_ORG_URL", "https://example.okta.com")
        with patch.object(okta._okta, "get_session", side_effect=OktaAuthError("bad key id")):
            result = collect_onboarding_pipeline()
        assert result["count"] == 0
        assert result["error"] == "bad key id"


class TestOffboardingPipeline:
    @patch("dashboard.collectors.okta._search_users")
    @patch("dashboard.collectors.okta._okta_session")
    @patch("dashboard.collectors.okta.today_pt", return_value=date(2026, 6, 12))
    def test_filters_and_sorts_by_end_date(self, _today, _session, search):
        search.return_value = [
            _okta_user("ACTIVE", end_date="2026-06-30"),
            _okta_user("PROVISIONED", end_date="2026-06-15"),
            _okta_user("ACTIVE"),  # no endDate — excluded
        ]
        result = collect_offboarding_pipeline()
        assert result["count"] == 2
        assert result["users"][0]["endDate"] == "2026-06-15"

    @patch("dashboard.collectors.okta._search_users")
    @patch("dashboard.collectors.okta._okta_session")
    @patch("dashboard.collectors.okta.today_pt", return_value=date(2026, 6, 12))
    def test_due_today_badge(self, _today, _session, search):
        search.return_value = [_okta_user("ACTIVE", end_date="2026-06-12")]
        result = collect_offboarding_pipeline()
        assert result["users"][0]["badge"] == "due_today_or_overdue"


class TestSlackCollector:
    def test_excludes_slackbot_bots_deleted_and_single_channel_guests(self, monkeypatch):
        monkeypatch.setenv("SLACK_TEAM_ID", "T123")
        monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp-test")
        members = [
            {"id": "U1", "is_bot": False, "deleted": False},
            {"id": "USLACKBOT", "is_bot": False, "deleted": False},
            {"id": "U2", "is_bot": True, "deleted": False},
            {"id": "U3", "is_bot": False, "deleted": True},
            {"id": "U4", "is_bot": False, "deleted": False, "is_ultra_restricted": True},
            {"id": "U5", "is_bot": False, "deleted": False},
        ]
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        with (
            patch.object(slack._slack, "get_session", return_value=mock_session),
            patch.object(slack._slack, "paginate", return_value=iter(members)),
        ):
            card = slack.collect_slack_license(8, "Slack Team")
        assert card["label"] == "Slack Team"
        assert card["used"] == 2
        assert card["status"] == "ok"

    def test_scope_hint_only_on_scope_errors(self, monkeypatch):
        monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp-test")
        with patch.object(
            slack,
            "_count_active_members",
            side_effect=SlackAPIError("admin.users.list", "missing_scope", {}),
        ):
            card_scope = slack.collect_slack_license(8)
        assert "admin.users:read" in card_scope["detail"]

        with patch.object(
            slack,
            "_count_active_members",
            side_effect=SlackAPIError("admin.users.list", "internal_error", {}),
        ):
            card_other = slack.collect_slack_license(8)
        assert "admin.users:read" not in card_other["detail"]

    def test_slack_health_requires_token_and_team_id(self, monkeypatch):
        monkeypatch.delenv("SLACK_USER_TOKEN", raising=False)
        monkeypatch.setenv("SLACK_TEAM_ID", "T123")
        assert slack.slack_health() == "error"

        monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp-test")
        monkeypatch.delenv("SLACK_TEAM_ID", raising=False)
        assert slack.slack_health() == "error"

        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        monkeypatch.setenv("SLACK_TEAM_ID", "T123")
        with patch.object(slack._slack, "get_session", return_value=mock_session):
            assert slack.slack_health() == "ok"


class TestGwsCollector:
    def test_uses_get_domain_and_reuses_passed_service(self):
        sentinel_service = object()
        assignments = [
            {"userId": "a@example.com", "skuName": "Business Starter"},
            {"userId": "b@example.com", "skuName": "Business Starter"},
        ]
        with (
            patch.object(gws, "_gws_service") as get_svc,
            patch.object(gws._gws, "get_domain", return_value="example.com"),
            patch.object(gws._gws, "list_all_assignments", return_value=assignments) as list_fn,
        ):
            card = gws.collect_gws_product(
                "gws_workspace", "Google Workspace", "Google-Apps", 10, service=sentinel_service
            )
        get_svc.assert_not_called()
        list_fn.assert_called_once_with(sentinel_service, "Google-Apps", "example.com")
        assert card["used"] == 2
        assert card["detail"] == "Business Starter: 2"

    def test_gws_health_missing_admin_email(self, monkeypatch):
        monkeypatch.delenv("GWS_ADMIN_EMAIL", raising=False)
        assert gws.gws_health() == "error"


class TestGwsSkuBreakdown:
    def test_sku_breakdown_counts(self):
        from scripts.gws._licensing import count_unique_users, sku_breakdown

        assignments = [
            {"userId": "a@x.com", "skuName": "Business Starter"},
            {"userId": "b@x.com", "skuName": "Business Starter"},
            {"userId": "a@x.com", "skuName": "Business Starter"},
        ]
        assert count_unique_users(assignments) == 2
        assert sku_breakdown(assignments) == {"Business Starter": 3}


class TestDashboardApp:
    def test_index_and_architecture_routes(self):
        client = TestClient(app)
        idx = client.get("/")
        assert idx.status_code == 200
        assert "/architecture" in idx.text

        arch = client.get("/architecture")
        assert arch.status_code == 200
        assert "text/html" in arch.headers["content-type"]

    def test_api_routes_and_no_store_header(self):
        client = TestClient(app)
        sample_licenses = {"generatedAt": "2026-12-25T00:00:00+00:00", "services": []}
        sample_pipe = {"users": [], "count": 0}
        with (
            patch("dashboard.app.licenses.collect_all_licenses", return_value=sample_licenses),
            patch("dashboard.app.okta.collect_onboarding_pipeline", return_value=sample_pipe),
            patch("dashboard.app.okta.collect_offboarding_pipeline", return_value=sample_pipe),
            patch(
                "dashboard.app.licenses.collect_health",
                return_value={"ok": True, "services": {"okta": "ok", "gws": "ok", "slack": "ok"}},
            ),
        ):
            r_lic = client.get("/api/licenses")
            r_on = client.get("/api/pipeline/onboarding")
            r_off = client.get("/api/pipeline/offboarding")
            r_ok = client.get("/api/health")

        for resp in (r_lic, r_on, r_off, r_ok):
            assert resp.status_code == 200
            assert resp.headers["Cache-Control"] == "no-store"

        with patch(
            "dashboard.app.licenses.collect_health",
            return_value={"ok": False, "services": {"okta": "error", "gws": "ok", "slack": "ok"}},
        ):
            r_bad = client.get("/api/health")
        assert r_bad.status_code == 503
        assert r_bad.headers["Cache-Control"] == "no-store"
