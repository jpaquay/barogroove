# BaroGroove Production Release Checklist

Step-by-step release runbook for shipping BaroGroove (`barogroove-api` on Cloud Run and Firebase Hosting site `barogroove` serving `https://bg.netdev.be`, all in `europe-west1`).

---

## 1. Confirm Green `master` CI

Verify the latest `master` commit is green across all workflows before initiating a release:

- **`CI` — `Backend tests`** (`.github/workflows/ci.yml`):
  - `ruff check .` and `ruff format --check .`
  - `mypy backend app.py`
  - `pytest -q` (offline: `BG_ENVIRONMENT=local BG_WEATHER_OFFLINE=1`)
  - `A2UI fixture drift check` (`python -m scripts.gen_a2ui_fixtures`)
  - `Eval Flywheel` (`pytest tests/evals -q`)
  - `Demo smoke test` (`python -m scripts.demo`)
  - `Cold-start import guard` (`python -m scripts.profile_startup --check --max-ms 2500`)
- **`Eval Scorecard` — `Sonic-Sky Eval Scorecard`** (`.github/workflows/eval-scorecard.yml`):
  - Review the job summary scorecard for regressions and confirm `pytest tests/evals -q` passed.
- **`CI` — `Security invariants`**:
  - `MCP principal derivation` (`pytest tests/test_mcp_security.py -q`)
  - `Trivy secret scan` (`trivy fs --scanners secret --exit-code 1 .`)
  - `Trivy IaC/config scan` (`HIGH,CRITICAL`)
  - `Dependency audit (pip-audit)` (`pip-audit -r requirements.txt`)
  - No caller-supplied identity grep check (`backend/app/mcp/manifest.py`)
- **`CI` — `Flutter build`**:
  - `flutter pub get`, `flutter analyze`, `flutter test`, and `flutter build web --release` (pinned Flutter SDK `3.47.3`).

## 2. Pre-Deploy Baseline Audit

Capture the current live posture with the zero-credential, read-only smoke audit before rolling out:

```bash
uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --allow-microphone-self --markdown
# Strict Permissions-Policy check (requires microphone=()):
uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --markdown
# Optional archival artifact:
uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --allow-microphone-self --json
```

The audit verifies:

1. Un-hashed JavaScript `Cache-Control` overrides on `/nd-analytics.js`, `/sw.js`, `/boot.js`, and `/main.dart.js` (must include `no-cache` or `no-store`, and must **not** include `immutable`).
2. Root `/` security headers: `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Permissions-Policy` containing `microphone=()` by default (or `microphone=(self)` when `--allow-microphone-self` is passed), and `Content-Security-Policy` with `object-src 'none'` and `frame-ancestors 'none'`.
3. `GET /api/healthz` returns HTTP `200` (matching Firebase Hosting's `/api/**` rewrite; override with `--health-path /healthz` when probing Cloud Run directly).
4. Anonymous `POST /mcp` returns HTTP `401` (never `200`).
5. `GET /share/nonexistent-audit-probe` returns HTTP `404` (never SPA HTML `200`).

> **Note on `Permissions-Policy` `microphone`**: As of `HEAD`, `firebase_cfg/firebase.json` and `backend/app/main.py` intentionally emit `microphone=(self)` to support Advisor voice input (`frontend/lib/advisor/voice_io_web.dart`; see [`docs/SECURITY_HARDENING.md`](./SECURITY_HARDENING.md) Section 1.1). `scripts/audit_live_site.py` defaults to strict `microphone=()` and reports the observed policy value; pass `--allow-microphone-self` to accept the documented `microphone=(self)` policy (while still rejecting wildcard or third-party origins).

## 3. Trigger the Private Production Deployment

- In this public repository (`jpaquay/barogroove`), `.github/workflows/deploy.yml` is **`workflow_dispatch`-only** — pushes to `main` never auto-deploy or overwrite production.
- Trigger production rollout from the **separate private upstream repository** (which holds the private IAM allowlist, Workload Identity Federation provider, and `production` GitHub Environment gate):
  1. Ensure the target commit from `master` is synced into the private upstream repository.
  2. Trigger the `Deploy` workflow (leave `skip_hosting: false` when Hosting, `firebase.json`, Firestore rules, or indexes changed; set `skip_hosting: true` for backend-only deploys).
  3. Approve the `production` environment prompt if required reviewers are enabled.
  4. Confirm workflow order completes cleanly:
     - `Pre-deploy gate` (tests + `mcp_require_auth` default is `True`).
     - `Backend -- Cloud Build + Cloud Run` (`europe-west1`, `barogroove-api`, Firestore `(default)` location check, Cloud Run `/healthz` `200` and anonymous `POST /mcp` `401` matching `BG_MCP_ENABLED=true` in `deploy/cloudrun.yaml`).
     - `Frontend -- rules, indexes, Hosting` (`firestore:rules,firestore:indexes` deployed **before** `hosting:barogroove`).

## 4. Post-Deploy Live Smoke Audit

Re-run the read-only live audit after Cloud Run traffic shifts and Hosting completes:

```bash
uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --allow-microphone-self --markdown
```

- Confirm exit code `0` (pass `--allow-microphone-self` while Advisor voice input is enabled; without it, `header:permissions-policy` strictly requires `microphone=()`).
- Confirm `GET /api/healthz` returns HTTP `200` through Firebase Hosting (use `--health-path /healthz` only when probing Cloud Run directly).
- Confirm `/nd-analytics.js`, `/sw.js`, `/boot.js`, and `/main.dart.js` are served with `no-cache`/`no-store` (no `immutable`).
- Optionally spot-check `https://bg.netdev.be/legacy` returns `"Hello World!!"` to confirm the Hosting-to-Cloud-Run rewrite end-to-end.

## 5. Post-Deploy `FirestoreTTLStore` Multi-Instance Smoke Check (`maxScale > 1`)

`deploy/cloudrun.yaml` configures `autoscaling.knative.dev/maxScale: "10"`. Ephemeral multi-instance state is persisted via `FirestoreTTLStore` (`backend/app/security/durable_store.py`) with a native UTC `expire_at` timestamp field across three collections in the `europe-west1` `(default)` Firestore database:

- `oauth_states` (`backend/app/routes/pairing.py`)
- `confirm_tickets` (`backend/app/mcp/confirm.py`)
- `forge_jobs` (`backend/app/forge/jobs.py`)

Verify after deploy:

1. In Google Cloud Console / CLI, confirm Firestore TTL policies are enabled on the `expire_at` field for `oauth_states`, `confirm_tickets`, and `forge_jobs`.
2. Exercise one OAuth pairing start or one async forge job against `https://bg.netdev.be` and confirm the corresponding document is written with a UTC `expire_at` field and readable across consecutive requests/replicas.
3. Inspect Cloud Run logs for `barogroove-api` (`logger=barogroove.security.durable_store`) to confirm there are no repeated Firestore errors or silent degradations to in-process `MemoryTTLStore`.

## 6. Rollback Procedure

### Cloud Run (`barogroove-api`)

Shift 100% of traffic back to the last known-good revision:

```bash
gcloud run revisions list \
  --service barogroove-api \
  --region europe-west1 \
  --project "${PROJECT_ID}" \
  --limit 5

gcloud run services update-traffic barogroove-api \
  --region europe-west1 \
  --project "${PROJECT_ID}" \
  --to-revisions="${PREVIOUS_REVISION}=100"
```

- Because `deploy/cloudrun.yaml` pins Secret Manager references per revision, rolling back traffic restores both the previous image and its revision configuration. Verify Secret Manager versions were not prematurely disabled.

### Firebase Hosting (`barogroove`) & Firestore

- **Hosting**: Roll back to the previous release in Firebase Console (**Hosting → `barogroove` → Release history → Roll back**), or re-run the private deploy workflow from the previous green commit.
- **Firestore rules/indexes**: Keep rules backward-compatible across consecutive releases. If a rule regression must be reverted immediately, redeploy `firebase_cfg/firestore.rules` from the previous known-good commit with `firebase deploy --only firestore:rules --project "${PROJECT_ID}" --non-interactive`.

After rollback, re-run `uv run python -m scripts.audit_live_site --base-url https://bg.netdev.be --allow-microphone-self --markdown` and record the incident and revision IDs.

## 7. GitHub App Workflow Permissions Note

By default, GitHub Apps without workflow write permission cannot modify `.github/workflows/*`. If autonomous agents operating under **`@scion-software-factory`** should be allowed to open PRs that edit `.github/workflows/*`, enable **`Workflows: Read and write`** for **`@scion-software-factory`** in the repository/organization **GitHub App installation settings**.

Keep the security boundary between `.github/workflows/ci.yml` / `.github/workflows/eval-scorecard.yml` (zero cloud credentials, safe on fork PRs) and `.github/workflows/deploy.yml` (WIF + `production` environment gate, `workflow_dispatch`-only on the public mirror) intact on every workflow change.
