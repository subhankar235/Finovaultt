import pytest

from app.agents.planner.nodes import build_tasks
from app.agents.orchestrator.graph import build_command_agent_graph


class ReadTool:
    description = "Read records"
    tool_type = "read"
    risk_class = "low"


def test_planner_rejects_cyclic_dependencies_before_dispatch():
    actions = [
        {"task_id": "first", "tool": "read_records", "depends_on_tasks": ["second"]},
        {"task_id": "second", "tool": "read_records", "depends_on_tasks": ["first"]},
    ]
    with pytest.raises(ValueError, match="cyclic"):
        build_tasks({"actions": actions}, {"read_records": ReadTool()})


def test_planner_estimates_task_complexity_from_structural_dag_size():
    actions = [
        {"task_id": "simple", "tool": "read_records", "args": {}},
        {"task_id": "detailed", "tool": "read_records", "args": {f"k{i}": i for i in range(8)}},
    ]
    tasks = build_tasks({"actions": actions}, {"read_records": ReadTool()})
    assert [task["complexity"] for task in tasks] == ["medium", "high"]


def test_command_read_concurrency_is_configurable_and_bounded():
    from pydantic import ValidationError
    from app.core.config import Settings

    settings = Settings(jwt_secret="x" * 32, command_read_concurrency=5)
    assert settings.command_read_concurrency == 5
    with pytest.raises(ValidationError, match="COMMAND_READ_CONCURRENCY"):
        Settings(jwt_secret="x" * 32, command_read_concurrency=0)


def test_registered_retry_policies_default_safe_and_fail_closed():
    from dataclasses import replace
    from app.services.command_tools import TOOLS

    assert TOOLS["count_fdrs"].idempotent is True
    assert TOOLS["count_fdrs"].retry_policy["max_attempts"] == 2
    assert TOOLS["count_fdrs"].retry_policy["retry_on"] == ["timeout", "connection"]
    assert TOOLS["recheck_document"].idempotent is False
    assert TOOLS["recheck_document"].retry_policy["max_attempts"] == 1
    with pytest.raises(ValueError, match="idempotent"):
        replace(
            TOOLS["recheck_document"],
            name="unsafe_retry",
            retry_policy={"max_attempts": 2, "retry_on": ["timeout"]},
        )
    safe_retry = replace(
        TOOLS["recheck_document"],
        name="declared_idempotent_retry",
        idempotent=True,
        retry_policy={"max_attempts": 2, "retry_on": ["timeout"]},
    )
    assert safe_retry.retry_policy["max_attempts"] == 2


@pytest.mark.asyncio
async def test_orchestrator_does_not_retry_pending_task_with_failed_dependency():
    called = {"execute": 0, "aggregate": 0}

    async def research(_command_id):
        return {}

    async def execute(_command_id):
        called["execute"] += 1

    async def get_tasks(_command_id):
        return [
            {"task_id": "first", "status": "failed", "dependencies": [], "result": None},
            {"task_id": "second", "status": "pending", "dependencies": ["first"], "result": None},
        ]

    async def aggregate(_command_id):
        called["aggregate"] += 1
        return {}

    graph = build_command_agent_graph(
        tool_registry={"read_records": ReadTool()},
        research=research,
        execute_ready=execute,
        get_tasks=get_tasks,
        aggregate=aggregate,
    ).compile()
    await graph.ainvoke({
        "command_id": 123,
        "plan": {"actions": [
            {"task_id": "first", "tool": "read_records", "depends_on_tasks": []},
            {"task_id": "second", "tool": "read_records", "depends_on_tasks": ["first"]},
        ]},
    })
    # One executor pass is part of the fixed workflow; the failed dependency
    # must not cause a second pass from the reviewer routing loop.
    assert called == {"execute": 1, "aggregate": 1}


@pytest.mark.asyncio
async def test_reviewer_can_schedule_one_bounded_recovery_pass():
    task = {
        "task_id": "safe-read", "status": "failed", "dependencies": [],
        "result": None, "retry_count": 0,
    }
    called = {"execute": 0, "retry": 0, "aggregate": 0}

    async def research(_command_id):
        return {}

    async def execute(_command_id):
        called["execute"] += 1
        if called["execute"] == 1:
            task.update(status="failed", result=None, error="transient", retry_count=0)
        else:
            task.update(status="succeeded", result={"records": []}, error=None, retry_count=1)

    async def get_tasks(_command_id):
        return [dict(task)]

    async def retry_failed(_command_id):
        called["retry"] += 1
        task.update(status="pending", error=None, retry_count=1)
        return {"retried_task_ids": ["safe-read"]}

    async def aggregate(_command_id):
        called["aggregate"] += 1
        return {}

    graph = build_command_agent_graph(
        tool_registry={"read_records": ReadTool()},
        research=research,
        execute_ready=execute,
        get_tasks=get_tasks,
        aggregate=aggregate,
        retry_failed=retry_failed,
    ).compile()
    await graph.ainvoke({
        "command_id": 124,
        "plan": {"actions": [
            {"task_id": "safe-read", "tool": "read_records", "depends_on_tasks": []},
        ]},
    })
    assert called == {"execute": 2, "retry": 1, "aggregate": 1}


@pytest.mark.asyncio
async def test_native_send_fanout_executes_four_independent_tasks():
    tasks = [
        {"task_id": f"task-{index}", "status": "pending",
         "dependencies": [], "result": None}
        for index in range(1, 5)
    ]
    executed = []

    async def research(_command_id):
        return {}

    async def execute_ready(_command_id):
        return {}

    async def execute_task(_command_id, task_id):
        executed.append(task_id)
        task = next(item for item in tasks if item["task_id"] == task_id)
        task.update(status="succeeded", result={"records": []})
        return {"task_id": task_id}

    async def get_tasks(_command_id):
        return [dict(task) for task in tasks]

    async def aggregate(_command_id):
        return {"tasks": await get_tasks(_command_id)}

    graph = build_command_agent_graph(
        tool_registry={"read_records": ReadTool()},
        research=research,
        execute_ready=execute_ready,
        execute_task=execute_task,
        get_tasks=get_tasks,
        aggregate=aggregate,
    ).compile()
    await graph.ainvoke({
        "command_id": 126,
        "plan": {"actions": [
            {"task_id": f"task-{index}", "tool": "read_records",
             "depends_on_tasks": []}
            for index in range(1, 5)
        ]},
    })
    assert sorted(executed) == [f"task-{index}" for index in range(1, 5)]


@pytest.mark.asyncio
async def test_specialized_executor_reviewer_subgraphs():
    from app.agents.executor.graph import build_executor_graph
    from app.agents.reviewer.graph import build_reviewer_graph

    async def execute_task(command_id, task_id):
        return {"command_id": command_id, "task_id": task_id}

    executor = build_executor_graph()
    executor_result = await executor.ainvoke({
        "command_id": 127,
        "task": {"task_id": "task-1"},
        "execute_task": execute_task,
    })
    assert executor_result["result"]["task_id"] == "task-1"

    reviewer = build_reviewer_graph()
    reviewed = await reviewer.ainvoke({
        "tasks": [{
            "task_id": "task-1", "status": "succeeded",
            "result": {"records": []},
        }],
    })
    assert reviewed["decision"]["accepted"] is True


@pytest.mark.asyncio
async def test_checkpointed_graph_resumes_from_next_node_after_worker_interruption():
    from typing_extensions import TypedDict
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from app.agents.orchestrator.graph import invoke_or_resume

    class State(TypedDict, total=False):
        events: list[str]

    graph = StateGraph(State)

    async def first(_state):
        return {"events": ["first"]}

    async def second(state):
        return {"events": [*state["events"], "second"]}

    graph.add_node("first", first)
    graph.add_node("second", second)
    graph.add_edge(START, "first")
    graph.add_edge("first", "second")
    graph.add_edge("second", END)
    compiled = graph.compile(checkpointer=MemorySaver(), interrupt_after=["first"])
    config = {"configurable": {"thread_id": "resume-test"}}
    await compiled.ainvoke({"events": []}, config=config)
    assert (await compiled.aget_state(config)).next == ("second",)
    result = await invoke_or_resume(compiled, {"events": ["must-not-restart"]}, config)
    assert result["events"] == ["first", "second"]


@pytest.mark.asyncio
async def test_sensitive_command_graph_interrupts_then_resumes_only_after_approval():
    from langgraph.checkpoint.memory import MemorySaver
    from app.agents.orchestrator.graph import (
        build_command_agent_graph, invoke_or_resume,
    )

    calls = {"research": 0, "execute": 0, "aggregate": 0}
    task = {
        "task_id": "read", "status": "pending", "dependencies": [],
        "result": None, "error": None,
    }

    async def research(_command_id):
        calls["research"] += 1
        return {}

    async def execute(_command_id):
        calls["execute"] += 1
        task.update(status="succeeded", result={"records": []})

    async def get_tasks(_command_id):
        return [dict(task)]

    async def aggregate(_command_id):
        calls["aggregate"] += 1
        return {}

    graph = build_command_agent_graph(
        tool_registry={"read_records": ReadTool()},
        research=research,
        execute_ready=execute,
        get_tasks=get_tasks,
        aggregate=aggregate,
    ).compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "approval-interrupt-test"}}
    initial = {
        "command_id": 125,
        "plan": {"plan_hash": "confirmed-hash", "actions": [
            {"task_id": "read", "tool": "read_records", "depends_on_tasks": []},
        ]},
        "approval_required": True,
        "approval_granted": False,
    }
    paused = await invoke_or_resume(graph, initial, config)
    snapshot = await graph.aget_state(config)
    assert snapshot.next == ("approval_gate",)
    assert any(task.interrupts for task in snapshot.tasks)
    assert paused["stage"] == "planned"
    assert calls == {"research": 0, "execute": 0, "aggregate": 0}

    await invoke_or_resume(
        graph, initial, config,
        resume_value={"approved": True, "plan_hash": "confirmed-hash"},
    )
    assert calls == {"research": 1, "execute": 1, "aggregate": 1}

    bad_config = {"configurable": {"thread_id": "approval-wrong-hash-test"}}
    await invoke_or_resume(graph, initial, bad_config)
    with pytest.raises(ValueError, match="not approved"):
        await invoke_or_resume(
            graph, initial, bad_config,
            resume_value={"approved": True, "plan_hash": "stale-hash"},
        )
