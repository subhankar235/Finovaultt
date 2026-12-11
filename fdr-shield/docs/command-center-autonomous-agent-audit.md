# Command Center Agent Architecture Audit

## Scope and current state

The Command Center is an existing FastAPI/React subsystem, not a standalone chatbot. Its current production path is:

1. `POST /api/v1/commands/interpret` authenticates and rate-limits the caller.
2. `command_service.interpret` supplies authorized same-user conversation context to a configured structured LLM, or uses deterministic parsing when no usable provider is configured.
3. The parser resolves a single registered intent or up to five registered tool actions. Pydantic schemas reject unknown arguments; role checks, previews, target scoping, state snapshots, objective coverage and confirmation policy are applied server-side.
4. A `CommandExecution` persists the original text, JSON plan, plan hash, status, step results and summary. Confirmation and cancellation are separate service operations.
5. Confirmed work uses the transactional outbox and Celery. The service commits step results and broadcasts progress through the event bus. The API exposes authenticated SSE and detail/history routes; the React page also polls.
6. The final answer is grounded in registered-tool results or a deterministic summary. Verification requests can queue the existing OCR/validation workflow with the demo bank gateway; this is not real-bank confirmation. Reminder drafts are not sent, and mutations cannot be scheduled.

## Existing components

| Concern | Existing implementation | Assessment |
|---|---|---|
| Tools/capabilities | `backend/app/services/command_tools.py`: typed argument models, preview/execute functions, role sets and `TOOLS` registry | Strong server-side allowlist and scoping foundation. Registry now exposes common description, category, output-schema placeholder, prerequisites, risk, side-effect, approval, timeout, retry and idempotency metadata. Existing adapters do not yet all declare strict output models or explicit retry/idempotency semantics. |
| Legacy intent mapping | `INTENT_TO_TOOL` in `command_tools.py` | Retained for compatibility with old single-intent payloads. Planner capability catalog now enumerates `TOOLS` directly, so newly registered capabilities are discoverable without adding an intent alias. |
| Planner | `backend/app/services/command_service.py`: provider structured output, strict parse/allowlist validation, offline rules, preview and coverage checks | Multi-action plans exist, but the offline path is primarily single-intent and rule-based. Coverage checks detect a bounded set of objective classes; they are not a general semantic proof. |
| Dependencies | Plans accept task IDs and `depends_on_tasks`; graph IDs, missing dependencies, duplicate edges, self edges and cycles are validated, then tasks are topologically ordered. The numeric legacy dependency remains limited to `find_fdrs -> prepare_reminders`. | General ordering graph and server-owned prerequisite outputs are now present. No model-authored output references or schema validation of adapter outputs. |
| Execution | LangGraph runs a ready-queue over the validated task DAG. Dependency-ready read-only tasks execute in bounded parallel batches; each state-changing task is serialized and is admitted only through the confirmed command path. Failed branches block dependents without suppressing unrelated ready branches. Successful prerequisite results are passed to adapters in server-owned context. | Per-tool output models/retry attempts and immutable plan revisions remain open. |
| Persistence/recovery | `CommandExecution` JSON plan/steps, worker lease, transactional outbox, `tasks_commands`, `tasks_workflow`, Celery Beat | Completed task results are skipped on worker recovery; interrupted read tasks may resume, while interrupted state-changing tasks become blocked for review instead of being replayed. No separate task-attempt/checkpoint/revision table for arbitrary command DAG nodes. Existing workflow node persistence applies to the fixed FDR case workflow, not arbitrary Command Center plans. |
| Progress | SSE plus frontend polling; task statuses (`pending`, `running`, `succeeded`, `failed`, `blocked`, `cancelled`) and task counts are persisted/emitted and rendered | Task-level progress is present. Intra-tool progress is still indeterminate; goal completion remains distinct from task completion. |
| Authorization/audit | role allowlists, actor-scoped queries, confirmation/state drift checks, `audit_service.record` | Keep as mandatory server-side gates; never delegate authorization to a model. |
| Frontend/results | `frontend/src/pages/bureau/CommandCenter.jsx`; task-count progress and Markdown rendering of each successful task answer | Current page shows task IDs/status/counts and all task answers without dumping raw JSON. It does not yet render a versioned report DTO, generic target-operation matrix, or plan revisions. |
| LangGraph | `backend/app/services/command_graph.py` defines the scheduler StateGraph and uses `AsyncPostgresSaver` for orchestration checkpoints. | PostgreSQL `CommandExecution` remains authoritative for task state/results; LangGraph checkpoints scheduler state only. Celery/outbox continue to provide durable dispatch and recovery. |

## Principal gaps against the requested vision

1. **Capability metadata/output validation is only partially complete.** Discovery is registry-based, but output schemas remain generic for existing tools and defaults need explicit adapter-specific declarations.
2. **Open-ended planning is provider-dependent.** The deterministic fallback cannot compose arbitrary combinations, and a finite set of regex objectives is necessarily incomplete.
3. **DAG support is bounded.** Task IDs, dependency validation and topological ordering exist; general ready-node scheduling for mixed graphs is not yet complete.
4. **Targets and operations are not represented as a general matrix.** Tools resolve their own targets, and only the reminder dependency consumes earlier target IDs.
5. **Task contracts/output validation are partial.** Task records carry objective, targets, dependencies, timeout/retry/idempotency, risk and approval metadata. Output validation currently enforces only a JSON-object boundary; per-capability output models and retry policies are not fully enforced.
6. **Replanning and immutable plan revisions are absent.** The original plan is retained and a goal evaluator records task evidence/status, but there is no append-only plan-revision history or bounded replan loop.
7. **Command state is durable but task graph state is coarse.** JSON steps and worker recovery now preserve successful results and block uncertain interrupted writes; there are no separate per-node leases or attempt history.
8. **Progress is task-based, not intra-task.** Persisted task counts and actual step completion drive progress. Atomic queries remain indeterminate until adapters report real milestones.
9. **Existing evidence/capability limits must remain explicit.** `mock_bank_api` is demo-only; no real-bank contact, arbitrary SQL/code, or general email sending can be implied. A queued recheck is not a completed verification result.

## Recommended implementation sequence

### Milestone A — registry as source of truth

**Implemented foundation:** add shared capability metadata, generate the role-filtered catalog directly from `TOOLS`, retain `INTENT_TO_TOOL` for legacy normalization only, and test that a registry-only capability is discoverable and accepted by the action validator. Strict output models and per-tool retry semantics remain open work.

### Milestone B — plan graph contract and validation

**Implemented foundation:** action plans carry task IDs and dependency IDs, have unknown/duplicate/self/cycle validation and are topologically ordered. Registry metadata is copied into capability discovery. Remaining: make every field of a versioned task contract explicit, strict adapter-specific output models, and comprehensive policy/dependency-output schema validation.

### Milestone C — durable DAG execution

**Implemented foundation:** deterministic fallback composes explicitly separated supported operations into ordered tasks; execute topologically ordered nodes one at a time, persist task-level state transitions, pass successful prerequisite outputs only from server execution context, preserve successful sibling results on failure, skip persisted successful tasks on recovery, and block uncertain interrupted mutations. Success/100% requires all planned task states to be succeeded. Remaining: general ready-node scheduling across mixed graphs, task-level leases/retry attempts and strict output validation.

### Milestone D — objective evaluator and bounded replanning

**Implemented foundation:** persist a goal evaluation with required/completed task counts and evidence/status references; success is distinct from task-level progress. Remaining: preserve original requested operations/targets as a typed objective, stronger objective-to-evidence checks, append-only plan revisions and bounded replanning.

### Milestone E — progress/results

**Implemented foundation:** persisted task counts/statuses stream as tasks finish, polling fallback remains, atomic task progress is not fabricated, and the frontend renders all successful task answers instead of only the first. Remaining: versioned evidence-backed report DTO, structured tables/findings/warnings and broader fallback repair tests.

### Milestone F — reliability and acceptance

Test unseen combinations by composing registered capabilities (not memorized sentences), target scoping, dependency propagation, cycles, output validation, retries, worker loss, replan bounds, approval, audit, cancellation and unsupported work. Run end-to-end against isolated PostgreSQL/Redis/Celery services before claiming deployment reliability.

## Constraints and decisions

- Keep FastAPI → service → model/integration layering and section 4.2 data contracts unchanged.
- PostgreSQL remains the durable source of truth; Redis/Celery are transport/execution, not authoritative state.
- Prefer the existing transactional outbox and worker leases over adding LangGraph before a checkpoint compatibility design exists.
- Planner/model output is untrusted. Registered adapters alone may access authorized data; never expose SQL, Python, shell, arbitrary URLs or unrestricted APIs.
- Treat unavailable tools and unsupported bank/notification operations as explicit limitations.
- Distinguish code/test verification from running a live multi-service deployment.
