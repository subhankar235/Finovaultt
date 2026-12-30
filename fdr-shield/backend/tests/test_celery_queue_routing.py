from app.workers.celery_app import celery_app


def test_workflow_and_command_queues_have_distinct_routing_keys():
    queues = celery_app.conf.task_queues
    by_name = {queue.name: queue for queue in queues}

    assert set(by_name) == {'workflows', 'commands', 'emails', 'maintenance'}
    for name in by_name:
        assert by_name[name].routing_key == name
        assert by_name[name].exchange.name == 'celery'
        assert by_name[name].exchange.type == 'direct'
    assert celery_app.conf.task_default_queue == 'maintenance'


def test_async_tasks_route_to_their_consuming_queue():
    routes = celery_app.conf.task_routes

    assert routes['app.workers.tasks_workflow.process_workflow']['queue'] == 'workflows'
    assert routes['app.workers.tasks_workflow.process_workflow']['routing_key'] == 'workflows'
    assert routes['app.workers.tasks_commands.process_command']['queue'] == 'commands'
    assert routes['app.workers.tasks_schedules.dispatch_scheduled_emails']['queue'] == 'emails'
    # Periodic outbox/recovery work must never compete with interactive
    # verification nodes for worker capacity.
    assert routes['app.workers.tasks_workflow.dispatch_outbox']['queue'] == 'maintenance'
    assert routes['app.workers.tasks_workflow.recover_expired_leases']['queue'] == 'maintenance'
    assert routes['app.workers.tasks_schedules.dispatch_due_schedules']['queue'] == 'maintenance'


def test_worker_reconnect_configuration_preserves_late_ack_recovery():
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_cancel_long_running_tasks_on_connection_loss is True
    assert celery_app.conf.broker_connection_retry_on_startup is True
    assert celery_app.conf.broker_connection_max_retries is None
