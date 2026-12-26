"""Orchestrate license collectors across Okta, GWS, and Slack."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from dashboard.collectors import gws, okta, slack
from dashboard.collectors._utils import CollectorError, build_license_card
from dashboard.config import load_license_limits


def _collect_gws_products(limits: dict) -> tuple[dict, dict]:
    ws_cfg = limits["gws_workspace"]
    ci_cfg = limits["gws_cloud_identity"]
    try:
        service = gws._gws_service()
    except CollectorError as exc:
        err = str(exc)
        return (
            build_license_card("gws_workspace", ws_cfg["label"], None, ws_cfg["purchased"], error=err),
            build_license_card("gws_cloud_identity", ci_cfg["label"], None, ci_cfg["purchased"], error=err),
        )
    except Exception as exc:
        err = f"GWS API error: {exc}"
        return (
            build_license_card("gws_workspace", ws_cfg["label"], None, ws_cfg["purchased"], error=err),
            build_license_card("gws_cloud_identity", ci_cfg["label"], None, ci_cfg["purchased"], error=err),
        )

    ws_card = gws.collect_gws_product(
        "gws_workspace", ws_cfg["label"], ws_cfg["productId"], ws_cfg["purchased"], service=service
    )
    ci_card = gws.collect_gws_product(
        "gws_cloud_identity", ci_cfg["label"], ci_cfg["productId"], ci_cfg["purchased"], service=service
    )
    return ws_card, ci_card


def collect_all_licenses() -> dict:
    limits = load_license_limits()
    with ThreadPoolExecutor(max_workers=3) as executor:
        okta_future = executor.submit(
            okta.collect_okta_license,
            limits["okta"]["purchased"],
            limits["okta"]["label"],
        )
        gws_future = executor.submit(_collect_gws_products, limits)
        slack_future = executor.submit(
            slack.collect_slack_license,
            limits["slack"]["purchased"],
            limits["slack"]["label"],
        )
        okta_card = okta_future.result()
        ws_card, ci_card = gws_future.result()
        slack_card = slack_future.result()

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "services": [okta_card, ws_card, ci_card, slack_card],
    }


def collect_health() -> dict:
    services = {
        "okta": okta.okta_health(),
        "gws": gws.gws_health(),
        "slack": slack.slack_health(),
    }
    return {"ok": all(v == "ok" for v in services.values()), "services": services}
