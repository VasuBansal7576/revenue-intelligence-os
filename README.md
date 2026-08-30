# Revenue Intelligence OS

Local proof and production runbook for a Gong-style revenue-intelligence OS built around causal deal memory.

The demo and production paths are intentionally separate:

- Local demo proof is source-backed and runs without provider credentials.
- Live HydraDB, LLM, and CRM work is credential-gated and must fail closed when secrets or seeded records are missing.

## Install local dependencies

Use Node.js `^20.19.0` or `>=22.12.0` and Python 3.12:

```bash
npm ci
python3 -m venv .venv
.venv/bin/python -m pip install -r apps/api/requirements.txt pytest httpx
```

Root test commands read `CDI_PYTHON`. If it is unset, `scripts/test-api.sh` runs `python3`.

## Local Demo Proof

```bash
bash scripts/t5-docs-proof.sh
```

The proof artifact is written to:

```text
.omo/evidence/t5-docs-proof.txt
```

This proof checks the runnable docs surface, npm script listing, the seeded `CDI_DEMO_MODE=1` test contract, and the local wedge claims: DealTrace-style deal context, temporal replay, stale-followup risk, and cited actions. It does not call HydraDB, OpenAI, CRM, or live services.

## Local API And Web Demo

Run the actual local DealTrace workbench with seeded Northstar data:

```bash
CDI_DEMO_MODE=1 \
CDI_TENANT_ID=tenant_test \
CDI_AUTH_TOKEN=test-token \
PYTHONPATH=apps/api \
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

In a second terminal:

```bash
CDI_API_BASE_URL=http://127.0.0.1:8010 \
CDI_TENANT_ID=tenant_test \
CDI_AUTH_TOKEN=test-token \
npm --workspace @causal-deal/web exec next -- dev --port 3001
```

Open:

```text
http://127.0.0.1:3001/deals/deal_northstar_expansion
http://127.0.0.1:3001/deals/deal_northstar_expansion?as_of=2026-02-04T15:00:00Z
```

API readiness labels are exact: `local-demo`, `provider-not-ready`, or `live-provider-ready`.

```bash
curl -i http://127.0.0.1:8010/health
curl -i \
  -H "Authorization: Bearer test-token" \
  -H "X-Tenant-Id: tenant_test" \
  "http://127.0.0.1:8010/ops/readiness?tenant_id=tenant_test"
```

To verify the setup-required branch, stop the `3001` web server first, clear the generated Next cache, and run one no-env web server:

```bash
rm -rf apps/web/.next
env -u CDI_API_BASE_URL -u CDI_TENANT_ID -u CDI_AUTH_TOKEN \
npm --workspace @causal-deal/web exec next -- dev --port 3002
```

Then open:

```text
http://127.0.0.1:3002/deals/deal_northstar_expansion
```

Only run one Next dev server against `apps/web/.next` at a time; the directory is generated and safe to remove between local proof passes.

## Run the PaywallProof staging target

The adapter binds PaywallProof fixtures to the seeded Revenue Intelligence OS tenant. A successful export returns the private fixture marker with the real `export_pipeline_snapshot` job and its two deal rows. The marker proves user isolation. It is not the exported product data.

Start the API from a committed checkout:

```bash
TARGET_COMMIT="$(git rev-parse HEAD)"
CDI_DEMO_MODE=1 \
NODE_ENV=test \
CDI_TENANT_ID=tenant_test \
CDI_AUTH_TOKEN=test-token \
PAYWALLPROOF_STAGING_ENABLED=1 \
PAYWALLPROOF_ENVIRONMENT=test \
PAYWALLPROOF_ADAPTER_TOKEN=replace-with-random-local-token \
PAYWALLPROOF_REPLAY_SECRET=replace-with-a-different-random-local-secret \
PAYWALLPROOF_PRICE_ID=price_revenue_pipeline_monthly \
PAYWALLPROOF_BUILD_ID="$TARGET_COMMIT" \
PAYWALLPROOF_DATABASE_PATH=.cdi/paywallproof-target.sqlite \
PYTHONPATH=apps/api \
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

Build the existing web app with the local API rewrite:

```bash
CDI_API_BASE_URL=http://127.0.0.1:8010 \
npm --workspace @causal-deal/web run build
```

Start the built app on the target origin:

```bash
CDI_API_BASE_URL=http://127.0.0.1:8010 \
CDI_TENANT_ID=tenant_test \
CDI_AUTH_TOKEN=test-token \
npm --workspace @causal-deal/web exec next -- start --hostname 127.0.0.1 --port 3001
```

Open `http://127.0.0.1:3001/admin`. The Next server keeps `/admin` on the product UI and sends `/staging/*`, `/api/export`, and `/api/me` to the local API on the same target origin. An allowed export is labeled `Synthetic local replay`, lists each source-backed deal ID, and links records that have a complete detail workbench.

Use PaywallProof `local_replay` mode for this proof. The adapter calls no Polar, HydraDB, LLM, or CRM provider, so it does not validate payment-provider behavior. The production launch script sets `NODE_ENV=production`; `.env.production.example` also disables the adapter. Either guard makes every `/staging/*` route return 404 while leaving ordinary product routes separate.

## Live Runtime Env

```bash
export CDI_TENANT_ID="tenant_123"
export CDI_AUTH_TOKEN="server-token"
export CDI_API_BASE_URL="http://127.0.0.1:8010"
export HYDRA_DB_API_KEY="..."
export HYDRA_DB_BASE_URL="https://api.hydradb.com"

# LLM option A: OpenAI API key, required for audio transcription.
export OPENAI_API_KEY="..."
export OPENAI_MODEL="gpt-5.5"
export OPENAI_TRANSCRIPTION_MODEL="gpt-4o-transcribe"

# LLM option B: Codex subscription auth for text responses only.
export CDI_LLM_PROVIDER="codex"
export CDI_LLM_MODEL="gpt-5.3-codex"
# Optional; defaults to ~/.codex/auth.json when unset:
export CODEX_AUTH_FILE="$HOME/.codex/auth.json"

# Audio transcription option B: local/free faster-whisper command.
# The command must print transcript text to stdout. Use {audio_path} where the uploaded file path should go.
export CDI_TRANSCRIPTION_COMMAND="uv run '$PWD/scripts/transcribe_faster_whisper.py' {audio_path}"

export CDI_JOB_STORE_PATH=".cdi/ingestion-jobs.jsonl"
export PROVIDER_HTTP_TIMEOUT_SECONDS="30"

# CRM option A: hackathon/free manual CRM facts, no external CRM account.
export CDI_CRM_PROVIDER="manual"

# CRM option B: external CRM connector credentials.
export CRM_CLIENT_ID="..."
export CRM_CLIENT_SECRET="..."
export CRM_WEBHOOK_SECRET="..."

export CDI_SERVICE_TOKEN_HMAC_SECRET="..."
export CDI_SERVICE_TOKEN_ISSUER="cdi"
export CDI_SERVICE_TOKEN_AUDIENCE="providers"
```

`HYDRA_DB_BASE_URL`, `CDI_LLM_PROVIDER`, `CDI_LLM_MODEL`, `OPENAI_MODEL`, `OPENAI_TRANSCRIPTION_MODEL`, `CODEX_AUTH_FILE`, `CDI_JOB_STORE_PATH`, and `PROVIDER_HTTP_TIMEOUT_SECONDS` have defaults. Static bearer auth uses `CDI_AUTH_TOKEN`. HMAC service-token auth is enabled only when `CDI_SERVICE_TOKEN_HMAC_SECRET`, `CDI_SERVICE_TOKEN_ISSUER`, and `CDI_SERVICE_TOKEN_AUDIENCE` are all configured.

`/health` returns `provider-not-ready` until tenant auth basics plus HydraDB, an LLM provider, and CRM are configured. Set `CDI_CRM_PROVIDER=manual` for the free hackathon CRM path, or supply `CRM_CLIENT_ID`, `CRM_CLIENT_SECRET`, and `CRM_WEBHOOK_SECRET` for an external CRM connector. OpenAI uses `OPENAI_API_KEY`; Codex uses `CDI_LLM_PROVIDER=codex` plus `CODEX_ACCESS_TOKEN` or `~/.codex/auth.json`. `/ops/readiness?tenant_id=...` is tenant-authenticated and reports missing provider/config names only, never raw secret values.

## Live Run

```bash
npm ci
npm run build
scripts/production-start-api.sh
scripts/production-start-web.sh
```

Open `http://localhost:3000/deals/<deal_id>`.

For systemd and nginx templates, see [deploy/README.md](deploy/README.md). Copy `.env.production.example` to your managed secret store or `/etc/cdi/revenue-intelligence-os.env`, replace placeholders, then run:

```bash
EXPECTED_RUNTIME=live-provider-ready bash scripts/production-smoke.sh
```

## Verify

Docs/proof harness:

```bash
bash scripts/t5-docs-proof.sh
```

Full product gate:

```bash
CDI_PYTHON=.venv/bin/python npm run check
```

Production runtime smoke gate:

```bash
bash scripts/production-smoke.sh
```

## Runtime Contract

- Protected API routes require `Authorization: Bearer <token>` and `X-Tenant-Id: $CDI_TENANT_ID`.
- Transcript and audio ingestion create durable job status records and write `call_event`, `causal_link`, `deal_memory`, and `contact_memory` records.
- Knowledge ingest accepts playbooks, battlecards, ICP definitions, source facts, and integration facts.
- Deal context, timeline replay, intelligence, CRM sync, and pipeline summary read provider data and fail closed until required credentials are present.
- `/intelligence/deal/{deal_id}` validates action citations against current memory and knowledge ids before returning.
- The web workbench fetches API context, timeline, replay, intelligence, graph anchors, evidence anchors, and cited actions; missing browser/server env renders setup-required state.

## API Routes

- `GET /health`
- `GET /ops/readiness?tenant_id=...`
- `POST /calls/ingest`
- `POST /calls/ingest/audio`
- `GET /calls/jobs/{job_id}`
- `GET /accounts?tenant_id=...`
- `GET /accounts/{account_id}?tenant_id=...`
- `GET /deals?tenant_id=...`
- `POST /knowledge/ingest`
- `POST /crm/sync`
- `GET /pipeline/summary?tenant_id=...`
- `GET /deals/{deal_id}/context?tenant_id=...`
- `GET /deals/{deal_id}/timeline?tenant_id=...`
- `GET /deals/{deal_id}/timeline?tenant_id=...&as_of=...`
- `GET /calls?tenant_id=...`
- `GET /calls/{call_id}?tenant_id=...`
- `GET /search?tenant_id=...&q=...`
- `GET /intelligence/deal/{deal_id}?tenant_id=...`
- `GET /forecast/summary?tenant_id=...`
- `GET /forecast/submissions?tenant_id=...`
- `GET /coaching/scorecards?tenant_id=...`
- `GET /coaching/reps/{rep_id}?tenant_id=...`
- `GET /engage/tasks?tenant_id=...`
- `GET /engage/tasks/{task_id}?tenant_id=...`
- `POST /assistant/query?tenant_id=...`
- `GET /admin/users?tenant_id=...`
- `GET /admin/settings?tenant_id=...`
- `GET /audit/events?tenant_id=...`
- `GET /exports?tenant_id=...`
- `GET /exports/{export_id}?tenant_id=...`

## Web Routes

- `/deals`
- `/accounts`
- `/calls`
- `/forecast`
- `/coaching`
- `/engage`
- `/assistant`
- `/admin`
- `/ingestion`
- `/deals/deal_northstar_expansion`

## Credential Boundary

Local proof covers docs wiring, config contracts, fail-closed behavior, citation enforcement, route shape, job status, and web setup-required rendering. Live HydraDB, LLM responses, audio transcription, and CRM provider success require supplied credentials or local command configuration plus seeded production records. Codex subscription auth can satisfy text LLM responses, but not audio transcription; set `CDI_TRANSCRIPTION_COMMAND` for local/free audio transcription.

The credential handoff verdict is explicit: live provider behavior is not proven until credentials are supplied and the live validation commands pass against seeded provider records. See [Credential Handoff Verdict](docs/credential-handoff-verdict.md).

Deployment handoff artifacts are in `.env.production.example`, `scripts/production-start-api.sh`, `scripts/production-start-web.sh`, `scripts/production-smoke.sh`, `deploy/systemd/`, and `deploy/nginx/`.

## Dependency Gate

The lockfile uses Next.js 16.3.3 and a supported Node.js runtime. Run `npm audit --package-lock-only --audit-level=high` with `CDI_PYTHON=.venv/bin/python npm run check`; pull requests enforce both commands.

## Docs

- [Local Demo Proof](docs/local-demo-proof.md)
- [Context](docs/context.md)
- [Production Runbook](docs/production-runbook.md)
- [HydraDB Integration](docs/hydradb-integration.md)
- [Credential Handoff Verdict](docs/credential-handoff-verdict.md)
- [Deployment Handoff](deploy/README.md)
