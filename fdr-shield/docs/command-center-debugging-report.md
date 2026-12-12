# Command Center debugging and planner report

## Summary

Command planning requires the configured semantic planner. `_interpret_text` supplies the authenticated role's current registered-tool catalog and asks the provider to return structured actions. The catalog is derived directly from `TOOLS`; a newly registered, role-visible capability becomes a candidate without adding a user-phrase handler. The model proposes tools, arguments, dependencies, and conditions, but cannot execute tools. When no valid provider plan is available, the service fails closed instead of parsing user phrases into tools.

## Planning and execution path

1. `app/services/command_service.py::_interpret_text` checks the configured providers and passes `_registered_tool_catalog(actor_role)` in the planner prompt.
2. `_registered_tool_catalog` in the same module derives the role-filtered catalog from `app/services/command_tools.py::TOOLS`, including typed argument/output schemas, permissions, dependencies, side effects, confirmation policy, limits, retries, and execution constraints.
3. The provider returns an `actions` array (maximum five actions). `_parse_llm_actions` resolves each action against the live registry and validates Pydantic arguments, role availability, dependencies, and conditional expressions. `_validate_and_order_task_graph` rejects missing dependencies, self-dependencies, duplicates, and cycles.
4. Command planning adds objective coverage and previews. Server-side role/scope checks, batch limits, state checks, and required confirmation remain authoritative; a model-generated plan cannot bypass them.
5. `app/agents/planner/nodes.py::build_tasks`, called by `app/agents/planner/graph.py::build_planner_graph`, adapts the validated actions into task records and revalidates tool membership and the DAG.
6. `app/agents/orchestrator/graph.py::build_command_agent_graph` dispatches runnable tasks; the registered `ToolDefinition` adapters in `app/services/command_tools.py` perform the scoped query or operation.

The task cap is five actions per command. “Any relevant capabilities” means any suitable capabilities among the authenticated role's registered catalog, within that cap—not arbitrary tools, targets, or operations outside the FDR domain.

## Answers to the planner questions

| Question | Finding |
|---|---|
| Dynamic LLM/general-purpose interpretation? | Yes, when `COMMAND_LLM_ENABLED` is on and a provider is configured. The LLM is the primary natural-language interpreter. |
| Dynamic extraction or hardcoded patterns? | Selection/composition is semantic-planner generated from the live catalog. Natural-language pattern-to-intent fallbacks and legacy intent aliases are removed; if the semantic planner is unavailable, planning fails closed. |
| Can it combine catalog capabilities? | Yes. The structured action plan supports up to five catalog tools; every tool and argument is revalidated server-side. |
| Unseen combinations/targets without new handlers? | Yes with LLM planning when the requested operations are covered by registered tools. FDR references are still resolved by scoped server queries; the model cannot supply trusted database IDs. |
| Dynamic dependencies? | The LLM may propose `depends_on_tasks` and bounded conditions; the server validates the DAG and conditional references. |
| Do five examples define scope? | No. They are regression examples. |
| What happens when a tool is registered? | It appears automatically in `_registered_tool_catalog` for roles in `required_roles`; its description and schemas inform the planner. Registration still requires correct adapters, authorization, risk/confirmation policy, limits, tests, and migrations as applicable. |

## Regression coverage and limits

The configured-provider test captures the live catalog prompt and returns a plan for a request; ten additional unseen tool-pair combinations exercise structured selection/composition validation. Tests do not claim to measure external model semantic quality.

Hardcoded routing disposition: `INTENT_TO_TOOL`, `CommandIntentModel`, `_parse_offline`, `_validate_offline_intent`, `_plan_from_registered_catalog`, lexical catalog ranking, and regex objective extraction have been removed. Deterministic request-safety denials, schema/role/scope checks, confirmation, limits, DAG validation, and persisted-command compatibility are retained because they enforce policy rather than select a capability.

Provider probes during debugging used authentication/model-list endpoints only. Actual structured-generation probes previously showed Groq rate limiting on some requests, malformed Gemini output on some requests, and successful OpenRouter fallback. Provider availability is operationally variable.

The configured PostgreSQL read timed out after DNS/TCP reachability. No live FDR records were retrieved, so actual-record command execution, PostgreSQL checkpoint persistence, and deployment worker-restart recovery remain unverified. Redis ping and Celery worker ping succeeded. No real-bank API was called.

## Verification

- Root cause supported by code/log evidence: dispatch published `COMMAND_EXECUTE` through the workflow module's duplicate task entry point on the default queue, with no dedicated command queue/consumer; its wrapper also swallowed unexpected exceptions as successful Celery returns. Further, recovery only watched `running` rows, so an accepted broker publish that was never claimed could remain `confirmed` indefinitely. The shared Celery code had no queue distinction. The provided production log itself showed periodic outbox dispatch `claimed: 0`, not the per-command event state, so it could not identify where Command #59's event went.
- Shared fixes: one canonical command task in `tasks_commands`, explicit `commands` queue routing and separate Compose consumer, outbox priority for command work, bounded recovery/re-publish of stale confirmed commands, honest failure after the recovery cap, and persisted queue/claim/heartbeat/worker/stage telemetry exposed in command APIs and UI.
- The recovery tests use SQLite and mocked task publication; they do not prove an actual Redis/Celery worker restart or cross-process checkpoint resume.
- No comparable before/after production latency sample was available. The patch adds queue-wait/execution measurements but does not claim the <1 second acknowledgment or 3–5 second read targets without deployment measurements.
- Frontend tests: 62 passed.
- Frontend production build: passed.
- Focused command/agent/phase tests: 67 passed.
- Full backend/frontend test/build verification: in progress.

