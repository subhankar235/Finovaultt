<div align="center">

publish-fdr-shield
**AICTE security-deposit & Fixed Deposit Receipt (FDR) management, with workflow automation, OCR-assisted verification and a guard-railed natural-language Command Center.**
=======
# FDR Shield
 main

### Intelligent FDR Lifecycle Management for Institutional Compliance
**From FDR submission to verified closure.**

A role-based portal that digitizes the lifecycle of institutional security deposits and Fixed Deposit Receipts (FDRs) for AICTE: submission, document intelligence, discrepancy detection, official scrutiny, maturity monitoring, and renewal or release.

 publish-fdr-shield
![NidhiTrack public landing page](docs/screenshots/landing.png)

*Public landing page — `PublicLandingPage.jsx`, served at `/` before sign-in.*

---
=======
![Smart India Hackathon](https://img.shields.io/badge/Smart%20India%20Hackathon-SIH-0B3D91?style=flat-square)
![Category](https://img.shields.io/badge/GovTech%20%7C%20RegTech-1565C0?style=flat-square)
![Bank Verification](https://img.shields.io/badge/Bank%20Verification-Simulated-F9A825?style=flat-square)
![Status](https://img.shields.io/badge/Status-Prototype-455A64?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-2E7D32?style=flat-square)

[Live Demo](#demo-access) · [Walkthrough](#product-walkthrough) · [Architecture](#system-architecture) · [Quick Start](#quick-start) · [Roadmap](#roadmap)

</div>

> **Disclaimer.** FDR Shield is a hackathon project. It is **not** an official AICTE product and is **not** connected to AICTE systems or live banking infrastructure. Bank verification is performed by a **mock service** for demonstration.

<!--
  HERO IMAGE: replace this comment with a genuine screenshot of the dashboard or scrutiny workspace.
  Example:  <p align="center"><img src="docs/assets/fdr-shield-hero.png" alt="FDR Shield dashboard" width="900"></p>
  Do not add the line until the file exists.
-->

---

## Contents

1. [Demo Access](#demo-access)
2. [The Problem](#the-problem)
3. [Our Approach](#our-approach)
4. [Key Capabilities](#key-capabilities)
5. [Product Walkthrough](#product-walkthrough)
6. [How the Workflow Works](#how-the-workflow-works)
7. [System Architecture](#system-architecture)
8. [Technology Stack](#technology-stack)
9. [User Roles and Permissions](#user-roles-and-permissions)
10. [Quick Start](#quick-start)
11. [Implementation Status](#implementation-status)
12. [Security and Data Integrity](#security-and-data-integrity)
13. [Repository Structure](#repository-structure)
14. [Roadmap](#roadmap)
15. [Known Limitations](#known-limitations)
16. [Contributing](#contributing)
17. [License](#license)
18. [Team and Acknowledgments](#team-and-acknowledgments)

---

## Demo Access

| Resource | Link |
|---|---|
| Live application | `TODO: add URL, or state "runs locally; see Quick Start"` |
| API documentation | `TODO: add URL if exposed (e.g. /docs)` |
| Demo video | `TODO: add link` |
| Presentation | `TODO: add link` |

**Demo accounts:** list only intentionally seeded demo accounts here, with their role and limitations. Never publish real credentials.

---

## The Problem

Managing institutional security deposits held as FDRs involves several recurring administrative challenges. This project is built around them. They are framed as a design context, not as verified findings about any specific institution.

| Operational Challenge | FDR Shield Capability |
|---|---|
| Scattered FDR records | Centralized FDR registry |
| Manual comparison of documents with declared details | OCR-assisted discrepancy detection |
| Unclear case progress | Lifecycle status and scrutiny queue |
| Maturity follow-up complexity | Deadline monitoring and alerts |
| Limited decision traceability | Audit records and approval history |
| Repetitive institution-official coordination | Structured clarification and request workflows |

> Keep only the rows the codebase actually supports.

## Our Approach

FDR Shield treats FDR handling as an **integrated workflow** rather than a document upload portal:
 main

- **Structured submission** of declared FDR details with supporting documents.
- **Document intelligence:** OCR extraction compared against declared values, with evidence for every mismatch.
- **Human-led decisions:** automation recommends and routes; authorized officials approve or reject.
- **Lifecycle tracking** from submission through maturity, renewal, and release.
- **Auditable history** of consequential actions.

OCR output supports review but does not prove document authenticity.

---

## Key Capabilities

### Document Intelligence
Uploaded FDR documents are processed by OCR, normalized, and compared with institution-declared values (FDR number, bank, amount, dates, branch, where supported). Missing or unreadable fields are flagged for manual review. *Status: see [Implementation Status](#implementation-status).*

### Official Scrutiny Workspace
Authorized AICTE Officials review submissions, inspect discrepancy evidence, and record approval or rejection decisions.

### FDR Lifecycle Management
Cases move through defined states, from submission and scrutiny to active monitoring, renewal, and release or closure.

### Maturity Monitoring
Maturity and expiry dates are tracked with configurable deadline alerts. Document which stages are implemented before publishing.

### Mock Bank Verification
A bank verification adapter calls a **simulated** bank service. It demonstrates the integration pattern and does not verify against any real bank.

### Role-Based Access and Account Approval
Institutions, AICTE Officials, and Super Admins have distinct permissions. New accounts stay pending until approved. Authorization is enforced by the backend, not only by hidden frontend routes.

 publish-fdr-shield
# 2. Build and start
docker compose up --build -d
=======
---
 main

## Product Walkthrough

 publish-fdr-shield
> Use **one host consistently** (`localhost` *or* `127.0.0.1`, never both) so cookies stay in the same scope.
=======
> No screenshots are referenced yet, because none were available to verify. Capture genuine screens from the running app, place them under `docs/assets/`, and replace each placeholder with an image link.
 main

| # | Screen | Suggested file | What to highlight |
|---|---|---|---|
| 1 | Dashboard and FDR overview | `docs/assets/dashboard-overview.png` | Lifecycle states at a glance |
| 2 | Institution FDR submission | `docs/assets/fdr-submission.png` | Declared details and document upload |
| 3 | Document discrepancy analysis | `docs/assets/document-discrepancy.png` | Declared vs extracted values |
| 4 | Official scrutiny and approval | `docs/assets/scrutiny-workspace.png` | Evidence and decision controls |
| 5 | Maturity and renewal tracking | `docs/assets/maturity-monitoring.png` | Upcoming deadlines |
| 6 | Administrative account approval | `docs/assets/admin-approvals.png` | Pending registrations |

---

## How the Workflow Works

 publish-fdr-shield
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
=======
The lifecycle below uses **proposed state names**. Align them with the enum values in the code.

```mermaid
stateDiagram-v2
    [*] --> Submitted: Institution submits FDR
    Submitted --> Processing: Documents uploaded
    Processing --> DiscrepancyFlagged: Mismatch found
    Processing --> PendingScrutiny: No mismatch
    DiscrepancyFlagged --> PendingScrutiny: Evidence attached
    DiscrepancyFlagged --> ClarificationRequired: Missing or unreadable fields
    ClarificationRequired --> Processing: Institution re-uploads
    PendingScrutiny --> Approved: Official approves
    PendingScrutiny --> Rejected: Official rejects
    Approved --> Active: FDR under monitoring
    Active --> RenewalDue: Maturity window reached
    RenewalDue --> Active: Renewal approved
    RenewalDue --> ReleaseRequested: Refund or release requested
    ReleaseRequested --> Released: Official approves
    ReleaseRequested --> Active: Request rejected
    Released --> [*]
    Rejected --> [*]
```
 main

---

## System Architecture

**Legend:** solid = implemented (verify) · yellow dashed = simulated · grey dotted = planned. Items marked `VERIFY` must be confirmed against the code.

### Diagram 1: System Architecture

```mermaid
flowchart TB
    subgraph CLIENT["CLIENT / ACCESS LAYER"]
        direction LR
        INST["Institution / College<br/>Registers, submits FDRs"]
        OFF["AICTE Official<br/>Scrutiny and review"]
        SADM["Super Admin<br/>Highest authority"]
        BROWSER["Web Browser<br/>HTTPS only"]
    end

    subgraph FE["FRONTEND LAYER  -  framework: VERIFY"]
        direction LR
        FE_AUTH["Auth and Registration<br/>Login, pending-approval state"]
        FE_INST["Institution Dashboard<br/>FDR Submission and Tracking<br/>Document Upload"]
        FE_OFF["Scrutiny Queue<br/>FDR Review Workspace"]
        FE_ADM["Admin User Management<br/>Account Approvals"]
        FE_COM["Maturity Calendar<br/>Renewal and Refund<br/>Notifications, Audit History"]
    end

    subgraph BE["BACKEND LAYER  -  Python REST API (FastAPI assumed: VERIFY)"]
        direction TB
        GW["API Entry Point<br/>Validation, CORS, error handling"]
        MW["Auth Middleware<br/>Token validation"]
        RBAC["RBAC and Account-Status Guard<br/>Server-side enforcement<br/>role + approved status"]
        subgraph ROUTERS["Routers / Service Modules  -  confirm against repo"]
            direction LR
            R_ACC["Accounts<br/>Institution and Official"]
            R_FDR["FDR Lifecycle<br/>Submission, status"]
            R_DOC["Documents<br/>Upload, retrieval"]
            R_SCR["Scrutiny and Approval<br/>Decisions"]
            R_REN["Renewal and Refund<br/>Requests"]
            R_NOT["Notifications"]
            R_AUD["Audit Log"]
            R_ADM["Admin Operations"]
        end
    end

    subgraph AI["PROCESSING AND AUTOMATION LAYER  -  deterministic unless stated"]
        direction LR
        OCRSVC["Document Intelligence<br/>OCR + field normalization<br/>OCR engine: VERIFY"]
        DISC["Discrepancy Detection Engine<br/>Rule-based comparison<br/>declared vs extracted"]
        BANKAD["Bank Verification Adapter<br/>Replaceable interface"]
        POLICY["Approval and Policy Engine<br/>Workflow transitions<br/>human approval required"]
        MAT["Maturity Monitoring Engine<br/>Deadline calculation, alerts<br/>scheduler: VERIFY"]
        ORCH["FDR Case Orchestrator<br/>State tracking, routing,<br/>overdue escalation"]
    end

    subgraph INFRA["DATA AND INFRASTRUCTURE LAYER"]
        direction LR
        PG[("PostgreSQL<br/>Users, institutions, FDRs,<br/>states, approvals,<br/>discrepancies, notifications")]
        ORM["SQLAlchemy ORM<br/>+ migrations: VERIFY"]
        STORE[("Document Storage<br/>Uploaded FDR files<br/>type: VERIFY")]
        AUDITDB[("Audit Events<br/>Append-only records")]
        JOBS["Scheduled Jobs<br/>Maturity scans<br/>mechanism: VERIFY"]
        LOGS["Application Logs"]
    end

    subgraph EXT["EXTERNAL SERVICES LAYER"]
        direction LR
        MOCKBANK["MOCK Bank Verification API<br/>SIMULATED - not a live bank"]
        NOTIFEXT["Email / SMS Provider<br/>PLANNED unless verified"]
        REALBANK["Real Bank / Government Adapters<br/>PLANNED - requires authorization"]
    end

    INST --> BROWSER
    OFF --> BROWSER
    SADM --> BROWSER
    BROWSER -->|"HTTPS"| FE_AUTH
    BROWSER -->|"HTTPS"| FE_INST
    BROWSER -->|"HTTPS"| FE_OFF
    BROWSER -->|"HTTPS"| FE_ADM
    BROWSER -->|"HTTPS"| FE_COM

    FE_AUTH -->|"REST / JSON"| GW
    FE_INST -->|"REST / JSON, multipart upload"| GW
    FE_OFF -->|"REST / JSON"| GW
    FE_ADM -->|"REST / JSON"| GW
    FE_COM -->|"REST / JSON"| GW

    GW --> MW --> RBAC --> ROUTERS

    R_DOC -->|"enqueue / invoke"| OCRSVC
    OCRSVC -->|"extracted fields"| DISC
    DISC -->|"discrepancy report"| ORCH
    R_FDR -->|"verification request"| BANKAD
    BANKAD -->|"HTTP"| MOCKBANK
    MOCKBANK -->|"mock result"| BANKAD
    BANKAD -->|"verification result"| ORCH
    ORCH -->|"route for scrutiny"| POLICY
    R_SCR -->|"decision request"| POLICY
    POLICY -->|"state transition"| R_FDR
    JOBS -->|"periodic trigger"| MAT
    MAT -->|"alerts, follow-ups"| R_NOT
    R_NOT -.->|"planned"| NOTIFEXT
    BANKAD -.->|"future swap"| REALBANK

    ROUTERS --> ORM --> PG
    R_DOC -->|"file write / read"| STORE
    R_AUD --> AUDITDB
    POLICY -->|"decision + evidence"| AUDITDB
    ORCH -->|"action + outcome"| AUDITDB
    GW --> LOGS

    classDef client fill:#E3F2FD,stroke:#1565C0,color:#0D2B52
    classDef frontend fill:#E8F5E9,stroke:#2E7D32,color:#123315
    classDef backend fill:#FFF3E0,stroke:#EF6C00,color:#4A2800
    classDef engine fill:#F3E5F5,stroke:#7B1FA2,color:#2E0B3A
    classDef data fill:#ECEFF1,stroke:#455A64,color:#17242B
    classDef sim fill:#FFF9C4,stroke:#F9A825,stroke-dasharray:5 3,color:#4A3B00
    classDef plan fill:#FAFAFA,stroke:#9E9E9E,stroke-dasharray:2 4,color:#555555

    class INST,OFF,SADM,BROWSER client
    class FE_AUTH,FE_INST,FE_OFF,FE_ADM,FE_COM frontend
    class GW,MW,RBAC,R_ACC,R_FDR,R_DOC,R_SCR,R_REN,R_NOT,R_AUD,R_ADM backend
    class OCRSVC,DISC,BANKAD,POLICY,MAT engine
    class ORCH plan
    class PG,ORM,STORE,AUDITDB,JOBS,LOGS data
    class MOCKBANK sim
    class NOTIFEXT,REALBANK plan
```

### Diagram 2: Service Communication and Data Flow

Solid arrows are **synchronous**. Dotted arrows are **asynchronous or scheduled**.

```mermaid
flowchart LR
    UI["Web Client<br/>Institution / Official / Admin"]

    subgraph API["BACKEND API"]
        direction TB
        AUTH["1. Authenticate<br/>token validation"]
        RBAC["2. Authorize<br/>role + approved status"]
        FDRSVC["FDR Service<br/>submit, status, renewal, refund"]
        DOCSVC["Document Service<br/>validate and store upload"]
        SCRUT["Scrutiny Service<br/>review queue and decisions"]
        POLICY["Approval and Policy Engine<br/>transition rules"]
        NOTIF["Notification Service"]
        AUDIT["Audit Logger"]
    end

    subgraph PROC["PROCESSING  -  async, mechanism VERIFY"]
        direction TB
        OCR["OCR and Field Extraction"]
        DISC["Discrepancy Engine<br/>rule-based"]
        BANKAD["Bank Verification Adapter"]
        ORCH["Case Orchestrator<br/>PLANNED"]
        MAT["Maturity Monitor"]
    end

    subgraph DATA["DATA"]
        direction TB
        PG[("PostgreSQL")]
        STORE[("Document Storage")]
    end

    SCHED["Scheduler<br/>daily maturity scan<br/>VERIFY"]
    MOCK["MOCK Bank API<br/>SIMULATED"]
    MAIL["Email / SMS<br/>PLANNED"]

    UI -->|"HTTPS REST + token"| AUTH
    AUTH -->|"valid"| RBAC
    AUTH -.->|"401 invalid"| UI
    RBAC -.->|"403 forbidden"| UI
    RBAC -->|"allowed"| FDRSVC
    RBAC -->|"allowed"| DOCSVC
    RBAC -->|"allowed"| SCRUT

    FDRSVC -->|"SQL via ORM"| PG
    DOCSVC -->|"file write"| STORE
    DOCSVC -->|"metadata SQL"| PG
    DOCSVC -.->|"async: OCR job"| OCR
    OCR -->|"read file"| STORE
    OCR -.->|"extracted fields"| DISC
    DISC -->|"declared FDR data SQL"| PG
    DISC -->|"store discrepancy report"| PG
    FDRSVC -->|"HTTP verify request"| BANKAD
    BANKAD -->|"HTTP"| MOCK
    MOCK -->|"mock response"| BANKAD
    DISC -.->|"report ready"| ORCH
    BANKAD -.->|"result"| ORCH
    ORCH -->|"state: PENDING_SCRUTINY"| POLICY

    SCRUT -->|"official decision"| POLICY
    POLICY -->|"validated transition"| PG
    POLICY -->|"decision + evidence"| AUDIT
    ORCH -->|"action + outcome"| AUDIT
    AUDIT -->|"append event"| PG

    SCHED -.->|"cron trigger"| MAT
    MAT -->|"read maturity dates"| PG
    MAT -.->|"alerts"| NOTIF
    NOTIF -->|"in-app notification"| PG
    NOTIF -.->|"planned"| MAIL

    classDef sync fill:#FFF3E0,stroke:#EF6C00,color:#4A2800
    classDef async fill:#F3E5F5,stroke:#7B1FA2,color:#2E0B3A
    classDef data fill:#ECEFF1,stroke:#455A64,color:#17242B
    classDef sim fill:#FFF9C4,stroke:#F9A825,stroke-dasharray:5 3,color:#4A3B00
    classDef plan fill:#FAFAFA,stroke:#9E9E9E,stroke-dasharray:2 4,color:#555555
    classDef client fill:#E3F2FD,stroke:#1565C0,color:#0D2B52

    class UI client
    class AUTH,RBAC,FDRSVC,DOCSVC,SCRUT,POLICY,NOTIF,AUDIT sync
    class OCR,DISC,BANKAD,MAT async
    class PG,STORE data
    class MOCK sim
    class ORCH,MAIL,SCHED plan
```

### Diagram 3: FDR Case Lifecycle

See the state diagram under [How the Workflow Works](#how-the-workflow-works).

 publish-fdr-shield
A natural-language interface available in all three portals. Users can phrase FDR requests in their own words, and the LLM can compose up to five registered tools into one proposed plan. The LLM **interprets**; the server **decides**.
=======
---
 main

## Technology Stack

 publish-fdr-shield
1. The LLM maps varied wording to a typed, allowlisted intent (JSON is requested in the prompt and strictly validated server-side).
2. The server validates every proposed tool and argument, enforces role and institution scope, resolves case references, previews effects, and shows the complete plan.
3. Mutating operations require confirmation; results persist in `command_executions`. Pending work is never shown as complete.
4. For read-only FDR questions, the server queries PostgreSQL first and gives only the bounded result to the LLM to phrase the answer (up to 200 maturity matches per query; larger totals are counted and flagged as capped).
5. If an LLM provider is missing, slow or returns invalid output, the next configured provider is tried; if all fail, the UI labels a deterministic, database-grounded **fallback**.
=======
 main

| Layer | Technology | Responsibility |
|---|---|---|
| Frontend | `VERIFY` | User interface for all three roles |
| Backend | Python REST API (`VERIFY`: FastAPI) | API, business rules, authorization |
| Database | PostgreSQL | Users, FDRs, workflow states, approvals, audit events |
| ORM | SQLAlchemy (`VERIFY`: migrations tool) | Data access |
| Document processing | `VERIFY` (OCR engine) | Field extraction |
| Verification | Mock bank service | **Simulated** verification |
| Background processing | `VERIFY` (scheduler or task system) | Maturity scans, OCR jobs |
| Deployment | `VERIFY` | Hosting |

## User Roles and Permissions

| Role | Registration | Capabilities |
|---|---|---|
| **Institution / College** | Public registration; pending until approved by an AICTE Official or Super Admin | Submit FDRs, upload documents, track status, request renewal or release |
| **AICTE Official** | Pending until approved by Super Admin | Scrutinize applications and FDRs, approve or reject per permissions |
| **Super Admin** | Provisioned | Highest authority; approves or rejects Official and Institution accounts |

Only approved users can access protected functionality. The backend enforces this on every protected API.

---

## Quick Start

 publish-fdr-shield
```text
COMMAND_LLM_ENABLED=true
COMMAND_LLM_PROVIDER_TIMEOUT=15
COMMAND_LLM_GROQ_API_KEY=<your Groq key>
COMMAND_LLM_GEMINI_API_KEY=<your Gemini key>
COMMAND_LLM_OPENROUTER_API_KEY=<your OpenRouter key>
```

Provider URLs and default models are listed in `backend/.env.example`; override model names if provider availability changes. Put keys only in backend environment secrets. Ollama settings are OCR-only and are not read by the Command Center.

Conversations are persisted per user; follow-up context is bounded and used only for reference resolution, while case facts are always re-read through scoped tools. Run `python -m alembic upgrade head` on existing deployments to add the conversation identifier column.
=======
> Commands below are **unverified templates**. Replace each with the repository's actual command and remove this note once tested.

### Prerequisites
 main

- Node.js `VERIFY version`
- Python `VERIFY version`
- PostgreSQL `VERIFY version`

 publish-fdr-shield
Development/Compose defaults to `OCR_ENGINE=ocr_space` and `OCR_SPACE_ENGINE=3`, OCR.space's accuracy-focused engine for tables and forms. Its free tier has a smaller monthly allowance for Engine 3 than Engine 2; set `OCR_SPACE_ENGINE=2` if you need more monthly conversions. Create a free OCR.space API key and set `OCR_SPACE_API_KEY` in the ignored `backend/.env`; the key is sent only by the backend in an HTTPS header. OCR.space's free API currently limits each image to 1 MB, so rendered pages are recompressed before upload. Up to two pages are submitted separately per preview.

- Scans are sent to OCR.space for extraction. Only use it if your organization permits sending these documents to an external provider.
- OCR.space extracts text and parses likely fields but does not perform the generic FDR format screen; the UI displays “not checked.”
- To use Ollama instead, set `OCR_ENGINE=ollama_vision` and configure `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, and `OLLAMA_API_KEY`. With `OCR_FORMAT_CHECK=true`, Ollama also provides a bank-neutral, **advisory** FDR-like format screen.
- Offline EasyOCR/Tesseract modes extract fields but skip the visual format screen.
- No sample or dummy extraction is returned. If the key is missing, provider fails, or no text is recognized, preview clearly falls back to manual entry; the record stays **unverified**.
=======
### 1. Clone

```bash
git clone https://github.com/<owner>/<repo>.git
cd <repo>
```
 main

### 2. Configure environment

```bash
cp .env.example .env
```

Document each required variable by name only (database URL, token secret, storage path, mock bank URL). Never commit real values.

### 3. Backend

```bash
cd backend
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
# VERIFY: migration command
# VERIFY: start command
```

### 4. Mock bank service

```bash
# VERIFY: start command, or note that it runs inside the backend
```

### 5. Frontend

```bash
cd frontend
npm install
npm run dev   # VERIFY script name
```

---

 publish-fdr-shield
**Requires:** Python 3.11+, Node.js 20+. PostgreSQL/Redis are optional (SQLite + Celery eager mode supported).
=======
## Implementation Status
 main

Statuses are provisional until checked against the code.

| Capability | Status | Notes |
|---|---|---|
| Registration, login, account approval | Implemented | Verify pending-state enforcement |
| Role-based access (backend) | Implemented | Verify on every router |
| FDR submission and document upload | Implemented | Verify file validation |
| OCR extraction | Partial | Identify engine and supported formats |
| Discrepancy detection | Partial | List fields actually compared |
| Bank verification | Simulated | Mock service only |
| Scrutiny and approval | Implemented | |
| Maturity alerts | Partial | State which deadline stages exist |
| Renewal and refund requests | Partial | |
| Notifications | Partial | In-app only unless verified |
| Audit trail | Partial | Verify coverage |
| Automated case orchestration | Planned | Proposed extension |
| Email / SMS provider | Planned | |
| Real bank or AICTE integration | Planned | Requires authorization |

OCR, discrepancy detection, and policy checks are conventional, rule-based components. No LLM agents are used.

## Security and Data Integrity

Document only controls confirmed in the code. Intended design:

- HTTPS between clients and API; restricted CORS.
- Token validation and account-status checks on protected endpoints.
- Backend RBAC; frontend route guards are UX only.
- Object-level access: institutions see only their own FDRs and documents.
- Upload validation (type, size, safe file names).
- Append-only audit events for consequential actions.
- Secrets in environment variables, never committed.
- OCR values are **extracted text, not verified bank data**.

This project has not been penetration-tested and makes no claim of encryption at rest or regulatory certification.

## Repository Structure

```text
<repo>/
├── frontend/     # VERIFY: web client
├── backend/      # VERIFY: REST API, models, services
├── mock-bank/    # VERIFY: simulated bank service
├── docs/         # Architecture notes and screenshots
└── README.md
```

 publish-fdr-shield
Notes:
- The Vite proxy defaults to `http://localhost:8000`; override with `VITE_API_PROXY_TARGET`.
- Eager mode runs the workflow **inline on upload** (the request waits). Don't run a Celery worker alongside it. Local development only.
- Still requires a working OCR provider (or manual entry) and document storage. The agent LLM stays on deterministic fallback until configured.
- Mailhog is optional; alerts are recorded even if SMTP is down.

## Testing & verification
=======
Replace with the actual tree.

## Roadmap

- [ ] Persisted case orchestrator with transition history and overdue escalation
- [ ] Background workers for OCR
- [ ] Bank adapter interface (`MockBankClient` now, authorized real client later)
- [ ] OCR confidence scoring with manual-review routing
- [ ] Configurable maturity alert stages
- [ ] Email / SMS notifications
- [ ] Tamper-evident audit log
- [ ] Docker Compose deployment
- [ ] Automated authorization and IDOR tests
- [ ] Accessibility review
 main

## Known Limitations

- Bank verification is simulated.
- No connection to AICTE systems.
- OCR accuracy depends on document quality and is not an authenticity check.
- `TODO: add limitations found during repository audit`

## Contributing

Issues and pull requests are welcome. Please open an issue to discuss significant changes first.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 `<Your Name or Team Name>`.

## Team and Acknowledgments

| Name | Role |
|---|---|
 publish-fdr-shield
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
=======
| `TODO` | `TODO` |
 main

Smart India Hackathon `<year>` · Problem Statement `<ID>`
