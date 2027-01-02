# NidhiTrack: Module Guide (for Codex / Claude Code)

This guide describes the implemented project structure and module contracts. Treat the repository code and `01_HLD_LLD.md` as the sources of truth; do not assume listed future ideas are implemented unless the code and tests confirm them.

## 0. Conventions
- Backend is async SQLAlchemy 2.0 + FastAPI. Services take `session: AsyncSession` first.
- Routers: validate and authorize only, then call a service. Services: logic + audit. No DB calls in routers.
- Statuses/roles/badges come from `app/core/enums.py`; never hard-code strings elsewhere.
- Add missing imports when implementing (stubs list only the main ones; Pydantic types like `FDRCreate` live in `app/schemas/`).
- The frontend only talks to the backend through `src/api/*`; components use hooks, hooks use api.

## 1. Folder map

```
fdr-shield/
ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ 01_HLD_LLD.md / 02_MODULE_GUIDE.md / README.md
ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ docker-compose.yml, Makefile, .gitignore
ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ backend/
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ app/
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ main.py                 app factory, routers, startup
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ core/                   config, database, security, deps, middleware, exceptions, enums
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ models/                 SQLAlchemy tables
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ schemas/                Pydantic DTOs
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ api/v1/                 HTTP routers
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ services/               business logic
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ integrations/           storage, email, telegram, whatsapp mock, digilocker mock, OCR engines
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬ÂÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ workers/                Celery app + tasks
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ mock_bank_api/              separate DEMO CBS FastAPI service
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬Å¡   ÃƒÂ¢Ã¢â‚¬ÂÃ…â€œÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ migrations/ scripts/ tests/
ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬ÂÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ frontend/
    ÃƒÂ¢Ã¢â‚¬ÂÃ¢â‚¬ÂÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ÃƒÂ¢Ã¢â‚¬ÂÃ¢â€šÂ¬ src/ api/ store/ hooks/ utils/ routes/ components/{layout,common,charts,fdr,refund} pages/{auth,institution,bureau,admin}
```

## 2. Backend, file by file

### core/
| File | Build |
|---|---|
| `config.py` | `Settings` from env; `get_settings()` cached |
| `database.py` | async engine, `Base`, `get_session` dependency |
| `security.py` | Argon2id + legacy bcrypt verification, JWT, CSRF, encrypted TOTP helpers |
| `deps.py` | Cookie-backed `get_current_user`, `require_roles`, pagination, client IP |
| `middleware.py` | request id + request logging |
| `exceptions.py` | domain errors -> JSON responses |
| `enums.py` | Role, FDRStatus, TrustBadge, AlertStage (already complete) |

### models/ (already real SQLAlchemy columns; add relationships/indexes as needed)
`user`, `institution`, `fdr`, `document`, `discrepancy`, `audit_log`, `notification`, `refund_request`, plus refresh token, one-time token and login-attempt records for manual authentication.

Phase 1 adds `workflow_instance`, `workflow_node_execution`, `workflow_event`, `workflow_checkpoint`, `outbox_event`, `verification_run`, `approval_record`, `exception_item`, `correction_request`, automation rule/version, command execution and notification delivery-attempt records. `fdrs.status` remains the compatibility field; lifecycle and verification provenance are separate. The workflow tables are persistence groundwork and do not yet provide an executor, replay API or workflow UI.

### schemas/
One file per domain; fill Pydantic fields listed in each `# TODO`. Use `model_config = ConfigDict(from_attributes=True)` for `*Out` types.

### api/v1/ (routers)
| Router | Calls | Notes |
|---|---|---|
| `auth.py` | `security`, user lookup | MFA is two-step: temp token then full token |
| `institutions.py` | `institution_service` | institution role only sees its own |
| `fdrs.py` | `fdr_service`, `document_service`, `workers.tasks_verification` | `submit_fdr` enqueues OCR task |
| `documents.py` | `document_service` | |
| `verification.py` | `fraud_service`, `trust_score_service`, worker task | report = ocr + bank + discrepancies |
| `notifications.py` | `notification_service`, `tasks_maturity.send_alert_task` | `/test` for demo |
| `refunds.py` | `refund_service` | |
| `dashboard.py` | `dashboard_service` | Redis cache |
| `audit.py` | `audit_service.query_logs` | read-only |
| `router.py` | all above | mounts at `/api/v1` |

### services/ (business logic)
| Service | Responsibility | Depends on |
|---|---|---|
| `fdr_service` | create, list, `ALLOWED_TRANSITIONS`, renewal | `audit_service` |
| `document_service` | validate + store uploads, presign | `storage_client` |
| `ocr_service` | PDF/image scan -> validated `OcrResult` | `integrations/ocr/base.py`, `get_engine()` |
| `fraud_service` | compare declared/OCR/bank -> discrepancies | `rapidfuzz` |
| `bank_verification_service` | call mock bank | `httpx`, `mock_bank_api` |
| `trust_score_service` | badge + status from discrepancies/bank | `fraud_service` output |
| `notification_service` | stages, templates, dispatch, escalate | `email_client`, `telegram_client`, `whatsapp_mock` |
| `refund_service` | eligibility + decision | `fdr_service`, `audit_service` |
| `dashboard_service` | aggregates + Redis cache | |
| `institution_service` | CRUD/search | |
| `audit_service` | append-only `record`, `query_logs` | |

### integrations/
`storage_client` (boto3/MinIO or local folder), `email_client` (aiosmtplib), `telegram_client` (httpx), `whatsapp_mock`, `digilocker_mock`, `ocr/base.py`, `ocr/ocr_space_engine.py` (configured default; free-tier API key kept backend-only), optional `ocr/ollama_vision_engine.py`, optional `ocr/easyocr_engine.py` and `ocr/tesseract_engine.py`, `ocr/cnn_engine.py` (future adapter), `templates/maturity_alert.html`.

OCR uses the unchanged `FdrExtractor` method signature: `async extract(pages: list[bytes]) -> dict`, returning seven nullable fields including `branch`; `extract_fdr_fields` and `get_engine` retain their signatures. PDFs first use the open-source `pypdf` text layer on at most two pages and parse supported labeled values; if text is absent or incomplete, the configured visual OCR adapter is used and embedded-text values take precedence field-by-field. The configured `ocr_space` adapter posts page images to OCR.space over HTTPS, sends `OCR_SPACE_API_KEY` only in the request header, defaults to accuracy-focused Engine 3 (Engine 2 is configurable for the larger free monthly allowance), and recompresses pages for the free tier's 1 MB per-image limit. OCR.space does text extraction only and reports format screening as `not_checked`. Parsed text handling supports labeled values and Markdown table rows; fields not found with sufficient textual evidence remain null for manual review. `ollama_vision` remains an optional engine and may additionally return `document_format` (`fdr_like`, `not_fdr_like`, or `uncertain`) and a short reason. This appearance-based screen is never bank verification or proof of authenticity. Exact hashes from `negative_samples/` short-circuit known synthetic negative fixtures; `OCR_REFERENCE_DIR` resolves that fixture directory relative to the backend root. Bare Settings default to `OCR_ENGINE=disabled`; the checked-in development/Compose environment selects `ocr_space`. For offline OCR, install `requirements-ml.txt`; those adapters extract fields but report format screening as not checked. Future CNN adapters plug into the same engine interface. OCR errors preserve an unverified record and allow manual review.

### workers/
| File | Build |
|---|---|
| `celery_app.py` | Celery + beat schedule (`scan_maturities` daily 02:00) |
| `tasks_verification.py` | `run_verification_pipeline(fdr_id)`: OCR -> bank -> fraud -> badge -> audit |
| `tasks_maturity.py` | `scan_maturities()` and `send_alert_task()` |
Celery tasks are sync entry points: wrap async service calls with `asyncio.run(...)`.

### workflow state foundation
`services/workflow_state_service.py` maintains the lifecycle/status projection, creates workflow instances for new cases and appends status events/outbox intents. `services/outbox_service.py` dispatches due jobs and notification intents; a sent wake records broker acceptance, not worker execution. Workflow tasks route explicitly to the isolated `workflows` queue, commands to `commands`, email delivery to `emails`, and periodic dispatch/recovery/schedule work to `maintenance`, all with distinct direct-exchange routing keys. Workflow definition `fdr-case-v2` persists context, retrieval, extraction, validation, discrepancy detection, demo-bank verification, policy evaluation, result persistence, and final routing as individual node attempts/outputs/checkpoints/audit events. A workflow task continues through all runnable nodes in one invocation, avoiding a broker round trip per node. In-flight `fdr-case-v1` workflows retain their persisted compatibility graph. Before OCR, workers validate the stored document's supported MIME/signature and compare its bytes to the upload SHA-256 when present. Celery recovery re-arms stale sent/dead wakes for all active states and recovers expired worker leases. The FastAPI web process also runs a bounded in-process recovery loop by default; it invokes the same lease-protected `_process_workflow` path when an active workflow is idle, including when a worker/Beat is missing. `INPROCESS_WORKFLOW_RECOVERY_ENABLED`, interval, grace, and concurrency settings tune this fallback. Workflow submissions and manual resume requests best-effort nudge outbox dispatch after committing; periodic Beat dispatch remains the durable fallback. Redis connection strings must never be included in logs because they can contain credentials. `scripts/backfill_workflows.py` idempotently imports legacy state, document versions, verification snapshots and auditable human decisions. Imported executions are marked `not_started`; historical node attempts cannot be reconstructed.

`services/fdr_verification_engine.py` provides eight internal domain operations reused by the persisted workflow: `get_fdr_context`, `retrieve_fdr_document`, `extract_fdr_document_data`, `validate_fdr_data`, `detect_fdr_discrepancies`, `verify_fdr_with_bank`, `evaluate_fdr_verification`, and `save_fdr_verification_result`. These are service interfaces, not eight additional LLM-callable tools. The current public mutation remains the authorized/confirmed `recheck_document` capability; it invokes the workflow. The evaluator never grants official approval and the only connected bank adapter remains the demo gateway.

Verification review keeps unresolved observations separate from resolved history in the API/UI. `fraud_service.persist_discrepancies` replaces unresolved rows on each pass and deduplicates a declared/extracted mismatch that appears in both comparison and validation, preferring the rule-attributed row while keeping distinct rule findings (such as a registry duplicate) separate. Validation compares the existing extraction result's holder value (`holder` with legacy `holder_name` support). Resolving a discrepancy with a reviewer remark updates the audit log and recomputes the badge via `trust_score_service.apply_badge`; `MISMATCH` moves to `UNDER_SCRUTINY` only after the last unresolved high-severity finding is resolved and no automatic approval occurs. If the configured demo bank gateway is unreachable, `bank_verification_service` uses the existing local seeded fixtures with case/whitespace-normalized FDR reference matching and reports the demo-only disclaimer. No OCR engine or bank gateway replacement is involved.

The versioned rule key `fdr_validation` in Admin → Rules is consumed by deterministic validation. Supported policy keys are `required_declared` (a subset of declared fields), `minimum_amount`, `maximum_amount`, `reject_past_maturity`, and `supported_demo_banks` (subset of configured demo adapters). Invalid active versions fail closed; validation evidence records the applied immutable version in `ValidationResult.rule_version`. If no version is configured, the built-in deterministic defaults remain active. Natural-language or explicit bulk rechecks accept up to 100 records per confirmed command; each selected FDR gets an independent durable workflow/result reference. Worker queue concurrency bounds parallel work and savepoint rollback preserves all-or-nothing enqueue semantics.

`api/v1/workflows.py` exposes case/node/event/checkpoint reads, SSE, exception inbox, approval, claim, pause/resume, retry/replay/version and comparison endpoints. `api/v1/commands.py` provides a typed allowlisted command plan/confirm/cancel/history/stream flow. The LLM may compose up to five registered tools into a natural-language request plan; deterministic fallback also composes explicitly separated supported operations (`and`, `then`, or semicolon). The recent-record tool is capped at 500 rows and reports the database total and truncation flag; comprehensive queries stay partial when the cap is exceeded. Maturity searches can request server-computed institution grouping. A verification request maps to the confirmed `recheck_document` capability, registered as asynchronous with explicit result-retrieval and verification metadata. It starts a fresh OCR/validation run and may use only the configured demo bank gateway. The original command stays `running` at `waiting_workflows`; `command_workflow_references` links each task to its durable workflow. On workflow routing or terminal failure, a deduplicated outbox resume wakes the same command. The command then collects the saved `VerificationRun`, updates the original task/command, and only reports completed processing when evidence is present. A workflow routed to `waiting_human` means automated comparison finished; it does not mean an official approved the FDR, nor that a real bank authenticated it. Before confirmation, recheck previews identify records by database ID and include distinguishing bank/amount/maturity/status fields; duplicate FDR numbers are flagged rather than silently treated as unique. The recheck executor revalidates authorization and every selected workflow immediately before mutation, rejects duplicate database targets and already-running workflows with actionable messages, and wraps a multi-record enqueue batch in a savepoint so any failure rolls back the whole batch. The service validates every tool and argument, checks a conservative set of explicitly requested objective types against planned actions, previews each step, rechecks authorization and state drift, and requires confirmation if any step changes state. Multi-action plans carry task IDs and validated `depends_on_tasks` edges; unknown IDs and cycles are rejected. A LangGraph multi-agent orchestration graph separates structured plan-to-task adaptation, scoped research of server-resolved plan evidence, registered-tool execution, evidence-based review, and final result aggregation. The orchestrator graph runs inside the existing worker; Celery/outbox remains the durable delivery and recovery mechanism. Command results remain in `CommandExecution`; migration `0022_command_task_executions` adds durable per-task records with status, stage, timestamps, retries, tool-call events, result/error and idempotency key; `0023_command_agent_checkpoint_ids` stores each command thread ID and latest checkpoint ID; `0024_command_task_complexity` stores a deterministic structural complexity estimate (`low`/`medium`/`high`) on each task; `0027_command_workflow_references` persists async workflow links and collected verification-run references. Task-state transitions are audited in the same transaction. Independent read batches use bounded concurrency configured by `COMMAND_READ_CONCURRENCY` (default 3, accepted range 1-32); writes remain sequential and behind existing human confirmation. The reviewer checks persisted successful results. PostgreSQL LangGraph checkpoints record orchestration state, while expired-worker recovery continues from durable command/task rows. Remaining architectural caveats: the planner uses the existing validated intent parser to produce structured actions before the planner subgraph validates them into a task DAG; independent reads use bounded `asyncio.gather` as the native fan-out/fan-in mechanism and writes are serialized; reviewer recovery retries a failed explicitly idempotent task at most once; current state-changing adapters are not declared retryable, and the reviewer does not invent a replacement plan; checkpointed worker threads resume from their saved next node; confirmation-required plans checkpoint at a LangGraph approval interrupt, and the existing plan-hash/authorization/state-drift-validated confirm API authorizes the queued worker to resume it. Live PostgreSQL/Celery restart recovery must still be verified in the deployment environment. A command is successful/100% only after every planned task succeeds. The older numeric `depends_on` field remains restricted to `find_fdrs -> prepare_reminders`, where reminder targets are restricted to the prior step's authorized FDR IDs. Worker recovery skips persisted successful steps, reruns interrupted reads, and blocks interrupted state-changing operations for official review. Command detail and SSE snapshots include additive `workflow_references`; the Command Center keeps its existing SSE with polling fallback and renders linked workflow state/results without changing the section 4.2 data contracts. Users can request a bounded relative delayed follow-up for a read-only query (1 minute to 30 days); it requires confirmation, is persisted through `CommandExecution` and the transactional outbox, and is recovered by Celery Beat. Results appear in the user's Command Center history; there is no proactive email/push notification. Scheduled mutations, sending reminder messages and real-bank verification are unsupported. When explicitly enabled, keyed Groq, Gemini (OpenAI-compatible endpoint), and OpenRouter providers are tried in order for structured intent and assistant responses; missing/malformed/unavailable output advances to the next provider, then existing deterministic/grounded handling applies. The per-provider request timeout bounds worst-case provider wait to three times that setting. No Ollama or legacy single-endpoint configuration is used by Command Center. All command output remains constrained by server allowlists, scoped data, role checks and confirmation. Official pages include `WorkflowControlRoom`, `WorkflowExecution`, `ExceptionInbox`, and `CommandCenter`.

Migrations `0028_agent_preferences_feedback` add explicit per-user Command Center preference and feedback records. Preferences are opt-in, limited to 1,000 characters, user-editable/deletable, and inserted into planner context as untrusted presentation guidance only; they cannot authorize tools, change evidence, or override safety rules. Feedback is tied to a command owned by the submitting user and viewable/deletable by that user. It is not used for automatic model training or execution-policy changes; there is no administrator feedback-review console yet. These user state changes are audited. The full model/tool/checkpoint context remains ephemeral to each request/run; no autonomous learning or real-world verification beyond the configured demo gateway is claimed.

Migration `0029_notification_email_preferences` adds one recipient preference per authenticated user. `GET/PUT /api/v1/notifications/email-preference` displays the registered account email and lets that user choose it or submit a custom address; custom addresses are inactive until the high-entropy, 20-minute verification link is confirmed. The verification token is stored only as a SHA-256 hash and scoped to the preference row; preferences are audited and resolved by `user_id`, falling back to the current registered email. User-owned email outbox intents may include `recipient_user_id`; the dispatcher resolves that user's preference at delivery time. `notification_email_preference_service.resolve_recipient` is the shared resolver for user-owned notifications. Existing FDR maturity/contact and security/account emails keep their existing business recipients. The email adapter uses Gmail SMTP (`EMAIL_PROVIDER=smtp`, `EMAIL_ENABLED=true`, `SMTP_USER`, `SMTP_PASS`, `EMAIL_FROM`, `EMAIL_FROM_NAME`). Missing SMTP credentials fail closed and do not claim successful delivery. Scheduled email delivery attempts and provider message IDs are stored per schedule occurrence.

Migration `0030_scheduled_command_execution` adds owner-scoped `scheduled_tasks`, durable `scheduled_executions`, and `scheduled_email_deliveries`. `/api/v1/schedules` supports create/list/detail/edit/pause/resume/cancel and execution history (limit 1–200). The trigger registry currently accepts one-time IANA-timezone instants and RFC 5545-style temporal RRULE recurrences; timestamps are stored in UTC while preserving the original timezone and recurrence definition. Beat dispatches due occurrences using `FOR UPDATE SKIP LOCKED` and a unique `(scheduled_task_id, occurrence_key)`; periodic recovery republishes unclaimed work and reconciles the existing Command Center `CommandExecution`. Scheduled work therefore uses the existing planner/executor. Mutating plans reach `awaiting_approval` and still require the user's normal confirmation; no standing approval is inferred. Completion email is queued only after a persisted terminal command status, goes to that schedule owner's verified custom address or account email, and links to the authenticated command result. Email delivery has an independent retry/lease lifecycle so delivery failures cannot rerun business work. SMTP delivery status and attempts are tracked per schedule occurrence. Event/condition/dependency triggers and holiday/business-calendar integrations are rejected because no registered evaluators exist. Schedule creation currently uses a structured trigger form, not semantic natural-language trigger parsing. Render/Postgres/Celery end-to-end behavior and actual SMTP delivery verification remain unverified pending deployment configuration.

Public Institution and AICTE Official applications enter their approval queues immediately; email verification is temporarily disabled. AICTE Officials decide Institution applications; the Super Admin (stored role `admin` for backward compatibility) approves/rejects Official applications and may decide Institution applications directly. Public application decisions can be audit-logged and overridden by a Super Admin. The one-time setup page at `/super-admin/setup` posts to `/api/v1/auth/register/super-admin`; it requires `SUPER_ADMIN_SETUP_SECRET` in the backend environment, stores only an Argon2id password hash, and uses the same PostgreSQL advisory/SQLite immediate lock as the CLI bootstrap. It closes permanently after a Super Admin row is created; no additional public Super Admin signup is available.

### Institutional AI Assistant (Phase 10+)

The Institutional AI Assistant is a dedicated, production-grade LangGraph multi-agent system
completely separate from the AICTE Command Center. It uses its own `INSTITUTION_*` LLM
configuration (Groq API key, model, provider routing) and its own tool registry.

**Files:**
- `app/services/institution_llm_service.py` — Dedicated institutional LLM service (Groq + optional Gemini).
  Never imports or uses AICTE `command_llm_*` credentials.
- `app/services/institution_tools/registry.py` — Tool registry with 70 tools across 6 categories
  (A: FDR/case info, B: actions, C: conversation/memory, D: notifications, E: validation/security,
  F: execution/system management).
- `app/services/institution_tools/dispatcher.py` — Central tool dispatcher enforcing allowlisting,
  schema validation, auth, confirmation, idempotency, timeouts, and audit logging.
- `app/services/institution_tools/fdr_tools.py` — Category A read-only FDR/case information handlers.
- `app/services/institution_tools/action_tools.py` — Category B state-changing action handlers.
- `app/services/institution_tools/conversation_tools.py` — Category C conversation/memory handlers.
- `app/services/institution_tools/notification_tools.py` — Category D notification handlers.
- `app/services/institution_tools/validation_tools.py` — Category E validation/security handlers.
- `app/services/institution_tools/system_tools.py` — Category F execution/system handlers.
- `app/services/institution_conversation.py` — Persistent conversation memory (user-scoped).
- `app/services/institution_agent/state.py` — Typed LangGraph state.
- `app/services/institution_agent/safety_validation.py` — Agent 7: prompt injection, redaction, allowlists.
- `app/services/institution_agent/supervisor.py` — Agent 1: supervisor/orchestrator routing.
- `app/services/institution_agent/intent_planning.py` — Agent 2: intent detection + planning.
- `app/services/institution_agent/tool_discovery.py` — Agent 3: dynamic tool discovery from registry.
- `app/services/institution_agent/retrieval_context.py` — Agent 4: RAG (pgvector) + SQL retrieval.
- `app/services/institution_agent/tool_execution.py` — Agent 5: tool execution via dispatcher.
- `app/services/institution_agent/memory_conversation.py` — Agent 6: conversation history + follow-up refs.
- `app/services/institution_agent/graph.py` — LangGraph StateGraph assembly and execution.
- `app/services/institution_assistant_service.py` — POST /institution/assistant/messages handler (rewritten to use LangGraph).
- `app/services/institution_conversation_guidance.py` — Scope classification and context-aware fallback guidance (greeting, out-of-scope, unsupported external action, related-but-unsupported operation, unauthorized, ambiguous, capability, in-domain). Suggestions are rendered only from the live permission-filtered capability catalog.
- `app/api/v1/institutions.py` — Updated assistant messages endpoint with conversation_id support.
- `app/schemas/institution.py` — Updated AssistantMessageRequest/Response with new fields.
- `tests/test_institution_ai_assistant.py` — Tests covering registry, dispatcher, LLM, graph, isolation, and scope-aware fallback behavior.

**Bounded autonomy additions (Phase 10+, additive to section 4.2 contracts):**
- `app/models/agent_run.py` and migration `0042_institution_agent_runs` add
  `institution_agent_runs` and `institution_agent_steps` for persisted run
  snapshots, ordered steps, counters, pending confirmation link, and final result.
  Migration `0041_institution_conversation_persistence` adds conversation storage.
- `app/services/institution_agent/context_loader.py`, `planner.py`,
  `verification.py`, `replanner.py`, `plan_schema.py`, `budget.py`, and
  `run_store.py` implement context-before-planning, structured multi-step plans,
  deterministic validation/RBAC/scope checks, verifier + bounded replanner loop,
  persisted resumable runs, budgets, loop detection, and audit events.
- `tool_execution.py` executes autonomous plans dependency-aware through the
  central dispatcher with per-tool retries, budget enforcement, loop detection,
  and exact saved-run confirmation resume. `retrieval_context.py` executes
  bounded `rag_retrieve` steps with tenant-filtered evidence/citations; legacy
  `requires_rag` behavior is preserved.
- `institution_llm_service.py` adds institutional-only planner/critic/replanner/
  grounded-reply methods and `sanitize_for_llm` redaction of confirmation tokens,
  passwords, API keys, authorization headers and other secrets before prompts.
- `institution_assistant_service.py`, `app/api/v1/institutions.py`, and
  `app/schemas/institution.py` add run-aware responses (`run_id`, `run_status`,
  `plan_summary`) plus `GET /institution/assistant/runs/{run_id}` and
  `POST /institution/assistant/runs/{run_id}/cancel`; run access is owner-only
  for institution users and same-institution official/admin scoped.
- `rag_service.py` adds deterministic `rerank_results`; citations and evidence
  are verified, and a refined query is retried only within the RAG budget.
- Default autonomy flag is off: legacy single-tool pipeline and shadow-plan
  storage remain available; autonomous planner/verifier/replanner run only when
  `INSTITUTION_AGENT_AUTONOMY_ENABLED=true`. Hard budgets default to
  `max_steps=6`, `max_tool_calls=8`, `max_replans=3`, `max_rag_calls=2`,
  `max_llm_calls=6`, `per_tool_retries=1`, `run_timeout_seconds=90`.
- Run audit actions are `AGENT_RUN_STARTED`, `AGENT_PLAN_CREATED`,
  `AGENT_STEP_STARTED`, `AGENT_STEP_COMPLETED`, `AGENT_STEP_FAILED`,
  `AGENT_VERIFICATION_COMPLETED`, `AGENT_REPLAN_TRIGGERED`,
  `AGENT_RUN_COMPLETED`, `AGENT_RUN_FAILED`, `AGENT_RUN_CANCELLED`, plus
  existing `TOOL_EXECUTED`, `TOOL_UNAUTHORIZED` and
  `TOOL_CONFIRMATION_REJECTED`. Append-only audit chain validity is tested.
- `tests/test_institution_tools_full.py` and
  `tests/test_institution_agent_autonomy.py` cover tool registry/dispatcher,
  legacy preservation, shadow mode, plan validation/caps, budgets/timeouts,
  loop detection, verifier/replan/ask-user, confirmation pause/resume/cancel,
  cross-tenant denial, RAG refinement/citations, LLM sanitization, migrations,
  API route ordering and audit chains.
- Scope-aware conversational handling adds an optional `request_scope` field to
  the LangGraph state (additive; section 4.2 contracts unchanged). The
  supervisor routes greetings, unrelated requests, unsupported external
  actions, related-but-unsupported operations, unauthorized/cross-institution
  requests, and ambiguous requests directly to `memory_conversation` as
  `simple_query` with `requires_tools=false` and `requires_rag=false`, so no
  tools or document retrieval run for those turns. Supported FDR operations,
  policy/guidance questions, capability questions, RAG questions, confirmation
  flows, and missing-argument flows retain their existing paths. LLM reply
  prompts and deterministic fallbacks receive the server-classified scope, use
  the live permission-filtered capability catalog for suggestions, ask for
  missing fields in plain language, and report unauthorized or failed tool
  results honestly without inventing success or exposing raw backend errors.
  User-facing replies are post-processed to contain only the final result:
  tool/function names, code identifiers, JSON payloads, agent/planner steps,
  status codes, model/provider names, and technical error text are stripped.
  The UI renders only the reply text and never displays tool/agent metadata.

**Key design:**
- Dedicated `INSTITUTION_AI_ENABLED`, `INSTITUTION_GROQ_API_KEY`, `INSTITUTION_GROQ_MODEL`, etc.
  environment variables (see `.env.render.example`).
- Zero AICTE credential sharing: no `command_llm_*` settings are imported.
- All state changes call `audit_service.record` in the same transaction.
- Institution-level data isolation enforced at the dispatcher layer (FDR scope, institution scope).
- Human-in-the-loop confirmation required for all state-changing (Category B) tools.
- RAG integration via pgvector hybrid search (semantic + keyword + RRF), reranking and citation checks.
- Run state is persisted in PostgreSQL (`institution_agent_runs`/`institution_agent_steps`);
  the optional LangGraph checkpointer remains disabled by default.

### RAG embedding provider

RAG document chunks and retrieval queries use the official `google-genai`
Gemini Embedding API (`gemini-embedding-001`, `EMBEDDING_DIMENSIONS=768`).
Configure `GEMINI_API_KEY` in the backend environment; it is separate from the
Command Center and Institutional Assistant LLM keys. Migration
`0039_gemini_rag_embeddings` adds a new nullable 768-dimensional pgvector
column and leaves legacy 384-dimensional vectors untouched. After applying
migrations, run `python scripts/reindex_rag_embeddings.py` to populate Gemini
vectors for existing chunks. The script preserves document/chunk content and
metadata and updates embedding provenance only. Do not drop legacy data
without an approved retention decision.

### mock_bank_api/ (DEMO, separate service)
`main.py` mounts `banks/sbi.py`, `pnb.py`, `hdfc.py`; `store.py` loads `data/seed_fdrs.json`. Each bank may return slightly different field names; `bank_verification_service` normalizes them to `BankVerifyResponse`. **Never call real bank APIs.**

## 3. Frontend, file by file
| Folder | Build |
|---|---|
| `api/` | thin Axios wrappers, one per backend router; no UI logic |
| `store/` | `authStore` (in-memory user/session state only), `uiStore` (filters, sidebar) |
| `hooks/` | React Query hooks wrapping `api/*`; `useMaturityCountdown` |
| `utils/` | `formatINR`, `formatDate`, `getBadgeMeta`, `getStatusMeta` |
| `components/common` | `MetricCard`, `TrustBadge`, `StatusPill`, `DataTable`, `FileDropzone`, `RoleGuard`, `ConfirmDialog` |
| `components/charts` | Recharts donut / timeline / bank bar |
| `components/fdr` | `FdrUploadForm`, `TrustMatrixTable`, `FdrDetailCard`, **`SplitViewer`**, `DiscrepancyList`, `RenewalRequestForm`, `MaturityCountdown` |
| `components/refund` | `RefundForm`, `RefundDecisionPanel` |
| `pages/auth` | `Login`, `MfaVerify` |
| `pages/institution` | `InstitutionDashboard`, `UploadFdr`, `MyFdrs`, `RefundClaim`, **`InstitutionOperations`** (includes `InstitutionAssistant` drawer with AI avatar) |
| `pages/bureau` / `pages/admin` | Official scrutiny pages and Admin account, registration and institution screens |
| `routes/AppRoutes.jsx` | route table in the comment; wrap with `RoleGuard` |

### Phase 12 role-based UI routes
- Institution portal: `/institution`, `/institution/fdrs/new`, `/institution/fdrs`, `/institution/fdrs/:id`, `/institution/renewals`, `/institution/releases`, `/institution/notifications`; the assistant drawer is available across institution routes.
- Official portal: `/official/queue`, `/official/review/:id`, `/official/control-room`, `/official/workflows/:id`, `/official/exceptions`, `/official/approvals`, `/official/command`, `/official/audit`.
- Admin portal: `/admin/users`, `/admin/institutions`, `/admin/roles`, `/admin/dashboard`, `/admin/rules`, `/admin/alerts`, `/admin/jobs`, `/admin/health`, `/admin/audit`, `/admin/ops-agent`.
- Shared UI states include retryable errors with request IDs, loading skeletons, guided empty states, accessible confirmation dialogs, status icons/text and success toasts. Workflow and exception views use SSE with polling fallback; data endpoints without an SSE feed poll on an interval. Institution notification read markers are browser-local because notification records do not have a user read-state column.

### Phase 13 data-dependent ML and Phase 14 hardening
- Run Gate 0 from the admin ML governance page/API before any trainer work. Real training rows require explicit `is_synthetic=false`; legacy `NULL` provenance is excluded. Synthetic samples are isolated in `ml_demo_samples`, always labeled, and cannot enter Gate 0 hashes or real metrics.
- Gate plans specify target, feature version, missing policy, data minima, evaluation metrics, acceptance thresholds and deterministic fallback. No training dependency/model is currently shipped; gates only record blocked/eligible-for-review states. Eligibility does not enable authorization-affecting inference.
- Deterministic inference stores only advisory `ml_predictions`; all rows include origin and predictor metadata. Periodic ops snapshots are labeled synthetic in dev/test; weekly audit export validates the SHA-256 chain before writing to private object storage.
- `CLAMAV_HOST` enables pre-storage ClamAV INSTREAM scanning. If configured but unavailable, upload fails closed. Without it, normal MIME/magic/size checks remain and no AV scan is claimed.
- Redis rate limits guard OCR preview, command and assistant endpoints; a bounded per-worker fallback applies on Redis failure. Request IDs are sanitized, carried into audit records and structured HTTP logs; do not add prompt/document contents to logs.
- Development/Compose defaults to OCR.space; add `OCR_SPACE_API_KEY` to `backend/.env`. Ollama, if enabled, is an OCR-only engine selected with `OCR_ENGINE=ollama_vision` and its own `OLLAMA_*` settings. Agent LLM calls use separate `COMMAND_LLM_ENABLED` and Groq/Gemini/OpenRouter key/model settings; when enabled, configured providers are tried in that order. The per-provider timeout bounds the three-attempt wait. Compose applies the private `.env` override over the checked-in example. Provider outages preserve manual-entry fallback; no mock OCR values are generated.
- MinIO uploads use container `S3_ENDPOINT`; generated presigned document links use browser-reachable `S3_PUBLIC_ENDPOINT` so a browser never receives the Compose-only `minio` hostname.
- PostgreSQL backups can be created with `python scripts/postgres_backup.py backup <private-path.dump>` and restore-tested only against a separate disposable database using `RESTORE_DATABASE_URL=<disposable-url> python scripts/postgres_backup.py verify-restore <path>`. Credentials are read from the environment, not argv; the helper verifies SHA-256 and migration/audit/FDR counts, does not delete backups, and requires deployment-owned retention, encryption and offsite policy.

## 4. How modules communicate

### 4.1 Runtime call chains
```
UI page -> hook (useFdrs) -> api/fdr.api.js -> axios -> /api/v1/fdrs
   -> router fdrs.py -> fdr_service -> models (PG) + audit_service
                     -> document_service -> storage_client (MinIO)
                     -> tasks_verification.delay(fdr_id)   [Redis queue]

Worker: tasks_verification
   -> storage_client.get -> ocr_service -> get_engine() (Ollama vision by default)
   -> bank_verification_service -> HTTP -> mock_bank_api
   -> fraud_service -> discrepancies table
   -> trust_score_service -> fdr.trust_badge/status
   -> audit_service

Beat: tasks_maturity.scan_maturities
   -> fdr query -> notification_service -> email_client / telegram_client / whatsapp_mock
   -> notifications table + AICTE Official escalation

Dashboard: BureauDashboard -> useBureauDashboard -> /dashboard/bureau
   -> dashboard_service -> SQL aggregates (+ Redis cache)
```

### 4.2 Data contracts between modules
| Producer -> Consumer | Contract |
|---|---|
| `ocr_service` -> `fraud_service` | `OcrResult{fdr_number, bank_name, holder_name, amount, issue_date, maturity_date, confidence}` |
| `bank_verification_service` -> `fraud_service`, `trust_score_service` | `BankVerifyResponse{found, status, amount, maturity_date, holder}` |
| `fraud_service` -> `trust_score_service` | `list[DiscrepancyOut]` |
| `trust_score_service` -> API/UI | `TrustBadge` enum value |
| API -> frontend | JSON shaped by `schemas/*Out`; dates ISO-8601, amounts as numbers (INR) |
| Anything that mutates state -> `audit_service.record` | `(user_id, entity, entity_id, action, ip, delta{field:[old,new]})` |

### 4.3 Auth flow
One shared login page at `/login` -> `POST /api/v1/auth/login` with a required `portal` selector -> backend verifies that selector against the matched user's stored role -> HttpOnly session cookies (or short-lived MFA cookie) -> in-memory profile from `/auth/me`; Axios sends credentials and CSRF header. Legacy role-specific login URLs redirect to the shared form; hidden compatibility endpoints bind directly to their portal. Protected APIs independently check active account status and `require_roles`.

## 5. Suggested build order (hackathon, 3 days)
**Day 1 (skeleton that runs):** `core/*` -> `models` + migration -> `auth` router -> `seed.py` -> frontend `Login`, `authStore`, `RoleGuard`, `Layout`.
**Day 2 (USPs):** `mock_bank_api` -> `storage_client` -> `document_service` + `fdrs` submit -> OCR engine + `ocr_service` + `fraud_service` + `trust_score_service` -> `tasks_verification` -> `UploadFdr`, `TrustMatrixTable`, `TrustBadge`.
**Day 3 (wow + polish):** `SplitViewer` + `ScrutinySplitView` -> `tasks_maturity` + `notification_service` + Mailhog -> dashboards/charts -> `AuditLogs` -> refund flow if time permits.

### Command Center agent deployment notes
- With `COMMAND_LLM_ENABLED` and a provider configured, the semantic planner receives the authenticated role's live capability catalog (name, description, typed input/output schemas, permissions, dependencies, side effects, confirmation policy, and execution constraints) and selects/composes up to five capabilities. There is no natural-language offline intent parser: if providers are disabled or unavailable, no command plan is created. The model does not execute tools; `_parse_llm_actions`, role checks, Pydantic validation, dependency/condition DAG validation, scoped previews, limits, and the existing confirmation gate remain deterministic and authoritative.
- Task prerequisites and conditional branches are proposed by the planner and validated before persistence. Independent tasks remain parallelizable; dependent tasks wait for successful prerequisites. Conditions can only inspect a declared dependency's bounded JSON result path using an allowlisted comparison operator. New capabilities are discovered from `TOOLS` by registration and role visibility, without a phrase handler. Capability descriptions and schemas must accurately express inputs/outcomes and safety metadata.
- Planner tests should exercise catalog prompt construction and structured-plan parsing with previously unseen combinations; parser-only tests do not measure natural-language interpretation quality.
- Apply backend migrations with `alembic upgrade head` before deploying workers; this includes the task-state and agent checkpoint-reference migrations.
- Keep PostgreSQL as the authoritative command/task store and enable the PostgreSQL LangGraph checkpointer. Run Celery workers against the same database and Redis broker as the API; Celery outbox/leases remain responsible for delivery and worker recovery.
- Compose runs an isolated workflow consumer on `workflows`, a command consumer on `commands` (`command-worker`, concurrency 2 by default), and a maintenance/email consumer on `maintenance,emails`. The outbox publisher explicitly routes workflow and command wake events to their consumers; all periodic tasks route to `maintenance`. After deploying this change, recreate workers so they subscribe to the configured queues; stale confirmed commands are retried by the bounded unclaimed-command recovery scan and fail visibly after the recovery cap. Old messages in the retired default `celery` queue are not automatically migrated; workflow wakes remain recoverable from PostgreSQL outbox state.
- Confirmed command rows persist queue name, queue/claim times, heartbeat, worker identity, dispatch recovery attempts, and execution stage. Command detail/history/stream responses expose safe queue and execution timing; the 15-second scheduler detects work not claimed after 30 seconds. This is broker-acceptance recovery, not proof of worker execution, so users should distinguish `queued` from `claimed`/`running`.
- Set `COMMAND_READ_CONCURRENCY` to an operationally safe value for database capacity (1ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“32, default 3). Read work is bounded and parallel; confirmed mutations remain sequential.
- The existing API confirmation gate remains mandatory for sensitive tasks. Do not enqueue commands before authorization and confirmation, and do not use LangGraph memory checkpointers outside tests.
- Deployment is not considered live-verified until migrations, PostgreSQL checkpoint setup, Redis, Celery worker/Beat health, and a worker-restart recovery have been exercised in the target environment.

## 6. Working with an AI coding agent
Prompt pattern: *"Implement `backend/app/services/fraud_service.py` per the comments. Follow `01_HLD_LLD.md` section 2.4. Write tests in `backend/tests/test_fraud_service.py`."*
One file per prompt; run `pytest` / `npm run dev` after each; keep contracts in section 4.2 unchanged unless you update both sides and these docs.

## 7. Definition of done (demo)
- [x] Login for 3 roles (institution, AICTE official, admin).
- [x] Upload scan -> OCR data + bank check + badge appear ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â live Ollama OCR confidence 0.833, mock bank found, green badge, no discrepancy.
- [x] Seeded mismatch shows red badge + discrepancy list ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â seed creates red HDFC amount mismatches; 13 open seeded discrepancies were returned by the live API.
- [x] Split viewer works; approve/reject updates status and audit log ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â SplitViewer smoke test passed; live officer approval generated six audit events.
- [ ] `/notifications/test` delivers email (Mailhog) for T-90/T-30/T-0 ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â T-90 delivered and appeared in Mailhog; T-30 and T-0 delivery not yet exercised live.
- [x] Dashboard metric cards + 3 charts load from real data ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Â dashboard API returned bank, maturity, and status datasets in the live demo.

### OCR engine, storage and demo adapters
- `OCR_ENGINE=ocr_space` is the development/Compose default and uses `OCR_SPACE_API_KEY`, `OCR_SPACE_ENGINE` (default 3; choose 2 for higher free monthly quota), `OCR_SPACE_LANGUAGE`, and `OCR_SPACE_TIMEOUT_SECONDS`. It processes up to two pages separately and stays within the free API's 1 MB per-image limit by recompressing images; OCR.space is an external provider, so scans leave the application server. Select `OCR_ENGINE=ollama_vision` to use `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_API_KEY`, and `OLLAMA_TIMEOUT` instead. Ollama's optional format screen is bank-neutral and advisory, not proof of authenticity. `OCR_REFERENCE_DIR=reference_formats` sets the backend-root-relative known-negative fixture folder. Offline adapters report format screening as not checked.
- Reference files: `sbi/sbi_reference.png`, `hdfc/hdfc_reference.png`, `pnb/pnb_reference.png` are genuine examples; `negative_samples/sample-sbi.png` is a known rejected dummy fixture.
- Optional EasyOCR/Tesseract dependencies are isolated in `requirements-ml.txt`; they are not in the default install or Docker image. Their modules import the libraries lazily.
- To add `cnn_engine.py`, implement `FdrExtractor.extract(pages: list[bytes]) -> dict` from `integrations/ocr/base.py`, return the same seven keys with `None` for missing values, and register the engine name in `integrations/ocr/__init__.py`.
- Docker uses `chainguard/minio:latest`, a named `minio-data` volume and a live healthcheck. `STORAGE_BACKEND=local` selects the local folder adapter for a no-Docker demo; local document links are HMAC-signed and expire after five minutes.
