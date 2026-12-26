#!/usr/bin/env bash
# Build the deterministic deployment zip for ohmgym-license-scanner.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
source "$REPO/lambdas/_build_common.sh"

build_lambda_zip "$HERE" \
    "$REPO/lambdas/_shared/slack_util.py:slack_util.py" \
    "$REPO/scripts/licenses/http_util.py:http_util.py" \
    "$REPO/scripts/licenses/github_client.py:github_client.py" \
    "$REPO/scripts/licenses/linear_client.py:linear_client.py" \
    "$REPO/scripts/licenses/jira_client.py:jira_client.py" \
    "$REPO/config/licenses/apps.json:config/licenses/apps.json" \
    "$REPO/config/jira/field-mapping.json:config/jira/field-mapping.json"
