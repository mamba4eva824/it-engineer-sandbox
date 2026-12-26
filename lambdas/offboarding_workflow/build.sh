#!/usr/bin/env bash
# Build the deterministic deployment zip for ohmgym-offboarding-workflow.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
source "$REPO/lambdas/_build_common.sh"

build_lambda_zip "$HERE" \
    "$REPO/lambdas/_shared/okta_auth.py:okta_auth.py" \
    "$REPO/lambdas/_shared/slack_util.py:slack_util.py"
