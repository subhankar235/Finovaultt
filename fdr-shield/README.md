# FDR Shield

**AICTE security-deposit & Fixed Deposit Receipt (FDR) management, with workflow automation, OCR-assisted verification and a guard-railed natural-language Command Center.**

> **Disclaimer.** FDR Shield is a hackathon project and is **not** an official AICTE product or connected to AICTE systems or live banking infrastructure. The bank gateway is a seeded **mock**; verification results are advisory and do **not** prove document authenticity or constitute real-bank verification.

![Smart India Hackathon](https://img.shields.io/badge/Smart%20India%20Hackathon-SIH-0B3D91?style=flat-square)
![Category](https://img.shields.io/badge/GovTech%20%7C%20RegTech-1565C0?style=flat-square)
![Bank Verification](https://img.shields.io/badge/Bank%20Verification-Simulated-F9A825?style=flat-square)
![Status](https://img.shields.io/badge/Status-Prototype-455A64?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-2E7D32?style=flat-square)

![FastAPI](https://img.shields.io/badge/FastAPI-async-009688) ![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-async-red) ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-workflow%20engine-336791) ![Celery](https://img.shields.io/badge/Celery-Redis-37814A) ![React](https://img.shields.io/badge/React-Vite-61DAFB) ![Storage](https://img.shields.io/badge/Storage-S3%20%2F%20MinIO%20%2F%20Neon-orange)

![NidhiTrack public landing page](docs/screenshots/landing.png)

*Public landing page — `PublicLandingPage.jsx`, served at `/` before sign-in.*

---

## Contents

- [Highlights](#highlights)
- [Architecture](#architecture)
- [Quick start (Docker Compose)](#quick-start-docker-compose)
- [Service URLs](#service-urls)
- [Demo accounts & 4-step walkthrough](#demo-accounts--4-step-walkthrough)
- [Configuration reference](#configuration-reference)
- [Roles & authentication](#roles--authentication)
- [Workflow engine](#workflow-engine)
- [Command Center (LLM agents)](#command-center-llm-agents)
- [OCR](#ocr)
- [Document storage (MinIO / Neon)](#document-storage-minio--neon)
- [Production bootstrap](#production-bootstrap)
- [No-Docker Windows demo](#no-docker-windows-demo)
- [Testing & verification](#testing--verification)
- [Troubleshooting](#troubleshooting)

---

## Highlights

| Area | What you get |
|---|---|
| **Three portals** | Institution, AICTE Official and Super Admin, each with role-based screens and its own sign-in entry point. |
| **Durable workflows** | PostgreSQL-backed workflow with transactional outbox, Celery nodes, checkpoints, retries, lease reclaim, replay and live SSE progress. |
| **OCR + format screen** | Optional Ollama Cloud vision OCR plus an advisory FDR-like format check. Manual entry always works. |
| **Mock bank verification** | Declared values are compared against a seeded mock bank; a trust badge is updated. |
| **Command Center** | Natural-language queries and operations, interpreted into a **typed allowlist**, server-authorized, confirmed before any mutation. |
| **Deterministic fallbacks** | If OCR, the LLM or ML is unavailable, the UI says so and falls back to database-grounded answers. |
| **Notifications** | Reminder/correction emails via outbox; ambiguous SMTP sends are marked *uncertain/dead*, never blindly resent. |
| **Security** | HttpOnly rotating refresh cookies, signed double-submit CSRF, role-checked portals, MFA key support, private document storage with short-lived signed links. |
| **ML governance** | Gate 0 at `/admin/ml`; no model trains until real data volume and review criteria qualify. Synthetic rows are excluded from real metrics. |

## Architecture

```mermaid
flowchart LR
  subgraph Client
    UI[React / Vite portal]
  end
  subgraph Backend
    API[FastAPI API]
    W[Celery workers + Beat]
  end
  UI -- cookies + CSRF --> API
  API --> PG[(PostgreSQL<br/>data, workflows, outbox, sessions)]
  API --> R[(Redis<br/>broker / cache / rate limit)]
  API --> S3[(MinIO / Neon<br/>private FDR scans)]
  W --> PG
  W --> R
  W --> OCR[Ollama Cloud OCR<br/>optional]
  W --> BANK[Mock bank gateway :9100]
  API --> LLM[Agent LLM<br/>optional]
  W --> MAIL[SMTP / Mailhog]
```

- **Sessions** live in PostgreSQL (rotating refresh tokens). Redis is *not* the auth session store.
- **Structured FDR case data** is retrieved with SQL. Vector/RAG search is used only for policy/document evidence in the Institutional AI Assistant, always scoped by tenant.
- Expensive endpoint limits use Redis atomically when available. During a Redis outage, the bounded fallback is per backend process/worker and is **not** a globally distributed limit; `/health/redis` reports Redis availability.

## Quick start (Docker Compose)

**Requirements:** Docker Engine with the Compose plugin.

```powershell
# 1. Create backend/.env (ignored by git) and set a strong JWT secret (>= 32 chars)
python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as JWT_SECRET

# 2. Build and start
docker compose up --build -d

# 3. Migrate and seed (dev/test only)
docker compose exec backend alembic upgrade head
docker compose exec backend python -m scripts.seed
docker compose exec backend python -m scripts.backfill_workflows
docker compose exec backend python -m scripts.demo_flow   # optional automated end-to-end demo
```

> Use **one host consistently** (`localhost` *or* `127.0.0.1`, never both) so cookies stay in the same scope.

For a direct Windows backend using the Compose PostgreSQL host port, set the
ignored `backend/.env` value explicitly (replace every placeholder):

```dotenv
DATABASE_URL=postgresql+asyncpg://YOUR_DB_USER:YOUR_DB_PASSWORD@127.0.0.1:5434/fdrshield
```

Run `python scripts/check_database.py` from `backend` before starting Uvicorn.
The diagnostic uses the same settings source as FastAPI and Alembic; it reports
DNS, TCP, direct asyncpg and SQLAlchemy checks without printing the connection
string or password. Production PostgreSQL URLs should use the provider's real
hostname and SSL settings, such as `?ssl=require`.

## Service URLs

| Service | URL |
|---|---|
| Frontend | http://localhost:5173 |
| API docs | http://localhost:8000/docs |
| Mock bank docs | http://localhost:9100/docs |
| MinIO console | http://localhost:9001 |
| Mailhog (invites, resets, alerts) | http://localhost:8025 |
| PostgreSQL (host) | `localhost:5434` (override with `POSTGRES_HOST_PORT`); containers use `postgres:5432` |

## Demo accounts & 4-step walkthrough

Created by `python -m scripts.seed`. **Development only.** Password for all: `DemoPass123!`

| Role | Email |
|---|---|
| Institution 1 | `institution1@example.test` |
| Institutions 2–5 | `institution2@example.test` … `institution5@example.test` |
| AICTE Official | `officer@example.test` or `chief@example.test` |
| Super Admin | `admin@example.test` |

1. **Upload.** Sign in as `institution1@example.test` and upload a scan. Seed adds 15 sample records and copies genuine SBI, HDFC and PNB reference scans into `backend/sample_scans`. Text-only negative samples live in `backend/tests/fixtures/negative_samples/`.
2. **Extract & verify.** With Ollama configured, OCR extracts fields; otherwise enter them manually. Declared values are compared with the mock bank and the trust badge updates.
3. **Review.** Sign in as `officer@example.test`, inspect the SplitViewer, approve or reject. As `admin@example.test`, fire `POST /api/v1/notifications/test?fdr_id=<id>&stage=T-90` and check Mailhog.
4. **Refund.** Request a refund on a matured, verified FDR, then approve/reject as either AICTE Official. Audit entries appear in the Bureau portal.

Prefer automation? `docker compose exec backend python -m scripts.demo_flow` runs the whole sequence (upload → verify → approve → T-90 alert → Mailhog check → refund). The matching pytest integration test is opt-in: `FDR_INTEGRATION_URL=http://localhost:8000`.

## Configuration reference

`backend/.env.example` holds development-only Compose values and **no keys**. Copy it to the ignored `backend/.env`. Compose loads `backend/.env` as overrides.

| Variable | Purpose | Notes |
|---|---|---|
| `JWT_SECRET` | Token signing | **Required**, ≥ 32 chars |
| `ACCESS_TOKEN_MINUTES` / `REFRESH_TOKEN_DAYS` | Session lifetimes | Defaults `720` / `30` |
| `APP_ENV` | `dev`, `test`, `prod` | Seeding is blocked outside dev/test |
| `COOKIE_SECURE`, `FRONTEND_ORIGIN`, `CORS_ORIGINS`, `MFA_ENCRYPTION_KEY` | Production hardening | All required in prod, behind HTTPS |
| `SUPER_ADMIN_SETUP_SECRET` | Enables `/super-admin/setup` | Remove after setup |
| `OCR_ENGINE`, `OCR_SPACE_API_KEY`, `OCR_SPACE_ENGINE`, `OCR_SPACE_LANGUAGE`, `OCR_SPACE_TIMEOUT_SECONDS` | OCR.space OCR | Development/Compose default: `ocr_space`, Engine 3 for table accuracy; add a free key to `backend/.env` |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_API_KEY`, `OLLAMA_TIMEOUT`, `OCR_FORMAT_CHECK` | Optional Ollama OCR | Select with `OCR_ENGINE=ollama_vision`; Ollama provides the optional format screen |
| `COMMAND_LLM_ENABLED`, `COMMAND_LLM_GROQ_*`, `COMMAND_LLM_GEMINI_*`, `COMMAND_LLM_OPENROUTER_*`, `COMMAND_LLM_PROVIDER_TIMEOUT` | Command Center LLM | Separate from OCR; disabled by default; tries configured providers Groq → Gemini → OpenRouter |
| `STORAGE_BACKEND` | `s3` or `local` | |
| `S3_ENDPOINT`, `S3_PUBLIC_ENDPOINT`, `S3_REGION`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET` | Object storage | See [storage](#document-storage-minio--neon) |
| `POSTGRES_HOST_PORT` | Host port for Postgres | Default `5434` |
| `CELERY_TASK_ALWAYS_EAGER` | Inline workflows (no Redis/worker) | Local dev only |

> 🔐 **Never** put keys or secrets in frontend `VITE_*` variables or commit them.

## Roles & authentication

- **Separate sign-in entry points** for Institution, AICTE Official and Super Admin, backed by one shared, role-derived SSO session. The backend checks the selected portal against the stored role; cross-portal credentials get a generic auth error and client-supplied role fields are ignored.
- **Cookies:** access and rotating refresh tokens are HttpOnly; browser state holds only the user profile. Unsafe requests use signed double-submit CSRF. Refresh is single-flight (and uses the browser lock across tabs); transient refresh-service failures don't clear the session.
- **Self-registration:** Institution and AICTE Official applicants register and enter the approval queue immediately (email verification is temporarily disabled).
- **Approvals:** AICTE Officials decide Institution applications. Super Admins decide AICTE Official applications and may also decide Institution applications.
- **Legacy compatibility:** existing `admin` role rows are the stored Super Admin role.
- **Admin-created accounts** get one-time invites (visible in Mailhog locally).

After upgrading, run `python -m alembic upgrade head` to move older applicants out of `pending_email_verify`.

## Workflow engine

New submissions enter a PostgreSQL-backed workflow through a **transactional outbox**. Celery executes extraction, validation and routing nodes and:

- records checkpoints and errors,
- retries transient failures,
- waits for corrections or official review,
- reclaims expired worker leases.

The Official portal offers a persisted **control room**, **exception inbox**, **SSE progress**, and workflow **inspection/replay**.

**Upgrading an existing database:** run the idempotent `backfill_workflows` script before relying on the new status projections. It imports a *current-state snapshot only*; legacy node-level run history cannot be reconstructed.

## Command Center (LLM agents)

A natural-language interface available in all three portals. Users can phrase FDR requests in their own words, and the LLM can compose up to five registered tools into one proposed plan. The LLM **interprets**; the server **decides**.

**How it stays safe**

1. The LLM maps varied wording to a typed, allowlisted intent (JSON is requested in the prompt and strictly validated server-side).
2. The server validates every proposed tool and argument, enforces role and institution scope, resolves case references, previews effects, and shows the complete plan.
3. Mutating operations require confirmation; results persist in `command_executions`. Pending work is never shown as complete.
4. For read-only FDR questions, the server queries PostgreSQL first and gives only the bounded result to the LLM to phrase the answer (up to 200 maturity matches per query; larger totals are counted and flagged as capped).
5. If an LLM provider is missing, slow or returns invalid output, the next configured provider is tried; if all fail, the UI labels a deterministic, database-grounded **fallback**.

**Scope by role**

| Role | Capabilities |
|---|---|
| Institution | Read-only queries scoped to own institution |
| AICTE Official | Authorized reads + workflow operations |
| Super Admin | Read-only; no financial approval or release authority |

**Read tools:** total counts, latest FDRs (by descending record ID, as rows have no creation timestamp), maturity search, combined maturity/discrepancy analysis, workflow-state lists, FDR details/status, task-status lookup, failed-notification summaries.
**Operations:** document rechecks, failed-node retries, workflow pause/resume, reminder drafts, escalation.
**Never in Command Center:** case approval/rejection, release decisions, arbitrary administration, free-form SQL.

**Enable it**

```text
COMMAND_LLM_ENABLED=true
COMMAND_LLM_PROVIDER_TIMEOUT=15
COMMAND_LLM_GROQ_API_KEY=<your Groq key>
COMMAND_LLM_GEMINI_API_KEY=<your Gemini key>
COMMAND_LLM_OPENROUTER_API_KEY=<your OpenRouter key>
```

Provider URLs and default models are listed in `backend/.env.example`; override model names if provider availability changes. Put keys only in backend environment secrets. Ollama settings are OCR-only and are not read by the Command Center.

Conversations are persisted per user; follow-up context is bounded and used only for reference resolution, while case facts are always re-read through scoped tools. Run `python -m alembic upgrade head` on existing deployments to add the conversation identifier column.

## Institutional AI Assistant (bounded autonomy)

The Institutional AI Assistant is the role-scoped conversational pipeline behind
`/api/v1/institution/assistant/messages`. It is separate from the AICTE Command
Center: it uses only `INSTITUTION_*` LLM credentials, its own role-filtered tool
registry and central dispatcher, tenant-scoped RAG, and persisted run state.
The LLM **proposes** plans; the server **validates, executes, verifies, and
audits** them.

The default configuration keeps the legacy single-tool pipeline active
(`INSTITUTION_AGENT_AUTONOMY_ENABLED=false`). Setting it to `true` enables the
bounded autonomous planner/verifier/replanner loop. `INSTITUTION_AGENT_SHADOW_MODE=true`
while autonomy is off computes and stores the proposed plan without executing
it, while the legacy pipeline still answers the request.

### Architecture

```mermaid
flowchart LR
  subgraph Client["Client"]
    UI["Institution / Official UI"]
  end
  subgraph API["FastAPI: authentication, RBAC, rate limit"]
    MSG["POST /institution/assistant/messages"]
    GETRUN["GET /institution/assistant/runs/{run_id}"]
    CANCEL["POST /institution/assistant/runs/{run_id}/cancel"]
  end
  subgraph Assistant["Institution Assistant Service"]
    SVC["Assistant orchestrator<br/>run create / resume / finalize"]
    GRAPH["LangGraph StateGraph<br/>safety -> context -> supervisor -> ..."]
  end
  subgraph Pipeline["Bounded agent pipeline"]
    CTX["Context loader + memory"]
    LEGACY["Legacy intent planning<br/>single-tool / explicit RAG"]
    PLAN["Autonomous planner"]
    DISC["Tool discovery<br/>registry + RBAC filter"]
    RAG["Tenant-scoped RAG<br/>rerank + citations"]
    EXEC["Tool execution engine<br/>dependencies, retries, loop guard"]
    VER["Verifier + critic"]
    REPLAN["Bounded replanner"]
  end
  subgraph Security["Execution, persistence and audit"]
    DISP["Central dispatcher<br/>RBAC / tenant / schema / confirmation / idempotency"]
    TOOLS["Registered tools"]
    PG[("PostgreSQL<br/>institution_agent_runs<br/>institution_agent_steps<br/>conversations + pending actions")]
    AUDIT[("Append-only audit_logs")]
  end
  subgraph External["Institutional-only providers"]
    LLM["INSTITUTION_* LLM<br/>sanitized prompts"]
    VEC["pgvector policy/document chunks"]
  end

  UI --> MSG
  UI --> GETRUN
  UI --> CANCEL
  MSG --> SVC
  GETRUN --> SVC
  CANCEL --> SVC
  SVC --> GRAPH
  GRAPH --> CTX
  GRAPH --> LEGACY
  GRAPH --> PLAN
  PLAN --> DISC
  LEGACY --> DISC
  DISC --> RAG
  DISC --> EXEC
  RAG --> EXEC
  EXEC --> VER
  VER -->|replan| REPLAN
  REPLAN --> DISC
  VER -->|finish / fail / ask_user| CTX
  EXEC --> DISP
  DISP --> TOOLS
  RAG --> VEC
  PLAN --> LLM
  VER --> LLM
  REPLAN --> LLM
  SVC --> PG
  DISP --> AUDIT
  SVC --> AUDIT
```

### Execution flow

```mermaid
flowchart TB
  START([User message or confirmation resume]) --> SAFE[safety_validation]
  SAFE -->|resume_from_confirmation| EXEC[tool_execution<br/>exact saved run, no planner]
  SAFE -->|injection detected| END1([END])
  SAFE -->|normal| CTX[context_loader]
  CTX --> SUP[supervisor]
  SUP -->|simple_query| MEM[memory_conversation]
  SUP -->|autonomy disabled, default| INT[intent_planning]
  SUP -->|autonomy enabled| AP[autonomous_planner]
  INT -->|missing information| MEM
  INT -.->|shadow mode and tools/RAG needed| SH[shadow_planner<br/>store proposed plan only]
  SH -.-> DISC[tool_discovery]
  INT -->|tools or RAG needed| DISC
  INT -->|no tools| MEM
  AP --> DISC
  DISC --> RET[retrieval_context<br/>bounded rag_retrieve steps]
  RET -->|autonomous, tool steps pending| EXEC
  RET -->|autonomous, RAG only| VER[verifier]
  RET -->|legacy, tools selected| EXEC
  RET -->|legacy, no tools| MEM
  EXEC -->|autonomous| VER
  EXEC -->|legacy| MEM
  VER -->|replan, budget remains| REP[replanner]
  REP -->|new corrective steps| DISC
  VER -->|finish, fail or ask_user| MEM
  MEM --> END2([END])
```

### Confirmation pause and exact resume

State-changing tools are never executed without explicit human confirmation.
When an autonomous plan reaches one, the run pauses with its sanitized snapshot,
completed step results, remaining plan, and budget usage persisted. Approval
resumes the **exact saved run**; the planner is not re-invoked, the confirmation
token is valid once, and completion of the remaining saved steps is verified
and audited.

```mermaid
sequenceDiagram
  participant U as Institution user
  participant API as Assistant API
  participant G as LangGraph / tool execution
  participant D as Central dispatcher
  participant DB as PostgreSQL
  U->>API: State-changing request
  API->>G: Start run (autonomous)
  G->>G: Plan and validate every step
  G->>D: Execute read-only steps, reach state-changing step
  D-->>G: confirmation_required (pending action created)
  G->>DB: Persist run awaiting_confirmation, sanitized state, steps, audit
  API-->>U: requires_confirmation + run_id + plan_summary
  U->>API: Approve with confirmation_token
  API->>DB: Validate token owner, institution, status, expiry
  API->>G: Resume saved run (no planner re-run)
  G->>D: Execute approved step with _confirmation_id
  D->>DB: Mark pending action consumed atomically
  D-->>G: Tool result
  G->>G: Execute remaining saved steps, then verifier
  G->>DB: Persist final state, terminal status, audit
  API-->>U: Reply, citations, run_status
```

### Bounded autonomy limits

All limits come from server configuration (never from LLM output) and are
enforced both at plan validation time and during execution:

| Variable | Default | Enforcement |
|---|---|---|
| `INSTITUTION_AGENT_AUTONOMY_ENABLED` | `false` | Legacy pipeline remains active when false |
| `INSTITUTION_AGENT_SHADOW_MODE` | `false` | With autonomy off, stores proposed plan without executing it |
| `INSTITUTION_AGENT_MAX_STEPS` | `6` | Plan steps and executed steps per run |
| `INSTITUTION_AGENT_MAX_TOOL_CALLS` | `8` | Dispatcher calls including retries per run |
| `INSTITUTION_AGENT_MAX_REPLANS` | `3` | Verifier-triggered replans per run |
| `INSTITUTION_AGENT_MAX_RAG_CALLS` | `2` | RAG retrieval calls per run |
| `INSTITUTION_AGENT_MAX_LLM_CALLS` | `6` | Planner, critic, replanner, and final-reply LLM calls |
| `INSTITUTION_AGENT_PER_TOOL_RETRIES` | `1` | Extra attempts per tool step for retryable failures |
| `INSTITUTION_AGENT_RUN_TIMEOUT_SECONDS` | `90` | Wall-clock run timeout (60-120 seconds recommended) |

Repeated `(tool_name, normalized_arguments, observation_state)` signatures are
detected and stopped as loops; the replanner deduplicates repeated tools and
RAG queries and preserves completed steps. Missing required arguments become an
`ask_user` verification decision instead of an unsafe tool call.

Institutional LLM settings (`INSTITUTION_AI_ENABLED`, `INSTITUTION_AI_PROVIDER`,
`INSTITUTION_GROQ_*`, `INSTITUTION_GEMINI_*`) are documented in
`backend/.env.example` and `.env.render.example`. Agent autonomy settings are
listed above. The assistant never reads `COMMAND_LLM_*` credentials. Before
every planner, critic, replanner, or final-reply call, confirmation tokens,
internal confirmation ids, passwords, API keys, authorization headers, and
other secrets are redacted from prompts and context; provider failure falls
back to deterministic, grounded behavior.

### Run API and persistence

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/institution/assistant/messages` | Send a message or approve/reject a confirmation. Response includes `run_id`, `run_status`, `plan_summary`, citations, and existing assistant fields. |
| `GET /api/v1/institution/assistant/runs/{run_id}` | Inspect a run (plan, step statuses, counters, pending confirmation, verification, sanitized final answer). Owner or official/admin in the same institution only; others get 404. |
| `POST /api/v1/institution/assistant/runs/{run_id}/cancel` | Cancel a non-terminal run; linked pending confirmation is rejected and can no longer execute. Terminal runs cannot be cancelled again. |

Runs and ordered steps are stored in `institution_agent_runs` and
`institution_agent_steps` (migration `0042_institution_agent_runs`). Pending
state-changing confirmations continue to use
`institution_tool_pending_actions`. Run snapshots redact tokens and secrets.
Run lifecycle audit events are appended in the same transaction:
`AGENT_RUN_STARTED`, `AGENT_PLAN_CREATED`, `AGENT_STEP_STARTED`,
`AGENT_STEP_COMPLETED`, `AGENT_STEP_FAILED`, `AGENT_VERIFICATION_COMPLETED`,
`AGENT_REPLAN_TRIGGERED`, `AGENT_RUN_COMPLETED`, `AGENT_RUN_FAILED`,
`AGENT_RUN_CANCELLED`, alongside existing `TOOL_EXECUTED` and
`TOOL_CONFIRMATION_REJECTED`.

RAG is used only for explicit `rag_retrieve` steps (or legacy
`requires_rag=true` requests), is always filtered by the actor's tenant scope,
reranks retrieved chunks deterministically, records evidence and citations per
step, and verifies citation/evidence coverage. A verifier-requested refined
query is retried only within `INSTITUTION_AGENT_MAX_RAG_CALLS`; if no evidence
is available and the retrieval budget is exhausted, the run fails rather than
claiming unsupported policy facts.

Migrations must run **before** the new API version receives traffic. Locally,
from `backend`, run `python -m alembic upgrade head`. On Render, configure the
backend service's Pre-Deploy Command as `python -m alembic upgrade head` (with
the same production environment variables and database URL as the web service).
`/health/ready` checks the required assistant tables as well as basic database
connectivity, so a missing migration is reported as `schema_outdated` instead
of appearing healthy. Do not use `alembic stamp` to bypass unapplied schema
changes.

## OCR

Development/Compose defaults to `OCR_ENGINE=ocr_space` and `OCR_SPACE_ENGINE=3`, OCR.space's accuracy-focused engine for tables and forms. Its free tier has a smaller monthly allowance for Engine 3 than Engine 2; set `OCR_SPACE_ENGINE=2` if you need more monthly conversions. Create a free OCR.space API key and set `OCR_SPACE_API_KEY` in the ignored `backend/.env`; the key is sent only by the backend in an HTTPS header. OCR.space's free API currently limits each image to 1 MB, so rendered pages are recompressed before upload. Up to two pages are submitted separately per preview.

- Scans are sent to OCR.space for extraction. Only use it if your organization permits sending these documents to an external provider.
- OCR.space extracts text and parses likely fields but does not perform the generic FDR format screen; the UI displays “not checked.”
- To use Ollama instead, set `OCR_ENGINE=ollama_vision` and configure `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, and `OLLAMA_API_KEY`. With `OCR_FORMAT_CHECK=true`, Ollama also provides a bank-neutral, **advisory** FDR-like format screen.
- Offline EasyOCR/Tesseract modes extract fields but skip the visual format screen.
- No sample or dummy extraction is returned. If the key is missing, provider fails, or no text is recognized, preview clearly falls back to manual entry; the record stays **unverified**.

## Document storage (MinIO / Neon)

Local Compose uses MinIO. `S3_ENDPOINT` is the container-to-container address (`http://minio:9000`); `S3_PUBLIC_ENDPOINT` signs browser-readable links (`http://localhost:9000` locally). Set it to a browser-reachable URL in other deployments.

<details>
<summary><strong>Neon Object Storage setup</strong></summary>

1. In Neon, enable Object Storage for the target branch.
2. Create a **private** bucket.
3. Create a credential with `storage:read` and `storage:write`.
4. Set these **backend-only** variables in your host's secret configuration (e.g. Render), not in committed files:

```text
STORAGE_BACKEND=s3
S3_ENDPOINT=<branch S3 endpoint from Neon Storage connect details>
S3_REGION=<region from Neon Storage connect details>
S3_ACCESS_KEY=<Neon token_id / S3 access key ID>
S3_SECRET_KEY=<Neon s3_secret_access_key>
S3_BUCKET=<private bucket name>
S3_PUBLIC_ENDPOINT=
```

Leave `S3_PUBLIC_ENDPOINT` empty so short-lived signed links use the Neon endpoint. Endpoint and region are branch-specific. The app uses path-style requests, never creates public access, and checks (or creates) the bucket at startup. Neon Object Storage and PostgreSQL are separate services even within one project.
Docs: [Get started](https://neon.com/docs/storage/get-started) · [S3 compatibility](https://neon.com/docs/storage/s3-compatibility)

</details>

## Production bootstrap

Demo seeding is blocked outside dev/test. For a clean production database:

1. Set `APP_ENV=prod` and configure production `DATABASE_URL` in the host's
   environment.
2. Configure the Render Pre-Deploy Command as `python -m alembic upgrade head`;
   it must use the same `DATABASE_URL` as the API service and finish before
   traffic is routed to the new release.
3. Configure unique secrets, `COOKIE_SECURE=true`, `MFA_ENCRYPTION_KEY`,
   `FRONTEND_ORIGIN` and matching `CORS_ORIGINS` (behind HTTPS).
4. Create the first admin **once**, with `INITIAL_ADMIN_EMAIL` and
   `INITIAL_ADMIN_PASSWORD` set: `python -m scripts.create_admin`. Then
   **remove the password** from the environment.
   - *Alternative:* set `SUPER_ADMIN_SETUP_SECRET` and use `/super-admin/setup`.
     It closes permanently once an Admin/Super Admin exists, cannot create
     additional ones, and shares the same DB lock as the CLI. Remove the secret
     afterwards.
5. The bootstrap admin must change the initial password on first sign-in.

## No-Docker Windows demo

**Requires:** Python 3.11+, Node.js 20+. PostgreSQL/Redis are optional (SQLite + Celery eager mode supported).

```powershell
# backend terminal (after: python -m venv .venv; pip install -r requirements.txt)
$env:DATABASE_URL='sqlite+aiosqlite:///./fdrshield.db'
$env:STORAGE_BACKEND='local'
$env:STORAGE_LOCAL_PATH='./var/fdr-documents'
$env:CELERY_TASK_ALWAYS_EAGER='true'
$env:MOCK_BANK_URL='http://127.0.0.1:9100'
$env:SMTP_HOST='127.0.0.1'

python -m scripts.seed
uvicorn mock_bank_api.main:app --port 9100        # terminal 2
uvicorn app.main:app --reload --port 8000         # terminal 3 (keep env vars set)

cd frontend; npm install; npm run dev             # terminal 4
```

Notes:
- The Vite proxy defaults to `http://localhost:8000`; override with `VITE_API_PROXY_TARGET`.
- Eager mode runs the workflow **inline on upload** (the request waits). Don't run a Celery worker alongside it. Local development only.
- Still requires a working OCR provider (or manual entry) and document storage. The agent LLM stays on deterministic fallback until configured.
- Mailhog is optional; alerts are recorded even if SMTP is down.

## Testing & verification

```powershell
cd backend;  python -m pytest -q
cd ../frontend; npm install; npm test; npm run build
```

There is no frontend lint script configured.

**Load check** (read-only, authenticated; never prints credentials or mutates records):

```powershell
$env:LOAD_TEST_EMAIL='...'; $env:LOAD_TEST_PASSWORD='...'
python -m scripts.load_test_api   # defaults: 100 users x 5 rounds
```

Tune with `LOAD_TEST_USERS` / `LOAD_TEST_ROUNDS`; output is per-route p50/p95/p99 latency and errors.

Full coverage, failure-injection procedures, deployment/rollback steps, acceptance status and Phase 17 demo scope: [`docs/phase15-17-verification.md`](docs/phase15-17-verification.md).

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| API won't start | `JWT_SECRET` missing or shorter than 32 chars in `backend/.env` |
| Randomly logged out / cookies missing | Mixing `localhost` and `127.0.0.1`; use one consistently |
| Port 5432 conflict | Compose exposes Postgres on host `5434` by default; change via `POSTGRES_HOST_PORT` |
| Document links don't open in browser | `S3_PUBLIC_ENDPOINT` not browser-reachable |
| OCR preview errors | Check the selected provider's key/quota (`OCR_SPACE_API_KEY` by default); manual entry remains available and the record stays unverified |
| Command Center says "fallback" | Agent LLM disabled, unreachable, timed out or returned invalid output |
| Status screens empty after DB upgrade | Run `python -m scripts.backfill_workflows` |
| Invite / reset link not received | Check Mailhog at http://localhost:8025 |
| `/super-admin/setup` unavailable | Secret not set, or an Admin/Super Admin already exists |
| Inline workflow stuck locally | Don't run a Celery worker together with `CELERY_TASK_ALWAYS_EAGER=true` |

---

*Synthetic demo data is labeled as such and excluded from real aggregate and ML metrics.*
