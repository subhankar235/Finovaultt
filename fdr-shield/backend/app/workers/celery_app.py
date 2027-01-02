"""Celery application + beat schedule."""

from celery import Celery
from celery.schedules import crontab
import asyncio
import sys
from kombu import Exchange, Queue


from app.core.config import get_settings
settings=get_settings()
celery_app = Celery('fdr_shield',broker=settings.redis_url,backend=settings.redis_url,include=['app.workers.tasks_verification','app.workers.tasks_maturity','app.workers.tasks_workflow','app.workers.tasks_commands','app.workers.tasks_audit','app.workers.tasks_ml','app.workers.tasks_schedules'])


celery_app.conf.task_always_eager=settings.celery_task_always_eager
celery_app.conf.task_eager_propagates=True
celery_app.conf.task_acks_late=True
celery_app.conf.task_reject_on_worker_lost=True
celery_app.conf.worker_cancel_long_running_tasks_on_connection_loss=True
celery_app.conf.worker_prefetch_multiplier=1
celery_app.conf.broker_connection_retry=True
celery_app.conf.broker_connection_retry_on_startup=True
celery_app.conf.broker_connection_max_retries=None
celery_app.conf.task_default_queue='maintenance'
task_exchange = Exchange('celery', type='direct')
celery_app.conf.task_default_exchange = task_exchange.name
celery_app.conf.task_default_exchange_type = task_exchange.type
celery_app.conf.task_default_routing_key = 'maintenance'
celery_app.conf.task_queues=(
    Queue('workflows', exchange=task_exchange, routing_key='workflows'),
    Queue('commands', exchange=task_exchange, routing_key='commands'),
    Queue('emails', exchange=task_exchange, routing_key='emails'),
    Queue('maintenance', exchange=task_exchange, routing_key='maintenance'),
)
celery_app.conf.task_routes={
    # Verification workflow execution gets its own queue so periodic/email
    # backlogs can never starve interactive FDR verification.
    'app.workers.tasks_workflow.process_workflow': {'queue': 'workflows', 'routing_key': 'workflows'},
    'app.workers.tasks_verification.run_verification_pipeline': {'queue': 'workflows', 'routing_key': 'workflows'},
    'app.workers.tasks_commands.process_command': {'queue': 'commands', 'routing_key': 'commands'},
    'app.workers.tasks_schedules.process_scheduled_execution': {'queue': 'commands', 'routing_key': 'commands'},
    'app.workers.tasks_schedules.dispatch_due_schedules': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_schedules.reconcile_scheduled_executions': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_schedules.dispatch_scheduled_emails': {'queue': 'emails', 'routing_key': 'emails'},
    'app.workers.tasks_workflow.dispatch_outbox': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_workflow.recover_expired_leases': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_commands.recover_expired_commands': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_maturity.scan_maturities': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_ml.capture_operations_snapshot': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_ml.reconcile_stale_training_jobs': {'queue': 'maintenance', 'routing_key': 'maintenance'},
    'app.workers.tasks_audit.export_audit_snapshot': {'queue': 'maintenance', 'routing_key': 'maintenance'},
}
celery_app.conf.timezone=settings.rules_default_tz
celery_app.conf.enable_utc=True
def run_async_task(coroutine):
    """Run one async task and dispose pooled connections before its event loop closes."""
    from app.core.database import engine
    async def execute():
        try: return await coroutine
        finally: await engine.dispose()
    if sys.platform == 'win32':
        return asyncio.run(execute(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(execute())
celery_app.conf.beat_schedule={
    'daily-maturity-scan':{'task':'app.workers.tasks_maturity.scan_maturities','schedule':crontab(hour=2,minute=0)},
    'dispatch-transactional-outbox':{'task':'app.workers.tasks_workflow.dispatch_outbox','schedule':5.0},
    'recover-expired-command-leases':{'task':'app.workers.tasks_commands.recover_expired_commands','schedule':15.0},
    'dispatch-due-schedules':{'task':'app.workers.tasks_schedules.dispatch_due_schedules','schedule':5.0},
    'reconcile-scheduled-executions':{'task':'app.workers.tasks_schedules.reconcile_scheduled_executions','schedule':5.0},
    'dispatch-scheduled-email':{'task':'app.workers.tasks_schedules.dispatch_scheduled_emails','schedule':5.0},
    'recover-expired-workflow-leases':{'task':'app.workers.tasks_workflow.recover_expired_leases','schedule':30.0},
    'capture-operations-ml-snapshot':{'task':'app.workers.tasks_ml.capture_operations_snapshot','schedule':900.0},
    'reconcile-stale-internal-training-jobs':{'task':'app.workers.tasks_ml.reconcile_stale_training_jobs','schedule':300.0},
    'weekly-audit-chain-export':{'task':'app.workers.tasks_audit.export_audit_snapshot','schedule':crontab(day_of_week='sunday',hour=3,minute=30)},
}
