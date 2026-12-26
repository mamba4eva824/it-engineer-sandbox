#!/usr/bin/env python3
"""
Provision NovaTech users into Google Cloud Identity via the Directory API.

Create users in the correct department OUs with @your-domain.com emails,
using the config/okta/okta_seed_users.json dataset (or --in path) as the source of truth.

Prerequisites:
  1. pip install google-auth google-api-python-client
  2. Service account with domain-wide delegation configured
  3. OAuth scopes granted: admin.directory.user
  4. OUs must exist (run create_ous.py first)

Usage:
  python provision_users.py --admin-email chris@your-domain.com               # Create all users
  python provision_users.py --admin-email chris@your-domain.com --dry-run     # Preview
  python provision_users.py --admin-email chris@your-domain.com --department Engineering
  python provision_users.py --admin-email chris@your-domain.com --count 10
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

load_dotenv()

# --- Configuration ---

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SERVICE_ACCOUNT_KEY = REPO_ROOT / os.getenv("GWS_SERVICE_ACCOUNT_KEY", "credentials/service-account-key.json")
SCOPES = ["https://www.googleapis.com/auth/admin.directory.user"]
CUSTOMER_ID = "my_customer"
DEFAULT_USERS_JSON = REPO_ROOT / "config" / "okta" / "okta_seed_users.json"


def _normalize_user(user_data: dict) -> dict:
    """Accept either okta_seed_users.json shape or flat profile dicts."""
    meta = user_data.get("user_metadata") or user_data.get("profile") or {}
    return {
        "email": user_data.get("email") or meta.get("email", ""),
        "given_name": user_data.get("given_name") or meta.get("firstName", ""),
        "family_name": user_data.get("family_name") or meta.get("lastName", ""),
        "department": meta.get("department", ""),
        "role_title": meta.get("role_title", ""),
        "manager_email": meta.get("manager_email") or meta.get("managerEmail", ""),
        "cost_center": meta.get("cost_center") or meta.get("costCenter", ""),
    }


def get_directory_service(admin_email: str):
    """Authenticate via service account with domain-wide delegation."""
    credentials = service_account.Credentials.from_service_account_file(
        str(SERVICE_ACCOUNT_KEY),
        scopes=SCOPES,
        subject=admin_email,
    )
    return build("admin", "directory_v1", credentials=credentials)


def get_existing_emails(service):
    """Fetch all existing user emails to avoid duplicates."""
    existing = set()
    page_token = None
    while True:
        result = service.users().list(
            customer=CUSTOMER_ID,
            maxResults=500,
            pageToken=page_token,
            fields="users(primaryEmail),nextPageToken",
        ).execute()
        for u in result.get("users", []):
            existing.add(u["primaryEmail"].lower())
        page_token = result.get("nextPageToken")
        if not page_token:
            break
    return existing


def provision_user(service, user_data, default_password: str | None = None, dry_run=False):
    """Create a single user in Google Cloud Identity."""
    norm = _normalize_user(user_data)
    email = norm["email"]
    department = norm["department"]
    role_title = norm["role_title"]
    manager_email = norm["manager_email"]
    cost_center = norm["cost_center"]

    if dry_run:
        print(f"  [DRY RUN] Would create: {email} in /{department}")
        return True

    try:
        user_body = {
            "primaryEmail": email,
            "name": {
                "givenName": norm["given_name"],
                "familyName": norm["family_name"],
            },
            "password": default_password,
            "orgUnitPath": f"/{department}",
            "changePasswordAtNextLogin": False,
            "organizations": [
                {
                    "department": department,
                    "title": role_title,
                    "costCenter": cost_center,
                    "primary": True,
                }
            ],
            "relations": (
                [{"value": manager_email, "type": "manager"}]
                if manager_email
                else []
            ),
        }
        service.users().insert(body=user_body).execute()
        print(f"  Created: {email} in /{department}")
        return True
    except HttpError as e:
        if e.resp.status == 409:
            print(f"  Already exists: {email}")
            return True
        print(f"  FAILED: {email} — {e}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Provision NovaTech users into Google Cloud Identity"
    )
    parser.add_argument("--admin-email", required=True, help="Admin email to impersonate")
    parser.add_argument(
        "--in",
        dest="users_file",
        default=str(DEFAULT_USERS_JSON),
        help="Path to seed users JSON (default: config/okta/okta_seed_users.json)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview without creating")
    parser.add_argument("--department", help="Only provision users in this department")
    parser.add_argument("--count", type=int, help="Number of users to provision")
    args = parser.parse_args()

    users_path = Path(args.users_file)
    if not users_path.exists():
        print(f"ERROR: {users_path} not found.")
        sys.exit(1)

    with open(users_path) as f:
        all_users = json.load(f)

    # Filter by department
    if args.department:
        all_users = [
            u for u in all_users
            if _normalize_user(u)["department"].lower() == args.department.lower()
        ]
        print(f"Filtered to {len(all_users)} users in {args.department}")

    # Limit count
    if args.count:
        all_users = all_users[: args.count]

    print(f"\nProvisioning {len(all_users)} users into Google Cloud Identity")
    if args.dry_run:
        print("*** DRY RUN MODE — no changes will be made ***\n")

    default_password = None
    if not args.dry_run:
        default_password = os.environ.get("GWS_DEFAULT_PASSWORD")
        if not default_password:
            print("ERROR: GWS_DEFAULT_PASSWORD must be set in .env for live provisioning.")
            sys.exit(1)
        service = get_directory_service(args.admin_email)
        print("Connected to Google Directory API")

        # Check existing users
        print("Checking for existing users...")
        existing_emails = get_existing_emails(service)
        new_users = [u for u in all_users if _normalize_user(u)["email"].lower() not in existing_emails]
        skipped = len(all_users) - len(new_users)
        if skipped > 0:
            print(f"Skipping {skipped} users that already exist")
        all_users = new_users
    else:
        service = None

    # Provision in batches
    batch_size = 10
    success = 0
    failed = 0

    for i in range(0, len(all_users), batch_size):
        batch = all_users[i : i + batch_size]
        batch_num = (i // batch_size) + 1
        total_batches = (len(all_users) + batch_size - 1) // batch_size
        print(f"\nBatch {batch_num}/{total_batches}:")

        for user in batch:
            if provision_user(service, user, default_password=default_password, dry_run=args.dry_run):
                success += 1
            else:
                failed += 1

        # Rate limit: Directory API allows ~1500 req/100s
        if not args.dry_run and i + batch_size < len(all_users):
            print("  (pausing 1s for rate limits...)")
            time.sleep(1)

    # Summary
    print(f"\n{'=' * 50}")
    print("GWS PROVISIONING COMPLETE")
    print(f"  Created:  {success}")
    print(f"  Failed:   {failed}")
    print(f"  Total:    {success + failed}")
    print(f"{'=' * 50}")


if __name__ == "__main__":
    main()
