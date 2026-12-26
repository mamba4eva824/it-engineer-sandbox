"""Shared Okta Management API client used by scripts/okta/ and dashboard/collectors/."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import jwt
import requests
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(REPO_ROOT / ".env")


class OktaAuthError(RuntimeError):
    """Raised when Okta credentials are missing or token exchange fails."""


_token_cache: dict[str, object] = {"token": None, "scope": "", "expires_at": 0, "org": ""}


def _cfg(name: str) -> str:
    return os.getenv(name, "").strip().strip('"')


def _require(name: str, value: str) -> str:
    if not value:
        raise OktaAuthError(f"{name} missing from .env")
    return value


def _private_key_pem(raw_key: str) -> bytes:
    pem = raw_key.strip().strip('"')
    if "\\n" in pem:
        pem = pem.replace("\\n", "\n")
    return pem.encode()


def get_org_url() -> str:
    return _cfg("OKTA_ORG_URL").rstrip("/")


def clear_token_cache() -> None:
    _token_cache.update({"token": None, "scope": "", "expires_at": 0, "org": ""})


def get_access_token() -> tuple[str, str]:
    """Exchange a Private Key JWT assertion for an Okta API access token (cached until exp - 60s)."""
    org_url = _require("OKTA_ORG_URL", get_org_url())
    client_id = _require("OKTA_CLIENT_ID", _cfg("OKTA_CLIENT_ID"))
    private_key = _require("OKTA_PRIVATE_KEY", _cfg("OKTA_PRIVATE_KEY"))
    key_id = _require("OKTA_KEY_ID", _cfg("OKTA_KEY_ID"))
    scopes = _require("OKTA_SCOPES", _cfg("OKTA_SCOPES"))

    now = int(time.time())
    if (
        _token_cache["token"]
        and _token_cache["org"] == org_url
        and int(_token_cache["expires_at"]) - 60 > now
    ):
        return str(_token_cache["token"]), str(_token_cache["scope"])

    token_url = f"{org_url}/oauth2/v1/token"
    assertion = jwt.encode(
        payload={
            "iss": client_id,
            "sub": client_id,
            "aud": token_url,
            "iat": now,
            "exp": now + 300,
            "jti": uuid.uuid4().hex,
        },
        key=_private_key_pem(private_key),
        algorithm="RS256",
        headers={"alg": "RS256", "kid": key_id},
    )
    resp = requests.post(
        token_url,
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "client_credentials",
            "scope": scopes,
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        raise OktaAuthError(f"Okta token exchange failed: HTTP {resp.status_code} — {resp.text[:300]}")
    body = resp.json()
    token = body["access_token"]
    scope = body.get("scope", "")
    _token_cache.update({
        "token": token,
        "scope": scope,
        "expires_at": now + int(body.get("expires_in", 3600)),
        "org": org_url,
    })
    return token, scope


def get_session() -> tuple[requests.Session, str]:
    """Build an authenticated requests.Session. Returns (session, granted_scopes)."""
    token, granted = get_access_token()
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    return session, granted


def api_url(path: str) -> str:
    return f"{get_org_url()}{path}"


def paginate(session: requests.Session, url: str, params: dict | None = None):
    """Yield items from a paginated Okta list endpoint following Link: rel=next headers."""
    next_url = url
    next_params = params
    while next_url:
        resp = session.get(next_url, params=next_params, timeout=30)
        resp.raise_for_status()
        yield from resp.json()
        next_params = None
        next_url = None
        for link in resp.headers.get("Link", "").split(","):
            link = link.strip()
            if link.endswith('rel="next"') and link.startswith("<"):
                next_url = link[1:link.index(">")]
                break
