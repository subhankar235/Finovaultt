# Command Center Architecture Audit

**Audit date:** 2026-12-11  
**Scope:** Existing FastAPI/React FDR Command Center and its execution, persistence, authorization, and background-job paths.

## 1. Existing architecture

- Frontend: React + Vite, TanStack Query, credentialed Axios client. The official Command Center lives in `frontend/src/pages/bureau/CommandCenter.jsx`.
- API: FastAPI routes under `/api/v1/commands` in `backend/app/api/v1/commands.py`.
- Persistence: async SQLAlchemy/PostgreSQL. `CommandExecution` in `backend/app/models/workflow.py` stores the original instruction, JSON plan, overall status, step JSON, and one result summary. Existing workflow tables persist FDR workflow node attempts/checkpoints, but are not command-agent task records.
- Planning/tools: `command_service.py` interprets intent through the configured Groq → Gemini → OpenRouter chain or a deterministic allowlist fallback. `command_tools.py` is the current typed server-side tool registry. The server performs tool, argument, role, institution-scope, confirmation, and workflow-state checks.
- Background processing: command work is dispatched through the existing outbox/Celery path (`tasks_commands.py`; also a duplicate command task exists in `tasks_workflow.py`). Local eager execution can run inline. Celery Beat is configured for existing maturity, outbox, workflow recovery, and audit/operations jobs.
- Progress transport: authenticated SSE exists. `event_bus.py` offers process-local queues and best-effort Redis pub/sub; the event stream also sends a persisted initial/final snapshot. The React client uses SSE with polling fallback.
- Database schema and migrations: Alembic migrations through `0018_ml_training_recovery_index.py`; command idempotency and conversation context already have migrations. No LangGraph dependency/checkpointer or separate agent plan/task tables were found in the inspected architecture.
- Security/audit: existing role checks, scoped record resolution, append-only audit service, rate limiting, plan hash, confirmation, and state-drift checks should be retained.
- External verification: project policy permits bank access only through `backend/mock_bank_api` (demo); no real bank integration may be claimed.

## 2. Current command execution flow

1. `CommandCenter.jsx` posts text, idempotency key, and conversation ID to `/commands/interpret`.
2. The router applies rate limiting and calls `command_service.interpret`.
3. `_interpret_text` asks the LLM for one intent or up to five registered actions; on provider/validation failure it falls back to deterministic parsing.
4. The service validates each selected tool and typed arguments, previews each action, and saves a `CommandExecution` plan. Read-only commands are confirmed and queued automatically; state-changing plans require confirmation.
5. Confirmation or automatic queueing creates a transactional outbox event. The outbox dispatcher publishes `app.workers.tasks_commands.process_command`.
6. The worker calls `command_service.execute`, which iterates the planned actions sequentially and broadcasts command progress. The UI renders task status and a final result.

## 3. Existing registered tools

`command_tools.py` currently registers read tools for recent FDRs, FDR counts, maturity searches, maturity/discrepancy analysis, unresolved discrepancies, workflow cases/status, individual FDR details, task status, and failed notifications. It also registers document recheck, retry/pause/resume, reminder-draft preparation, and case escalation. Tool arguments are Pydantic-validated; role and institution scope are enforced server-side.

Important limitation: `list_recent_fdrs` returns recent records but currently has no submitted-only filter. `recheck_document` requires explicit record references. There is no registered delayed command/follow-up or report-persistence tool, nor an authoritative external bank verification tool.

## 4. Existing data model

`CommandExecution` stores a command-level status (`planned`, `confirmed`, `running`, `succeeded`, `failed`, `cancelled`), the plan and steps as JSON, and a text result summary. It is idempotency-keyed and indexed by user/time. FDR workflow state is more fully represented by `WorkflowInstance`, `WorkflowNodeExecution`, `WorkflowCheckpoint`, `WorkflowEvent`, and `OutboxEvent`.

There are no normalized command task, dependency, attempt, approval, or evidence tables. The existing JSON step list is the only per-command task-state persistence. Adding parallel tables should be justified against these existing records and introduced incrementally with migrations.

## 5. Background execution

Commands use the existing Celery worker and database outbox. Beat schedules outbox dispatch and recovery as well as the project's existing periodic jobs. This audit did not test Render health or live Redis connectivity; runtime health must be confirmed in the deployment environment. The configured broker and the worker/Beat environment must be reachable from the corresponding services.

## 6. Root causes of premature/incorrect completion

1. **The planner can produce only one action for many requests.** A recent-record request is readily mapped to `list_recent_fdrs`; the current supported-tool catalog has no submitted-only recent search or delayed follow-up. The LLM is advisory, so it cannot create those missing capabilities.
2. **Static actions do not carry data dependencies.** The executor passes each action's original plan to its tool, not the previous tool's output. Therefore, a later `recheck_document` cannot safely receive IDs dynamically returned by a prior list operation.
3. **Completion is equated with loop completion.** After all planned calls return without raising, the service marks the command `succeeded`; it never compares the original request against explicit completion criteria. A one-step partial plan can therefore look successful.
4. **Tool success is not validated against task/goal schemas.** A returned dict is treated as success, including results that may represent unavailable or incomplete work.
5. **Failures discard goal-level nuance.** An exception marks the whole command `failed` even if prior steps succeeded; there is no `partially_completed` command status or persisted unresolved-objective report.
6. **Progress is transient and coarse.** The plan is persisted, but task transitions and timestamps are not independently stored; live events are pub/sub and are not a durable event log. The frontend shows status labels but no evidence-derived progress percentage and may show raw tool JSON or internal source/provider wording.
7. **User-facing error/response paths leak implementation details.** LLM fallback/provider errors and execution exceptions can be stored in `result_summary`; the UI displays those strings, interpreter labels, plan hashes, tool names, and raw JSON.
8. **No delayed monitoring task exists.** Existing Celery Beat schedules fixed periodic jobs, but the command system has no persisted per-command due time/condition or completion notification contract.

These findings explain the observed behavior where a request to review recent submitted FDRs, verify them, wait, and report was interpreted as just listing recent FDRs. A successful list task is not evidence that verification or delayed reporting occurred.

## 7. Missing capabilities and incremental implementation plan

1. Define validated objective/task/result/completion schemas and enrich registered tool metadata. Keep the existing tool adapters, role checks, audit trail, and confirmation policy.
2. Extend planning with explicit task dependencies and input bindings; validate full objective coverage before queueing. Ask for clarification or mark unsupported capabilities rather than silently omitting them.
3. Execute ready tasks iteratively, persist each task transition/result, validate outputs, and evaluate original goal completion. Use existing PostgreSQL workflow/outbox/Celery infrastructure; do not add LangGraph or duplicate persistence unless a concrete gap requires it.
4. Add safe task/command status semantics, bounded retries, idempotency, partial completion, and restart recovery; maintain audit records for mutations.
5. Publish sanitized task events and expose an authorized persisted status snapshot. Derive progress from required task states, and keep SSE with authenticated polling fallback.
6. Replace user-facing raw strings with a validated structured report and deterministic renderer grounded only in tool results. Keep technical diagnostics in server logs, not ordinary conversation output.
7. Add only supported temporal workflows after a persistent schedule model and real notification delivery behavior are specified. Never use worker sleeps or promise unconfigured notifications.
8. Add tests for no fabricated results, dataflow/dependencies, partial completion, sanitized errors, SSE/polling progress, and scheduling; verify deployment worker/Beat separately from local tests.

## 8. Scope and implementation notes

- Preserve existing API contracts in `02_MODULE_GUIDE.md` section 4.2 and existing authentication/RBAC.
- Do not call real bank services. Mock/demo bank responses must remain visibly non-authoritative.
- The workspace already contains user changes (including a modified Celery Beat schedule database); they are not part of this audit and must not be reverted.
- This audit is the first milestone. The implementation must be delivered incrementally and each milestone verified; this document does not claim all requirements are already complete.

## 9. Initial implementation after the audit

- Command step snapshots are committed after each completed tool, with an audit event, so authorized status reads can observe completed steps before the whole job ends.
- Command worker leases prevent concurrent duplicate workers from executing the same command after those commits; Beat now has an expiry-recovery task that re-enqueues abandoned commands through the existing transactional outbox.
- Added command-level `partially_completed` and `blocked` status values; exceptions after successful steps no longer collapse into an all-or-nothing failure status. Migration `0019_command_partial_status.py` updates the status constraint/column size; `0020_command_worker_lease.py` adds the lease field.
- The Command Center displays a task timeline and percentage based on completed persisted steps; it caps in-progress execution at 99% and reports 100% only for a terminal succeeded command. The UI renders Markdown with a parser and no longer displays provider labels, plan hashes, raw JSON, or provider error details in ordinary conversation output.
- LLM/provider errors and generic tool exceptions are now converted to user-safe messages; internal exception details remain in server logs. Known draft/recheck/escalation actions have deterministic fact-based summaries.
- Follow-on coverage improvement: the service now detects a conservative set of explicit supported request objectives (maturity search, recent/count queries, reminders, discrepancies, and referenced case details), links them to planned action steps, and evaluates them against persisted results. Truncated results remain partially completed. The supported dependency path is currently limited to `find_fdrs -> prepare_reminders`; reminder targets use only the first step's authorized resolved FDR IDs.
- Scheduled read-only follow-ups can be requested up to 30 days ahead, require confirmation, and are stored in the existing command table and transactional outbox. Celery Beat dispatches due rows and recovers due scheduled jobs. The result is persisted in command history; no proactive email/push notice is sent.
- **Remaining limitations:** objective extraction is intentionally conservative, not a general semantic proof; dependency passing is limited to that one validated tool pair; scheduled changes, outbound reminder delivery, proactive follow-up notifications, external bank verification, and live deployment worker/Beat operation are not supported/verified. Complex or ambiguous requests should be split into narrower supported commands.
