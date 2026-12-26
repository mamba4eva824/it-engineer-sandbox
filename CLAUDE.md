# IT Operations Sandbox

## Project Purpose
Enterprise SaaS platform engineering lab replicating real-world collaboration platform administration, identity automation, cloud security, and human-in-the-loop operations using **Okta** (IdP), **Google Cloud Identity Free** (collaboration), **Slack Enterprise Grid Sandbox** (communication), **Jira Service Management / GitHub / Linear** (non-SCIM SaaS), and **AWS us-west-1** (serverless JML, license reclamation, DynamoDB audit trails, Secrets Manager).

## Mock Company: "NovaTech Solutions"
A 100-person SaaS startup with departments: Engineering, IT-Ops, Finance, Executive, Data, Product, Design, HR, Sales, Marketing.

## Architecture
- **Identity Provider**: Okta Integrator Free (`$OKTA_ORG_URL`) — Private Key JWT API Services app, custom profile schema, 10 department groups, group rules, SAML/SCIM lifecycle. (Legacy Auth0 work is preserved on the local `auth0_sandbox` branch.)
- **Collaboration**: Google Cloud Identity Free (`$GWS_DOMAIN`) — 10 department OUs, Directory API, Admin SDK, per-OU 2SV and app-access governance.
- **Communication**: Slack Enterprise Grid Sandbox — SCIM provisioning/deprovisioning, Audit Logs API, `#joiner-it-ops` / `#leaver-it-ops` audit channels.
- **Cloud**: AWS `us-west-1` — scheduled onboarding/offboarding Lambdas, reactive activation-hook Lambda, license scanner + reclaim broker Lambdas, DynamoDB audit tables (90-day TTL), Secrets Manager, IAM least-privilege GRC read role (`terraform/aws-grc-audit/`), and IAM Identity Center permission sets (`terraform/aws-identity-center/`).
- **License reclamation**: After offboarding, `ohmgym-license-scanner` inventories GitHub, Linear, and Jira on `leaver.completed`. Active seats or incomplete scans open a JSM License Reclamation ticket. `.cursor/skills/reclaim-licenses` dry-runs, waits for human confirm, then invokes `ohmgym-license-reclaim-broker` — the only component holding SaaS write tokens. Allowlist: `config/licenses/apps.json` (`auto_reclaim` is `false`).
- **Config-as-Code & CI**: Python scripts against SaaS APIs (`export_config.py` / `reconcile_config.py --audit/--apply/--dry-run`), Terraform root stacks for AWS, unified GitHub Actions CI (`.github/workflows/ci.yml`).
- **Dashboard & Visualizations**: FastAPI SaaS License Dashboard (`dashboard/`) and interactive 3D architecture flowcharts (`public-docs/visualizations/grc-jml-audit-architecture.html`, served at `/architecture`).

## Directory Structure
```text
.cursor/skills/reclaim-licenses/  # Human-in-the-loop JSM reclaim skill
.github/workflows/ci.yml          # Unified CI (lint, unit, 5 Lambda suites/zips, 7 TF stacks)
.mcp.json                         # MCP server configs (portable; credentials via .env)
config/
  aws/                            # Sanitized AWS desired-state reference JSON
  dashboard/                      # License cap configuration (license-limits.json)
  gws/                            # Google Workspace desired-state config
  jira/                           # JSM custom field mapping (bundled into scanner Lambda)
  licenses/                       # Non-SCIM app allowlist (apps.json)
  okta/                           # Okta RBAC desired state + seed/GRC user fixtures
dashboard/                        # FastAPI SaaS License & JML pipeline dashboard
  collectors/                     # Okta, GWS, and Slack collectors
  static/                         # HTML/CSS/JS frontend
lambdas/
  _shared/                        # Pure-Python helpers vendored at zip build time
  _build_common.sh                # Shared deterministic zip build helper
  okta_activation_handler/        # Reactive Okta event hook Lambda → #joiner-it-ops
  onboarding_workflow/            # Scheduled 9am PT joiner activation Lambda
  offboarding_workflow/           # Scheduled 5pm PT leaver deactivation + EventBridge emitter
  license_scanner/                # Read-only seat inventory on leaver.completed
  license_reclaim_broker/         # Allowlisted revoke API; sole holder of write secrets
public-docs/                      # Architecture write-ups, reports, Phase 0–4 logs
  visualizations/                 # Self-contained 3D architectural stage flowcharts
scripts/
  dashboard/                      # Uvicorn launcher + dashboard README
  grc/                            # GRC test-user provisioning, group assign, DynamoDB query CLI
  gws/                            # Admin SDK / Directory / policy audit & reconcile scripts
  licenses/                       # Shared GitHub/Linear/Jira connectors + scan/reclaim CLIs
  lifecycle/                      # Cross-platform Joiner / Mover / Leaver CLI workflows
  offboarding/                    # Scheduled leaver helpers (endDate, invoke, replay, restage)
  okta/                           # Okta Private Key JWT config-as-code & provisioning scripts
  onboarding/                     # Scheduled joiner helpers (seed, invoke, replay)
  slack/                          # Slack Web/Audit API helpers + JML notification helpers
terraform/
  aws-secrets/                    # Shared ohmgym-jml/* secrets
  aws/                            # Activation-hook Lambda + Function URL
  aws-onboarding/                 # 9am PT scheduler + Lambda + DynamoDB + alarm
  aws-offboarding/                # 5pm PT scheduler + Lambda + DynamoDB + EventBridge emit
  aws-license-reclaim/            # Scanner + broker Lambdas, DynamoDB GSI, DLQ, SNS alarms
  aws-grc-audit/                  # Read-only IAM assume-role for DynamoDB audit tables
  aws-identity-center/            # IAM Identity Center groups, users, permission sets
tests/
  unit/                           # Terraform/handler contract tests + dashboard unit tests
  integration/                    # Opt-in live AWS tests (JML_INTEGRATION=1)
logs/                             # Auto-generated JSONL activity logs (gitignored)
```

## Key Conventions
- All automation is **Python against SaaS APIs** — never console clicks.
- Credentials live in gitignored `.env` (see `.env.example`) locally and AWS Secrets Manager in Lambda.
- User metadata follows `{ department, role_title, cost_center, manager_email, start_date }` (plus `endDate` for offboarding and `githubUsername` for license reclamation).
- Config-as-code pattern is consistent across Okta and GWS: `config/{platform}/desired-state.json` + `scripts/{platform}/export_config.py` + `scripts/{platform}/reconcile_config.py --audit/--apply/--dry-run`.
- Lambda packaging uses **no Lambda Layers**: `bash lambdas/<name>/build.sh` vendors `lambdas/_shared/` and `scripts/licenses/` modules directly into a deterministic zip archive.
- Run each Lambda test directory in its own `pytest` invocation (each `conftest.py` puts its own `handler.py` on `sys.path` and starts `moto`).

## Current Status
- Okta RBAC, GWS OU/policies, Slack SCIM lifecycle, reactive activation hook, scheduled onboarding/offboarding, GRC read-only audit access, and Phases 0–4 non-SCIM license reclamation (`public-docs/16-license-reclamation-human-in-the-loop-roadmap.md`) are implemented and live-validated.
- Still open: dashboard card for license-reclaim tickets/seats recovered, opt-in `auto_reclaim`, Slack SAML (parked), and Zendesk integration. Figma stays disabled (`enabled: false`).
