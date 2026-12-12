"""Deterministic reviewer for persisted task evidence and goal coverage."""
from app.agents.shared.schemas import ReviewerDecision


def review_tasks(tasks: list[dict]) -> dict:
    succeeded = [task.get("task_id", "") for task in tasks if task.get("status") == "succeeded"
                 and isinstance(task.get("result"), dict)]
    unsuccessful = [task.get("task_id", "") for task in tasks if task.get("task_id") not in succeeded]
    feedback = []
    if unsuccessful:
        feedback.append("Some planned tasks lack a persisted, validated successful result.")
    return ReviewerDecision(
        accepted=not unsuccessful,
        complete=bool(tasks) and not unsuccessful,
        feedback=feedback,
        successful_task_ids=succeeded,
        unsuccessful_task_ids=unsuccessful,
    ).model_dump()
