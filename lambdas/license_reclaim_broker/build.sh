#!/usr/bin/env bash
# Build the deterministic deployment zip for ohmgym-license-reclaim-broker.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
source "$REPO/lambdas/_build_common.sh"

build_lambda_zip "$HERE" \
    "$REPO/scripts/licenses/http_util.py:http_util.py" \
    "$REPO/scripts/licenses/github_client.py:github_client.py" \
    "$REPO/scripts/licenses/linear_client.py:linear_client.py" \
    "$REPO/scripts/licenses/jira_client.py:jira_client.py" \
    "$REPO/config/licenses/apps.json:config/licenses/apps.json"
