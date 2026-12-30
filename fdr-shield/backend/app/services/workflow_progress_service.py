"""Live verification progress and time-remaining estimate for a workflow.

Progress is derived from the immutable ``workflow_node_executions`` audit rows
and the fixed node order in ``app.workflows.definition``. No new table is
needed: each workflow instance already belongs to one execution version, so
its node executions describe the current run.
"""
from datetime import datetime, timezone

from app.workflows.definition import LEGACY_START_NODE, LEGACY_WORKFLOW_VERSION, NODES

# Fallback seconds per node when this workflow has no completed node history.
DEFAULT_NODE_SECONDS = {
    'get_fdr_context': 1,
    'retrieve_document': 3,
    'extract_document': 10,
    'validate_fields': 1,
    'detect_discrepancies': 1,
    'verify_bank': 6,
    'evaluate_policy': 1,
    'persist_result': 1,
    'route_case': 1,
}
LEGACY_ORDER = [LEGACY_START_NODE, 'validate_fields', 'route_case']
ACTIVE_STATES = {'not_started', 'running', 'retrying'}
WAITING_CORRECTION_LIFECYCLES = {'correction_required', 'awaiting_institution'}
FAILED_STATES = {'failed', 'blocked', 'cancelled'}


def node_order(workflow_version: str | None) -> list[str]:
    if workflow_version == LEGACY_WORKFLOW_VERSION:
        return list(LEGACY_ORDER)
    return list(NODES)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def build_progress(workflow, node_rows, worker_busy: bool = False) -> dict:
    """Build the ``progress`` object for GET /verification/{fdr_id}/report."""
    order = node_order(getattr(workflow, 'workflow_version', None))
    total_steps = len(order)
    rows = list(node_rows or [])

    succeeded = {}
    for row in rows:
        if row.status == 'succeeded':
            succeeded[row.node_key] = row

    completed_steps = sum(1 for key in order if key in succeeded)
    execution_state = getattr(workflow, 'execution_state', None) or 'not_started'
    lifecycle_state = getattr(workflow, 'lifecycle_state', None)
    current_node = getattr(workflow, 'current_node', None)

    if execution_state == 'waiting_human':
        status = 'waiting_human'
    elif execution_state == 'completed':
        status = 'completed'
    elif execution_state in FAILED_STATES:
        status = 'failed'
    elif execution_state == 'waiting_event' and lifecycle_state in WAITING_CORRECTION_LIFECYCLES:
        status = 'waiting_correction'
    else:
        status = 'running'

    if status in {'waiting_human', 'completed', 'waiting_correction'}:
        current_step = total_steps
        percent = 100
    elif status == 'failed':
        if current_node in order:
            current_step = order.index(current_node) + 1
        else:
            current_step = max(1, completed_steps)
        percent = round(current_step / total_steps * 100) if total_steps else 0
    else:
        if current_node in order and current_node not in succeeded:
            current_step = order.index(current_node) + 1
        else:
            # Current node is None (not claimed yet) or already finished.
            current_step = min(total_steps, completed_steps + (1 if completed_steps < total_steps else 0))
        percent = round(current_step / total_steps * 100) if total_steps else 0
    percent = max(0, min(100, percent))

    # Rolling average of completed node durations for this run.
    durations = [row.duration_ms for row in succeeded.values() if row.duration_ms is not None]
    remaining_nodes = [key for key in order if key not in succeeded]
    if status in {'waiting_human', 'completed', 'waiting_correction'}:
        estimated_remaining_ms = 0
    elif durations:
        average_ms = sum(durations) / len(durations)
        estimated_remaining_ms = int(average_ms * len(remaining_nodes))
    else:
        estimated_remaining_ms = int(sum(
            DEFAULT_NODE_SECONDS.get(key, 2) * 1000 for key in remaining_nodes
        ))

    if status == 'waiting_human':
        message = 'Waiting for AICTE Official review'
    elif status == 'completed':
        message = 'Verification complete'
    elif status == 'waiting_correction':
        message = 'Waiting for corrected scan from institution'
    elif status == 'failed':
        message = 'Verification failed — tap Retry'
    elif execution_state == 'running' and not worker_busy:
        message = 'Resuming verification'
    elif current_step <= 0 or completed_steps == 0:
        message = 'Verification queued'
    else:
        message = 'Verification in progress'

    latest_any = max(rows, key=lambda row: row.id) if rows else None
    last_node_status = latest_any.status if latest_any is not None else None

    failed_row = None
    if status == 'failed':
        failed_row = next(
            (row for row in sorted(rows, key=lambda row: row.id, reverse=True)
             if row.status == 'failed'),
            latest_any,
        )

    return {
        'status': status,
        'workflow_id': getattr(workflow, 'id', None),
        'current_step': current_step,
        'total_steps': total_steps,
        'completed_steps': completed_steps,
        'current_node': current_node or (failed_row.node_key if failed_row else None),
        'percent': percent,
        'started_at': _iso(getattr(workflow, 'created_at', None)),
        'estimated_remaining_ms': estimated_remaining_ms,
        'last_node_status': failed_row.status if failed_row else last_node_status,
        'lifecycle_state': lifecycle_state,
        'execution_state': execution_state,
        'worker_busy': worker_busy,
        'message': message,
    }
