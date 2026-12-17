from app.workers.celery_app import celery_app


def test_workflow_and_command_queues_have_distinct_routing_keys():
    queues = celery_app.conf.task_queues
    by_name = {queue.name: queue for queue in queues}

    assert set(by_name) == {'celery', 'commands', 'emails'}
    assert by_name['celery'].routing_key == 'celery'
    assert by_name['commands'].routing_key == 'commands'
    assert by_name['emails'].routing_key == 'emails'
    assert by_name['celery'].exchange.name == by_name['commands'].exchange.name
    assert by_name['celery'].exchange.type == 'direct'


def test_async_tasks_route_to_their_consuming_queue():
    routes = celery_app.conf.task_routes

    assert routes['app.workers.tasks_workflow.process_workflow']['queue'] == 'celery'
    assert routes['app.workers.tasks_workflow.process_workflow']['routing_key'] == 'celery'
    assert routes['app.workers.tasks_commands.process_command']['queue'] == 'commands'
    assert routes['app.workers.tasks_schedules.dispatch_scheduled_emails']['queue'] == 'emails'


def test_worker_reconnect_configuration_preserves_late_ack_recovery():
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_cancel_long_running_tasks_on_connection_loss is True
    assert celery_app.conf.broker_connection_retry_on_startup is True
    assert celery_app.conf.broker_connection_max_retries is None
