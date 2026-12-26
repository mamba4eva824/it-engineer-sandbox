"""Shared Okta Private Key JWT auth & pagination helpers for AWS Lambda handlers.

Vendored into Okta Lambda deployment zips at build time (no Lambda Layers).
"""
from __future__ import annotations

import re
import time
import uuid
from typing import Any

import jwt
import requests

_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class OktaTokenCache:
    """In-memory bearer token cache keyed per warm Lambda execution context."""

    def __init__(self) -> None:
        self.token: str | None = None
        self.expires_at: int = 0

    def clear(self) -> None:
        self.token = None
        self.expires_at = 0


def get_okta_access_token(
    *,
    org_url: str,
    client_id: str,
    key_id: str,
    private_key: str,
    scopes: str,
    cache: OktaTokenCache,
    timeout: int = 10,
) -> str:
    """Return a valid Okta OAuth2 access token, exchanging an RS256 client assertion if needed."""
    now = int(time.time())
    if cache.token and cache.expires_at - 60 > now:
        return cache.token

    token_url = f"{org_url.rstrip('/')}/oauth2/v1/token"
    pem = private_key.strip().strip('"')
    if "\\n" in pem:
        pem = pem.replace("\\n", "\n")

    assertion = jwt.encode(
        payload={
            "iss": client_id,
            "sub": client_id,
            "aud": token_url,
            "iat": now,
            "exp": now + 300,
            "jti": uuid.uuid4().hex,
        },
        key=pem.encode(),
        algorithm="RS256",
        headers={"alg": "RS256", "kid": key_id},
    )
    resp = requests.post(
        token_url,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data={
            "grant_type": "client_credentials",
            "scope": scopes,
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    body = resp.json()
    cache.token = body["access_token"]
    cache.expires_at = now + int(body.get("expires_in", 3600))
    return cache.token


def search_okta_users(
    *,
    org_url: str,
    token: str,
    search: str,
    limit: int = 200,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Query /api/v1/users following RFC 5988 Link rel=\"next\" pagination."""
    url: str | None = f"{org_url.rstrip('/')}/api/v1/users"
    params: dict[str, Any] | None = {"search": search, "limit": limit}
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    users: list[dict[str, Any]] = []
    while url:
        resp = requests.get(url, headers=headers, params=params, timeout=timeout)
        resp.raise_for_status()
        batch = resp.json() or []
        users.extend(batch)
        params = None
        link_header = resp.headers.get("Link", "")
        match = _LINK_NEXT_RE.search(link_header)
        url = match.group(1) if match else None
    return users
