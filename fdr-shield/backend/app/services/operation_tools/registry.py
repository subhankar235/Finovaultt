"""Operation Agent tool registry.

Defines all recovery and investigation tools available to the Operation Agent.
Tools are registered with structured metadata including:
- Name, description, category
- Input/output JSON schemas
- Required permissions and risk level
- Confirmation requirements
- Timeout and retry policy
- Idempotency policy

The Operation Agent discovers tools dynamically from this registry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class OperationToolMetadata:
    """Structured metadata for an Operation Agent tool."""

    name: str
    description: str
    category: str  # 'investigation' | 'recovery' | 'verification' | 'governance'
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_roles: list[str] = field(default_factory=list)
    risk_level: str = 'low'  # 'read_only' | 'low' | 'medium' | 'high'
    confirmation_required: bool = False
    timeout_seconds: int = 30
    retry_policy: str = 'none'  # 'none' | 'bounded' | 'idempotent'
    idempotency_policy: str = 'none'  # 'none' | 'per_call' | 'per_operation'
    enabled: bool = True
    available_to_admin: bool = True
    side_effect_class: str = 'none'  # 'none' | 'persisted_draft' | 'business_state_change' | 'destructive'


# Category A — Investigation tools (read-only)
INVESTIGATION_TOOLS: dict[str, OperationToolMetadata] = {
    'get_incident_details': OperationToolMetadata(
        name='get_incident_details',
        description='Retrieve complete incident record including severity, affected components, and timeline.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'incident_id': {'type': 'string', 'description': 'Incident identifier'},
            },
            'required': ['incident_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'incident_id': {'type': 'string'},
                'severity': {'type': 'string'},
                'affected_components': {'type': 'array'},
                'timeline': {'type': 'array'},
                'first_observed': {'type': 'string'},
                'last_observed': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_incident_history': OperationToolMetadata(
        name='get_incident_history',
        description='Retrieve history of related incidents and previous recovery attempts.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'incident_id': {'type': 'string', 'description': 'Incident identifier'},
                'lookback_days': {'type': 'integer', 'default': 30},
            },
            'required': ['incident_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'related_incidents': {'type': 'array'},
                'previous_recoveries': {'type': 'array'},
                'patterns': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_monitoring_evidence': OperationToolMetadata(
        name='get_monitoring_evidence',
        description='Retrieve Monitoring Agent observations for an incident.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'incident_id': {'type': 'string', 'description': 'Incident identifier'},
                'lookback_hours': {'type': 'integer', 'default': 24},
            },
            'required': ['incident_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'metrics': {'type': 'object'},
                'breaches': {'type': 'array'},
                'alerts': {'type': 'array'},
                'observations': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_related_incidents': OperationToolMetadata(
        name='get_related_incidents',
        description='Find incidents related by component, time, or error pattern.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'component': {'type': 'string', 'description': 'Component name'},
                'error_pattern': {'type': 'string', 'description': 'Error pattern to match'},
                'time_window_hours': {'type': 'integer', 'default': 24},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'incidents': {'type': 'array'},
                'correlation_score': {'type': 'number'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_service_health': OperationToolMetadata(
        name='get_service_health',
        description='Check health of a backend service (API, worker, scheduler).',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string', 'description': 'Service name (api, worker, beat, scheduler)'},
            },
            'required': ['service'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string'},
                'healthy': {'type': 'boolean'},
                'details': {'type': 'object'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_api_health': OperationToolMetadata(
        name='get_api_health',
        description='Check FastAPI backend health and responsiveness.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'healthy': {'type': 'boolean'},
                'response_time_ms': {'type': 'number'},
                'endpoints': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_backend_health': OperationToolMetadata(
        name='get_backend_health',
        description='Check overall backend system health.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'healthy': {'type': 'boolean'},
                'components': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_worker_health': OperationToolMetadata(
        name='get_worker_health',
        description='Check Celery worker health and queue subscription.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'worker_name': {'type': 'string', 'description': 'Worker name (optional, all if omitted)'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'workers': {'type': 'array'},
                'queues': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_celery_queue_status': OperationToolMetadata(
        name='get_celery_queue_status',
        description='Check Celery queue depth and task status.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'queue_name': {'type': 'string', 'description': 'Queue name (celery, commands, emails)'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'queue': {'type': 'string'},
                'depth': {'type': 'integer'},
                'active_tasks': {'type': 'array'},
                'scheduled_tasks': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_failed_tasks': OperationToolMetadata(
        name='get_failed_tasks',
        description='Retrieve failed task executions from workflow nodes and outbox.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 50},
                'task_type': {'type': 'string', 'description': 'Filter by task type'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'failed_tasks': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_stuck_tasks': OperationToolMetadata(
        name='get_stuck_tasks',
        description='Retrieve stuck tasks (expired leases or no progress past SLA).',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'sla_hours': {'type': 'integer', 'default': 2},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'stuck_tasks': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_task_execution_history': OperationToolMetadata(
        name='get_task_execution_history',
        description='Retrieve execution history for a specific task or workflow.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'task_id': {'type': 'string', 'description': 'Task identifier'},
                'workflow_id': {'type': 'integer', 'description': 'Workflow instance ID'},
                'limit': {'type': 'integer', 'default': 50},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'executions': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_database_health': OperationToolMetadata(
        name='get_database_health',
        description='Check PostgreSQL/Neon database connectivity and health.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'healthy': {'type': 'boolean'},
                'connection_pool': {'type': 'object'},
                'replication_lag_ms': {'type': 'number'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_database_connection_status': OperationToolMetadata(
        name='get_database_connection_status',
        description='Check database connection pool status and active connections.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'active_connections': {'type': 'integer'},
                'max_connections': {'type': 'integer'},
                'pool_utilization': {'type': 'number'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_redis_health': OperationToolMetadata(
        name='get_redis_health',
        description='Check Redis connectivity and health.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'healthy': {'type': 'boolean'},
                'connected_clients': {'type': 'integer'},
                'memory_usage': {'type': 'object'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_external_service_health': OperationToolMetadata(
        name='get_external_service_health',
        description='Check external service health (OCR, bank API, LLM provider).',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string', 'description': 'External service name'},
            },
            'required': ['service'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string'},
                'healthy': {'type': 'boolean'},
                'response_time_ms': {'type': 'number'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_application_logs': OperationToolMetadata(
        name='get_application_logs',
        description='Retrieve application logs for error analysis.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string', 'description': 'Service name'},
                'level': {'type': 'string', 'default': 'ERROR'},
                'lookback_hours': {'type': 'integer', 'default': 24},
                'limit': {'type': 'integer', 'default': 100},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'logs': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'search_error_logs': OperationToolMetadata(
        name='search_error_logs',
        description='Search error logs by pattern or error code.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'pattern': {'type': 'string', 'description': 'Search pattern'},
                'error_code': {'type': 'string', 'description': 'Error code to match'},
                'lookback_hours': {'type': 'integer', 'default': 24},
                'limit': {'type': 'integer', 'default': 100},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'matches': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_trace_details': OperationToolMetadata(
        name='get_trace_details',
        description='Retrieve distributed trace details for a request.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'trace_id': {'type': 'string', 'description': 'Trace identifier'},
            },
            'required': ['trace_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'trace_id': {'type': 'string'},
                'spans': {'type': 'array'},
                'duration_ms': {'type': 'number'},
                'errors': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_recent_deployments': OperationToolMetadata(
        name='get_recent_deployments',
        description='Retrieve recent deployment history and changes.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'lookback_days': {'type': 'integer', 'default': 7},
                'service': {'type': 'string', 'description': 'Service name filter'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'deployments': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_operation_history': OperationToolMetadata(
        name='get_operation_history',
        description='Retrieve previous operations and their outcomes for pattern matching.',
        category='investigation',
        input_schema={
            'type': 'object',
            'properties': {
                'incident_type': {'type': 'string', 'description': 'Type of incident'},
                'lookback_days': {'type': 'integer', 'default': 30},
                'limit': {'type': 'integer', 'default': 50},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'operations': {'type': 'array'},
                'successful_recoveries': {'type': 'array'},
                'failed_recoveries': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
}

# Category B — Recovery tools (state-changing)
RECOVERY_TOOLS: dict[str, OperationToolMetadata] = {
    'retry_failed_task': OperationToolMetadata(
        name='retry_failed_task',
        description='Retry a failed task execution with idempotency protection.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'task_id': {'type': 'string', 'description': 'Task identifier to retry'},
                'workflow_id': {'type': 'integer', 'description': 'Workflow instance ID'},
            },
            'required': ['task_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'retried': {'type': 'boolean'},
                'new_attempt_id': {'type': 'integer'},
                'status': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=True,
        timeout_seconds=60,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'recover_stuck_task': OperationToolMetadata(
        name='recover_stuck_task',
        description='Recover a stuck task by releasing expired lease and requeueing.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'workflow_id': {'type': 'integer', 'description': 'Workflow instance ID'},
                'force': {'type': 'boolean', 'default': False},
            },
            'required': ['workflow_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered': {'type': 'boolean'},
                'workflow_id': {'type': 'integer'},
                'previous_state': {'type': 'string'},
                'new_state': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=True,
        timeout_seconds=60,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'recover_expired_task_lease': OperationToolMetadata(
        name='recover_expired_task_lease',
        description='Recover tasks with expired worker leases.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'queue_name': {'type': 'string', 'default': 'celery'},
                'limit': {'type': 'integer', 'default': 50},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered_count': {'type': 'integer'},
                'tasks': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=False,
        timeout_seconds=120,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'retry_failed_notification': OperationToolMetadata(
        name='retry_failed_notification',
        description='Retry a failed notification delivery attempt.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'attempt_id': {'type': 'integer', 'description': 'Notification delivery attempt ID'},
            },
            'required': ['attempt_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'retried': {'type': 'boolean'},
                'attempt_id': {'type': 'integer'},
                'status': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='low',
        confirmation_required=False,
        timeout_seconds=30,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'recover_failed_scheduled_job': OperationToolMetadata(
        name='recover_failed_scheduled_job',
        description='Recover a failed scheduled job execution.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'scheduled_execution_id': {'type': 'integer', 'description': 'Scheduled execution ID'},
            },
            'required': ['scheduled_execution_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered': {'type': 'boolean'},
                'execution_id': {'type': 'integer'},
                'status': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=True,
        timeout_seconds=60,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'requeue_eligible_task': OperationToolMetadata(
        name='requeue_eligible_task',
        description='Requeue an eligible dead-letter outbox event.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'outbox_id': {'type': 'integer', 'description': 'Outbox event ID'},
            },
            'required': ['outbox_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'requeued': {'type': 'boolean'},
                'outbox_id': {'type': 'integer'},
                'status': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=True,
        timeout_seconds=30,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'recover_worker_execution': OperationToolMetadata(
        name='recover_worker_execution',
        description='Recover worker execution by clearing stale leases and reassigning tasks.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'worker_identity': {'type': 'string', 'description': 'Worker identity to recover'},
                'queue_name': {'type': 'string', 'default': 'celery'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered': {'type': 'boolean'},
                'worker': {'type': 'string'},
                'tasks_reassigned': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='high',
        confirmation_required=True,
        timeout_seconds=120,
        retry_policy='none',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
    'recover_queue_processing': OperationToolMetadata(
        name='recover_queue_processing',
        description='Recover queue processing by dispatching pending outbox events.',
        category='recovery',
        input_schema={
            'type': 'object',
            'properties': {
                'queue_name': {'type': 'string', 'default': 'celery'},
                'limit': {'type': 'integer', 'default': 100},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'dispatched_count': {'type': 'integer'},
                'queue': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=False,
        timeout_seconds=120,
        retry_policy='bounded',
        idempotency_policy='per_call',
        side_effect_class='business_state_change',
    ),
}

# Category C — Verification tools (read-only verification)
VERIFICATION_TOOLS: dict[str, OperationToolMetadata] = {
    'verify_service_recovery': OperationToolMetadata(
        name='verify_service_recovery',
        description='Verify that a service has recovered after a recovery action.',
        category='verification',
        input_schema={
            'type': 'object',
            'properties': {
                'service': {'type': 'string', 'description': 'Service name to verify'},
                'check_duration_seconds': {'type': 'integer', 'default': 30},
            },
            'required': ['service'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered': {'type': 'boolean'},
                'service': {'type': 'string'},
                'health_checks': {'type': 'array'},
                'evidence': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
        timeout_seconds=60,
    ),
    'verify_database_connectivity': OperationToolMetadata(
        name='verify_database_connectivity',
        description='Verify database connectivity and query execution.',
        category='verification',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'connected': {'type': 'boolean'},
                'query_time_ms': {'type': 'number'},
                'evidence': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
        timeout_seconds=30,
    ),
    'verify_redis_connectivity': OperationToolMetadata(
        name='verify_redis_connectivity',
        description='Verify Redis connectivity and basic operations.',
        category='verification',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'connected': {'type': 'boolean'},
                'ping_time_ms': {'type': 'number'},
                'evidence': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
        timeout_seconds=30,
    ),
    'verify_api_recovery': OperationToolMetadata(
        name='verify_api_recovery',
        description='Verify API recovery by making test requests to key endpoints.',
        category='verification',
        input_schema={
            'type': 'object',
            'properties': {
                'endpoints': {'type': 'array', 'description': 'Endpoints to verify'},
                'timeout_seconds': {'type': 'integer', 'default': 10},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recovered': {'type': 'boolean'},
                'results': {'type': 'array'},
                'evidence': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
        timeout_seconds=60,
    ),
}

# Category D — Governance tools (planning, approval, audit)
GOVERNANCE_TOOLS: dict[str, OperationToolMetadata] = {
    'discover_operation_tools': OperationToolMetadata(
        name='discover_operation_tools',
        description='Discover available operation tools from the registry.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'category': {'type': 'string', 'description': 'Filter by category'},
                'risk_level': {'type': 'string', 'description': 'Filter by risk level'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'tools': {'type': 'array'},
                'total_count': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'validate_recovery_plan': OperationToolMetadata(
        name='validate_recovery_plan',
        description='Validate a recovery plan for safety and completeness.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'plan': {'type': 'object', 'description': 'Recovery plan to validate'},
            },
            'required': ['plan'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'valid': {'type': 'boolean'},
                'errors': {'type': 'array'},
                'warnings': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'validate_tool_arguments': OperationToolMetadata(
        name='validate_tool_arguments',
        description='Validate arguments for a specific tool against its schema.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name'},
                'arguments': {'type': 'object', 'description': 'Arguments to validate'},
            },
            'required': ['tool_name', 'arguments'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'valid': {'type': 'boolean'},
                'errors': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'check_operation_permissions': OperationToolMetadata(
        name='check_operation_permissions',
        description='Check if the user has permissions for a specific operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_type': {'type': 'string', 'description': 'Type of operation'},
                'tool_name': {'type': 'string', 'description': 'Tool name'},
            },
            'required': ['operation_type'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'authorized': {'type': 'boolean'},
                'required_roles': {'type': 'array'},
                'user_roles': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'classify_operation_risk': OperationToolMetadata(
        name='classify_operation_risk',
        description='Classify the risk level of a proposed operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name'},
                'target_scope': {'type': 'string', 'description': 'Scope of the operation'},
                'side_effects': {'type': 'array', 'description': 'Expected side effects'},
            },
            'required': ['tool_name'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'risk_level': {'type': 'string'},
                'factors': {'type': 'array'},
                'requires_approval': {'type': 'boolean'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'check_approval_requirement': OperationToolMetadata(
        name='check_approval_requirement',
        description='Check if an operation requires human approval.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name'},
                'risk_level': {'type': 'string', 'description': 'Risk level'},
            },
            'required': ['tool_name'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'approval_required': {'type': 'boolean'},
                'reason': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'request_human_approval': OperationToolMetadata(
        name='request_human_approval',
        description='Request human approval for an operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
                'plan_hash': {'type': 'string', 'description': 'Plan hash for verification'},
                'tool_name': {'type': 'string', 'description': 'Tool name'},
                'tool_args': {'type': 'object', 'description': 'Tool arguments'},
                'rationale': {'type': 'string', 'description': 'Approval rationale'},
            },
            'required': ['operation_id', 'rationale'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'approval_requested': {'type': 'boolean'},
                'approval_id': {'type': 'integer'},
                'expires_at': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_approval_status': OperationToolMetadata(
        name='get_approval_status',
        description='Get the approval status for an operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
            },
            'required': ['operation_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'approved': {'type': 'boolean'},
                'decision': {'type': 'string'},
                'decided_at': {'type': 'string'},
                'decided_by': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'validate_idempotency': OperationToolMetadata(
        name='validate_idempotency',
        description='Validate idempotency key for an operation to prevent duplicates.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'idempotency_key': {'type': 'string', 'description': 'Idempotency key'},
                'operation_type': {'type': 'string', 'description': 'Type of operation'},
            },
            'required': ['idempotency_key'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'unique': {'type': 'boolean'},
                'existing_operation_id': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'get_operation_status': OperationToolMetadata(
        name='get_operation_status',
        description='Get the current status of an operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
            },
            'required': ['operation_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string'},
                'status': {'type': 'string'},
                'progress': {'type': 'object'},
                'results': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'update_operation_status': OperationToolMetadata(
        name='update_operation_status',
        description='Update the status of an operation.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
                'status': {'type': 'string', 'description': 'New status'},
                'details': {'type': 'object', 'description': 'Status details'},
            },
            'required': ['operation_id', 'status'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'updated': {'type': 'boolean'},
                'operation_id': {'type': 'string'},
                'new_status': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='medium',
        confirmation_required=False,
        side_effect_class='persisted_draft',
    ),
    'record_operation_audit': OperationToolMetadata(
        name='record_operation_audit',
        description='Record an audit event for an operation state transition.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
                'action': {'type': 'string', 'description': 'Action performed'},
                'details': {'type': 'object', 'description': 'Action details'},
                'from_status': {'type': 'string', 'description': 'Previous status'},
                'to_status': {'type': 'string', 'description': 'New status'},
            },
            'required': ['operation_id', 'action', 'to_status'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'recorded': {'type': 'boolean'},
                'audit_id': {'type': 'integer'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
    'verify_recovery_result': OperationToolMetadata(
        name='verify_recovery_result',
        description='Independently verify that a recovery action achieved its objective.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
                'step_id': {'type': 'integer', 'description': 'Step identifier to verify'},
                'verification_checks': {'type': 'array', 'description': 'Verification checks to perform'},
            },
            'required': ['operation_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'verified': {'type': 'boolean'},
                'checks_passed': {'type': 'integer'},
                'checks_failed': {'type': 'integer'},
                'evidence': {'type': 'array'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
        timeout_seconds=60,
    ),
    'generate_operation_report': OperationToolMetadata(
        name='generate_operation_report',
        description='Generate a complete operation report with evidence.',
        category='governance',
        input_schema={
            'type': 'object',
            'properties': {
                'operation_id': {'type': 'string', 'description': 'Operation identifier'},
                'include_evidence': {'type': 'boolean', 'default': True},
            },
            'required': ['operation_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'report': {'type': 'object'},
                'report_id': {'type': 'string'},
            },
        },
        required_roles=['admin'],
        risk_level='read_only',
        confirmation_required=False,
    ),
}

# Merge all categories
TOOL_REGISTRY: dict[str, OperationToolMetadata] = {}
TOOL_REGISTRY.update(INVESTIGATION_TOOLS)
TOOL_REGISTRY.update(RECOVERY_TOOLS)
TOOL_REGISTRY.update(VERIFICATION_TOOLS)
TOOL_REGISTRY.update(GOVERNANCE_TOOLS)


def get_tool_metadata(name: str) -> Optional[OperationToolMetadata]:
    """Get metadata for a registered operation tool by name."""
    return TOOL_REGISTRY.get(name)


def list_enabled_tools() -> list[str]:
    """List names of all enabled operation tools."""
    return [name for name, meta in TOOL_REGISTRY.items() if meta.enabled]


def list_tools_by_category(category: str) -> list[str]:
    """List tool names in a given category."""
    return [
        name for name, meta in TOOL_REGISTRY.items()
        if meta.category == category and meta.enabled
    ]


def list_tools_by_risk_level(risk_level: str) -> list[str]:
    """List tool names by risk level."""
    return [
        name for name, meta in TOOL_REGISTRY.items()
        if meta.risk_level == risk_level and meta.enabled
    ]


def get_tool_catalog() -> list[dict[str, Any]]:
    """Get the full tool catalog for LLM consumption."""
    catalog = []
    for name, meta in TOOL_REGISTRY.items():
        if not meta.enabled:
            continue
        catalog.append({
            'name': meta.name,
            'description': meta.description,
            'category': meta.category,
            'input_schema': meta.input_schema,
            'output_schema': meta.output_schema,
            'required_roles': meta.required_roles,
            'risk_level': meta.risk_level,
            'confirmation_required': meta.confirmation_required,
            'timeout_seconds': meta.timeout_seconds,
            'retry_policy': meta.retry_policy,
            'idempotency_policy': meta.idempotency_policy,
            'side_effect_class': meta.side_effect_class,
        })
    return catalog


# Tool handler type
ToolHandler = Callable[..., Any]

_TOOL_HANDLERS: dict[str, ToolHandler] = {}


def register_tool_handler(name: str, handler: ToolHandler) -> None:
    """Register an async tool handler."""
    _TOOL_HANDLERS[name] = handler


def get_tool_handler(name: str) -> Optional[ToolHandler]:
    """Get a registered tool handler by name."""
    return _TOOL_HANDLERS.get(name)
