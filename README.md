# IT Operations Sandbox

An enterprise SaaS platform engineering lab built around a mock 100-person company ("NovaTech Solutions"). Demonstrates identity federation, cross-platform provisioning, RBAC, security policy automation, drift detection, and human-in-the-loop license reclamation across **Okta, Google Workspace, Slack, GitHub, Linear, Jira Service Management, and AWS** — all driven by Python against SaaS APIs, Terraform IaC, and MCP-integrated AI operations.

> **[Open the Interactive 3D Architecture Flowcharts](public-docs/visualizations/grc-jml-audit-architecture.html)** (or run the [SaaS License Dashboard](scripts/dashboard/README.md) and visit `/architecture`) to step through end-to-end JML Audit Access and Human-in-the-Loop License Reclamation workflows with Play, Pause, Prev, Next, camera presets, and drag-to-orbit 3D depth.

## Why This Project Exists

Modern IT engineering means going beyond admin consoles. This project replicates the systems and workflows of an Enterprise SaaS Platform Engineer: tenant-wide architecture for collaboration platforms, SSO/SCIM from the application side, per-OU security policies, least-privilege cloud automation, and platform configuration as code.

## Identity Platform: Okta (Auth0 Snapshot Preserved)

The project originally ran on Auth0 as the IdP; the Auth0 implementation (100 users, 10 roles, Resource Server with 30 permissions, SAML federation to AWS + GWS, post-login Actions) is preserved in git history on the local `auth0_sandbox` branch and documented in [01-auth0-identity-platform.md](public-docs/01-auth0-identity-platform.md) and [02-aws-saml-federation.md](public-docs/02-aws-saml-federation.md).

**Okta is the active IdP on `main`**, with a config-as-code RBAC foundation:
- Custom profile attributes (`role_title`, `managerEmail`, `startDate`, `endDate`, `githubUsername`) plus base `department` / `costCenter`
- 10 department groups aligned to GWS OUs and SAML attribute values
- 10 active group rules driving automatic department-based membership
- Idempotent Python export/reconcile pipeline (`scripts/okta/`) with `--audit` / `--apply --dry-run` / `--apply` modes
- Okta MCP server configuration for interactive administration (see `.mcp.json` and `.env.example`)

## What's Built

### Interactive 3D Architecture Flowcharts & License Dashboard
- **[`public-docs/visualizations/grc-jml-audit-architecture.html`](public-docs/visualizations/grc-jml-audit-architecture.html)** — Self-contained 3D architectural stage covering three end-to-end flows:
  1. **Audit Access — Full Story**: scheduled JML Lambdas → DynamoDB audit tables → Okta governance → Claude Desktop MCP → STS AssumeRole → read-only IAM policy (with live `AccessDeniedException` guardrail).
  2. **Audit Access — Ideal vs Current**: compares deferred Okta SAML federation (Path A), IAM Identity Center SSO (`terraform/aws-identity-center/`, Path B), and live Claude Desktop assume-role access (Path C-hybrid).
  3. **License Reclamation — Human-in-the-Loop**: `leaver.completed` → read-only scanner → JSM ticket → AI copilot dry-run → human approval → reclaim broker (with impossible-by-construction and allowlist-rejection guardrails).
- **[`dashboard/`](dashboard/)** — FastAPI dashboard showing real-time Okta/GWS/Slack seat utilization plus sortable onboarding and offboarding pipelines, with a direct link to `/architecture`.

### Okta RBAC Foundation (Config-as-Code)
Department-based RBAC skeleton driving downstream JML targets. Source of truth is `config/okta/desired-state.json`:

```bash
python scripts/okta/export_config.py                       # live tenant → desired-state.json
python scripts/okta/reconcile_config.py --audit            # audit drift (default mode)
python scripts/okta/reconcile_config.py --apply --dry-run  # preview writes
python scripts/okta/reconcile_config.py --apply            # converge + emit markdown report
```

Brownfield-safe and additive-only (no deletes), including `appAssignments` round-tripping for OIN app→group assignments.

### Okta User Provisioning + Federation
8 NovaTech seed users provisioned across Engineering/Product/IT-Ops/Data via `scripts/okta/provision_users.py` (idempotent skip-if-exists, `0o600` credentials output). Okta → GWS SAML federation runs via the OIN `*Override` API pattern ([changelog](public-docs/04-okta-migration.md)). `scripts/okta/apply_slack_saml_overrides.py` applies the same `*Override` pattern for Slack.

### Slack SCIM Lifecycle
Okta-managed SCIM proven both directions to Slack Enterprise Grid sandbox: provisioning on group assign, deactivation on group unassign, and reactivation preserving history ([changelog](public-docs/05-slack-scim-lifecycle.md)).

```bash
python scripts/slack/audit_log_query.py --action user_created --since 5m
python scripts/slack/audit_log_query.py --action user_deactivated --since 5m
```

- **Slack Audit Logs API client** — `scripts/slack/_client.py` handles `xoxp-` token auth, `{ok:false}` envelopes, capped 429 retry, and cursor pagination.
- **Seat-cap diagnosis** — Developer Sandbox 8-active-user cap surfaces as HTTP 500 `user_creation_failed`; diagnosed from audit logs rather than the lagging admin UI.
- **Slack SAML** — parked (`sso_failed=1`); SCIM lifecycle runs independently.

### Google Workspace Tenant Architecture
Full OU structure mirroring NovaTech's 10 departments in Google Cloud Identity Free, per-OU security policies, Python Admin SDK automation, and config-as-code pipeline (`scripts/gws/export_config.py`, `scripts/gws/reconcile_config.py`) matching the Okta CLI contract ([full details](public-docs/03-gws-federation-and-administration.md)).

### User Lifecycle Automation — Full JML Triplet + Scheduled AWS Stacks
- **`scripts/lifecycle/joiner_workflow.py`** — Okta user creation (pre-set password or `--use-activation-email` STAGED flow) → group rules fire → SCIM push to Slack/GWS → `#joiner-it-ops` audit post ([demo](public-docs/06-end-to-end-joiner-demo.md)).
- **`scripts/lifecycle/mover_workflow.py`** — Department transfer (with optional `--new-manager`) → Okta attribute update → group rules re-fire → GWS OU move + Slack DM + audit post.
- **`scripts/lifecycle/leaver_workflow.py`** — Revokes Okta sessions **before** deactivating → SCIM DELETE cascade to Slack → GWS suspend (graceful `+alias` handling). Idempotent ([demo](public-docs/07-end-to-end-leaver-demo.md)).
- **Reactive Event Hook** — `lambdas/okta_activation_handler/` + `terraform/aws/` posts to `#joiner-it-ops` on `user.account.update_password` (~1s latency, `hmac.compare_digest` verification, `lastLogin` dedup) ([write-up](public-docs/08-okta-event-hook-lambda.md)).
- **Scheduled Onboarding (9am PT)** — `lambdas/onboarding_workflow/` + `terraform/aws-onboarding/` activates same-day joiners, logs to `ohmgym-onboarding-logs` (90-day TTL), and posts Slack batch summaries ([write-up](public-docs/10-aws-scheduled-onboarding-workflow.md)).
- **Scheduled Offboarding (5pm PT)** — `lambdas/offboarding_workflow/` + `terraform/aws-offboarding/` revokes sessions and deactivates same-day leavers, logs to `ohmgym-offboarding-logs`, posts to `#leaver-it-ops`, and emits `leaver.completed` to EventBridge ([write-up](public-docs/11-aws-scheduled-offboarding-workflow.md)).

### Non-SCIM License Reclamation — Scan, Ticket, Human Confirm, Revoke
Okta deactivation plus SCIM does not remove GitHub org membership, Linear workspace seats, or Jira product access. After offboarding emits `leaver.completed`:

```text
Offboarding Lambda (5pm PT)
  Okta session revoke + deactivate → SCIM (Slack, GWS)
  EventBridge leaver.completed
        │
        ▼
License Scanner  (read-only secrets, sparse GSI audit table, SQS DLQ)
  GitHub org member?  Linear human seat?  Jira product access?
  clean  → DynamoDB + Slack footnote, no ticket
  active or scan error → JSM License Reclamation + #leaver-it-ops
        │
        ▼
IT-Ops prompts Cursor  (.cursor/skills/reclaim-licenses)
  read ticket (Atlassian MCP) → dry-run → human confirm → --invoke --apply
        │
        ▼
Reclaim Broker Lambda  (only SaaS write path)
  allowlist config/licenses/apps.json (auto_reclaim: false)
  GitHub remove member · Linear suspend · Jira remove product access
  comment + Done on ticket · DynamoDB ohmgym-license-reclaim-logs
```

- **Strict privilege isolation** — Separate execution roles in `terraform/aws-license-reclaim/`; the scanner cannot read write secrets, and the AI skill never holds GitHub/Linear/Jira write tokens or DynamoDB write permissions.
- **Deterministic zero-Layer Lambda packaging** — Shared pure-Python helpers (`lambdas/_shared/` and `scripts/licenses/`) are vendored at zip build time via `lambdas/_build_common.sh` with normalized timestamps for reproducible SHA256 hashes.
- **Unknown is not clean** — Auth errors, missing `githubUsername`, and connector failures open a ticket. The broker refuses to revoke findings whose scan status is `error` or `identity_unresolved`.
- **v1 catalog** — GitHub, Linear, and Jira (`figma` parked with `enabled: false`).
- **Live proof** — [SUP-3](https://buffett-dev.atlassian.net/browse/SUP-3) (Erin Patel, GitHub + Jira, 15 Aug 2026). ([roadmap](public-docs/16-license-reclamation-human-in-the-loop-roadmap.md) · [phase 4](public-docs/License%20Reclaimer/phase-4-human-in-the-loop.md))

```bash
python scripts/licenses/reclaim.py --issue SUP-3 --apps github,jira --invoke
# after operator confirms in chat:
python scripts/licenses/reclaim.py --issue SUP-3 --apps github,jira --invoke --apply \
  --requested-by "$JIRA_EMAIL"
```

## Architecture

```text
                    ┌──────────────────────────┐
                    │      Okta Tenant          │  ← primary IdP (main)
                    │  Private Key JWT app      │
                    │  10 dept groups + rules   │
                    └────────────┬──────────────┘
                                 │
               SAML federation + SCIM provisioning
                                 │
         ┌───────────────────────┼───────────────────────┐
         │                       │                       │
    ┌────▼──────┐      ┌────────▼────────┐     ┌────────▼────────┐
    │ AWS Cloud │      │ Google Cloud    │     │ Slack Enterprise│
    │ us-west-1 │      │ Identity Free   │     │ Grid Sandbox    │
    │           │      │                 │     │                 │
    │ Identity  │      │ SAML ✅          │     │ SAML ❌ parked   │
    │ Center ✅  │      │ SCIM ✅          │     │ SCIM ✅ live     │
    │ 5 Lambdas │      │ 10 dept OUs     │     │ Audit Logs API  │
    │ 3 DDB tbls│      │ Per-OU 2SV      │     │ #joiner-it-ops  │
    │ GRC Role  │      │                 │     │ #leaver-it-ops  │
    └───────────┘      └────────┬────────┘     └─────────────────┘
       ▲ Okta event hook → activation Lambda → Slack post
       │ leaver.completed → license scanner → JSM ticket
       │ human confirm → reclaim broker → GitHub / Linear / Jira
                                │
                    ┌───────────▼───────────────────┐
                    │   Python + FastAPI + MCP       │
                    │   scripts/{okta,gws,lifecycle} │
                    │   dashboard/ + /architecture   │
                    └───────────────────────────────┘
```

## Mock Company: NovaTech Solutions

100 employees across 10 departments. Department drives downstream GWS OU placement, AWS Permission Set, and 2SV posture.

| Department | Headcount | Okta Group | AWS Permission Set | GWS 2SV Policy |
|---|---|---|---|---|
| Engineering | 30 | `Engineering` | PowerUser | Allow |
| Sales | 15 | `Sales` | ReadOnly | Allow |
| Data | 10 | `Data` | PowerUser | Allow |
| Marketing | 10 | `Marketing` | ReadOnly | Allow |
| Product | 8 | `Product` | ReadOnly | Allow |
| Executive | 7 | `Executive` | ReadOnly | **Enforce** |
| IT-Ops | 5 | `IT-Ops` | Admin | **Enforce** |
| Finance | 5 | `Finance` | ReadOnly | **Enforce** |
| Design | 5 | `Design` | ReadOnly | Allow |
| HR | 5 | `HR` | ReadOnly | **Enforce** |

User metadata contract: `{ department, role_title, cost_center, manager_email, start_date }`.

## Quick Start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r tests/requirements-dev.txt
cp .env.example .env   # populate credentials for live API calls

# Run offline contract & unit tests
pytest tests/unit -v
for d in okta_activation_handler onboarding_workflow offboarding_workflow license_scanner license_reclaim_broker; do
  pytest "lambdas/$d/tests" -v
done

# Launch the dashboard + 3D workflow diagrams (/architecture)
python scripts/dashboard/run.py
```

## Project Structure

```text
.cursor/skills/reclaim-licenses/   # Human-in-the-loop Cursor skill for JSM tickets
.github/workflows/ci.yml           # Unified CI: lint, unit, 5 Lambda suites/zips, 7 TF stacks
.env.example                       # Template for gitignored .env secrets
config/
  aws/desired-state.json           # Sanitized AWS account / Identity Center reference
  dashboard/license-limits.json    # Seat limits for Okta, GWS, and Slack
  gws/desired-state.json           # GWS source of truth (OUs, users, groups, policies)
  jira/field-mapping.json          # JSM custom field mapping (bundled into scanner zip)
  licenses/apps.json               # Allowlist: GitHub, Linear, Jira enabled; Figma parked
  okta/desired-state.json          # Okta RBAC source of truth (groups, rules, attrs, apps)
  okta/okta_seed_users.json        # 8 NovaTech seed users
  okta/grc_test_users.json         # Sanitized GRC analyst fixture
dashboard/                         # FastAPI SaaS License Dashboard (+ /architecture route)
lambdas/
  _shared/                         # Pure-Python okta_auth.py & slack_util.py (vendored)
  _build_common.sh                 # Deterministic zip packaging helper
  okta_activation_handler/         # Okta event hook receiver → #joiner-it-ops
  onboarding_workflow/             # Daily 9am PT joiner activation Lambda
  offboarding_workflow/            # Daily 5pm PT leaver deactivation + leaver.completed
  license_scanner/                 # Read-only seat inventory + JSM ticket creation
  license_reclaim_broker/          # Allowlisted revoke API; sole holder of write secrets
scripts/
  dashboard/                       # Uvicorn launcher + dashboard README
  grc/                             # GRC user provisioning, group assignment, DynamoDB query
  gws/                             # Admin SDK / Directory / policy audit & reconcile scripts
  licenses/                        # Shared GitHub/Linear/Jira clients + scan/reclaim CLIs
  lifecycle/                       # joiner_workflow.py, mover_workflow.py, leaver_workflow.py
  offboarding/                     # set_end_date, invoke, replay, restage helpers
  okta/                            # _client, test_connection, export/reconcile, provision, SAML
  onboarding/                      # seed_staged_user, invoke, replay helpers
  slack/                           # _client, _post, test_connection, audit_log_query, notify
terraform/
  aws-secrets/                     # Shared ohmgym-jml/* secrets
  aws/                             # Activation-hook Lambda + Function URL
  aws-onboarding/                  # Scheduler + onboarding Lambda + DynamoDB + alarm
  aws-offboarding/                 # Scheduler + offboarding Lambda + DynamoDB + EventBridge
  aws-license-reclaim/             # Scanner + broker Lambdas, DynamoDB GSI, DLQ, SNS alarms
  aws-grc-audit/                   # Read-only IAM assume-role for DynamoDB audit tables
  aws-identity-center/             # IAM Identity Center groups, users, permission sets
tests/
  unit/                            # Terraform/handler contracts + dashboard FastAPI tests
  integration/                     # Opt-in live AWS smoke tests (JML_INTEGRATION=1)
public-docs/                       # Architecture write-ups, reports, Phase 0–4 build logs
  visualizations/                  # 3D architectural stage workflow visualizer
```

## Documentation

| Document | Covers |
|---|---|
| [3D Architecture Flowcharts](public-docs/visualizations/grc-jml-audit-architecture.html) | Interactive 3D walkthroughs of JML Audit Access (full story + ideal vs current) and License Reclamation |
| [Dashboard README](scripts/dashboard/README.md) | Running the FastAPI SaaS License Dashboard locally |
| [Auth0 Identity Platform (historical)](public-docs/01-auth0-identity-platform.md) | Original Auth0 tenant, 100-user provisioning, RBAC, email domain migration, Actions |
| [AWS SAML Federation (historical)](public-docs/02-aws-saml-federation.md) | Auth0 → AWS SAML 2.0 Permission Sets, attribute mapping, troubleshooting |
| [GWS Federation & Administration](public-docs/03-gws-federation-and-administration.md) | Cloud Identity OUs, SAML federation, per-OU 2SV + app governance, drift detection |
| [Okta Migration](public-docs/04-okta-migration.md) | Okta → GWS SAML+SCIM changelog and the OIN `*Override` API pattern |
| [Slack SCIM Lifecycle](public-docs/05-slack-scim-lifecycle.md) | Okta → Slack SCIM provisioning/deprovisioning/reactivation + 8-user seat-cap diagnosis |
| [End-to-End Joiner Demo](public-docs/06-end-to-end-joiner-demo.md) | Live trace of `joiner_workflow.py --use-activation-email` with Okta/Slack audit evidence |
| [End-to-End Leaver Demo](public-docs/07-end-to-end-leaver-demo.md) | Live trace of `leaver_workflow.py` closing the JML triplet |
| [Okta Event Hook → AWS Lambda](public-docs/08-okta-event-hook-lambda.md) | Reactive Lambda Function URL posting activations to `#joiner-it-ops` |
| [Okta Workflows Onboarding (superseded)](public-docs/09-okta-workflows-onboarding.md) | Earlier UI-based onboarding design superseded by scheduled AWS Lambda (doc 10) |
| [AWS Scheduled Onboarding Workflow](public-docs/10-aws-scheduled-onboarding-workflow.md) | 9am PT EventBridge Scheduler → `ohmgym-onboarding-workflow` → Okta + DynamoDB + Slack |
| [AWS Scheduled Offboarding Workflow](public-docs/11-aws-scheduled-offboarding-workflow.md) | 5pm PT leaver Lambda emitting `leaver.completed` |
| [GRC JML Audit Access](public-docs/12-grc-jml-audit-access.md) | Read-only IAM role + Claude Desktop AWS MCP setup (plus [MCP guide](public-docs/claude-desktop-grc-aws-mcp.md)) |
| [Access Review Broker PRD (design)](public-docs/13-access-review-broker-agent-prd.md) | Future design PRD for automated access-review workflows |
| [AWS Account Migration Plan](public-docs/15-aws-account-migration-plan.md) | Isolating the OhmGym lab account and deploying IAM Identity Center |
| [License Reclamation Roadmap](public-docs/16-license-reclamation-human-in-the-loop-roadmap.md) | Scanner, JSM queue, reclaim broker, and Cursor skill ([Phase 0–4 logs](public-docs/License%20Reclaimer/phase-4-human-in-the-loop.md)) |
| [Okta RBAC Reports](public-docs/reports/) | Auto-generated reconcile reports showing zero-drift state and remediation history |

## Roadmap

| # | Phase | Focus | Status |
|---|---|---|---|
| 1 | Auth0 Foundation | Tenant, RBAC, SAML → AWS + GWS, Actions | ✅ Preserved on local `auth0_sandbox` branch |
| 2 | Google Workspace Architecture | OU hierarchy, per-OU 2SV + app governance, `reconcile_config.py` | ✅ Complete |
| 3 | Okta RBAC Foundation | Profile schema, dept groups, group rules, config-as-code pipeline | ✅ Complete |
| 4 | Okta User Provisioning + Federation | 8 seed users · Okta → GWS SAML (`*Override` pattern) | ✅ Complete |
| 5 | Slack Platform Engineering | SCIM lifecycle, audit-log observability, JML triplet, activation hook | 🚧 Partial — SCIM + JML + hook ✅, SAML parked |
| 6 | Zendesk Integration | Ticket forms, API token, MCP server, JML tickets | ⏳ Planned |
| 7 | Cross-Platform Identity | Unified `sync_okta_all.py` drift detection; S3 + DynamoDB remote TF state | ⏳ Planned |
| 8 | Config-as-Code & AI Ops | Unified CI (lint, tests, zips, 7 TF stacks), MCP workflows | 🚧 Partial — CI + license-reclaim skill live |
| 9 | Non-SCIM License Reclamation | Scanner on `leaver.completed`, JSM queue, broker-only revoke, human confirm | ✅ Phases 0–4 live; dashboard card + `auto_reclaim` open |

## License

MIT
