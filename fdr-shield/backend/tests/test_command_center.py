import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from sqlalchemy.pool import StaticPool
import pytest
from app.core.database import Base
from app.core.enums import Role,ExecutionState,LifecycleState,AuthorizationState
from app.core.exceptions import InvalidStateTransition,NotFound,PermissionDenied
from app.models import Discrepancy,FDR,Institution,User
from app.models.workflow import CommandExecution,ExceptionItem,OutboxEvent,WorkflowInstance
from app.services.command_service import interpret,confirm,_interpret_text
from app.services.command_service import _registered_tool_catalog


def test_command_interpreter_allowlists_intents_scopes_case_refs_and_confirms_writes():
    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            one=Institution(aicte_id='AICTE-CMD-1',name='North College',state='Delhi',head_name='P1',
                contact_email='north@example.test',contact_phone='9000000011',status='active')
            two=Institution(aicte_id='AICTE-CMD-2',name='South College',state='Tamil Nadu',head_name='P2',
                contact_email='south@example.test',contact_phone='9000000012',status='active')
            session.add_all([one,two]);await session.flush()
            institution_user=User(email='north-user@example.test',full_name='North User',password_hash='x',
                role=Role.INSTITUTION.value,institution_id=one.id,status='active',is_active=True)
            official=User(email='cmd-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            admin=User(email='cmd-admin@example.test',full_name='Admin',password_hash='x',
                role=Role.ADMIN.value,status='active',is_active=True)
            session.add_all([institution_user,official,admin]);await session.flush()
            fdr=FDR(institution_id=two.id,fdr_number='FDR-1024',bank_name='SBI',branch='Main',amount=100,
                issue_date=date.today(),maturity_date=date.today()+timedelta(days=20),status='submitted',
                trust_badge='self_declared',declared_data={})
            session.add(fdr);await session.flush()
            wf=WorkflowInstance(fdr_id=fdr.id,institution_id=two.id,workflow_version='v1',execution_version=1,
                lifecycle_state=LifecycleState.SUBMITTED.value,execution_state=ExecutionState.NOT_STARTED.value,
                authorization_state=AuthorizationState.NOT_REQUIRED.value)
            session.add(wf);await session.commit()
            with pytest.raises(NotFound):
                await interpret(session,institution_user,'Explain why FDR-1024 is blocked','institution-cmd-key-1')
            with pytest.raises(InvalidStateTransition,match='Bulk release/refund approvals are unsupported'):
                await interpret(session,official,'Approve release for all FDRs','official-cmd-key-1')
            read_command,plan=await interpret(session,official,'Find FDRs maturing within 30 days','official-cmd-key-2')
            assert plan['intent']=='find_maturing' and plan['resolved_targets'][0]['fdr_number']=='FDR-1024'
            assert read_command.requires_confirmation is False
            assert await session.scalar(select(OutboxEvent.id).where(OutboxEvent.event_type=='COMMAND_EXECUTE'))
            admin_read,_=await interpret(session,admin,'Find FDRs maturing within 30 days','admin-cmd-key-1')
            assert admin_read.requires_confirmation is False
            with pytest.raises(PermissionDenied,match='read-only'):
                await interpret(session,admin,'Prepare reminder drafts','admin-cmd-key-2')
            command,plan=await interpret(session,official,'Pause FDR-1024','official-cmd-key-3')
            assert command.requires_confirmation and command.status=='planned'
            with pytest.raises(NotFound):
                await confirm(session,admin,command.id,command.plan_hash)
            fdr.status='verified'
            with pytest.raises(InvalidStateTransition,match='PLAN_CHANGED'):
                await confirm(session,official,command.id,command.plan_hash)
        await engine.dispose()
    asyncio.run(run())


def test_natural_language_multitool_plan_is_validated_confirmed_and_executes_only_registered_tools(monkeypatch):
    from app.services import command_service

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            institution=Institution(aicte_id='AICTE-MULTI-1',name='Multi College',state='Delhi',
                head_name='Principal',contact_email='multi@example.test',contact_phone='9000000041',
                status='active')
            session.add(institution);await session.flush()
            official=User(email='multi-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()
            fdr=FDR(institution_id=institution.id,fdr_number='FDR-MULTI-1',bank_name='SBI',
                branch='Main',amount=1000,issue_date=date.today(),
                maturity_date=date.today()+timedelta(days=20),status='renewal_required',
                lifecycle_state='renewal_required',trust_badge='self_declared',
                declared_data={},is_synthetic=False)
            session.add(fdr);await session.flush()
            session.add(WorkflowInstance(fdr_id=fdr.id,institution_id=institution.id,
                workflow_version='fdr-case-v1',execution_version=1,
                lifecycle_state='renewal_required',execution_state='waiting_event',
                authorization_state='not_required'))
            await session.commit()

            text='Find deposits expiring soon and prepare reminders for them'
            raw_plan=json.dumps({
                'actions':[
                    {'tool':'find_fdrs','args':{'days':30}},
                    {'tool':'prepare_reminders','args':{'days':30,'state':'renewal_required'},
                     'depends_on':1},
                ],
                'confidence':0.98,
            })
            parsed=command_service._parse_llm_actions(raw_plan,Role.AICTE_OFFICIAL.value)
            assert len(parsed)==2
            with pytest.raises(ValueError,match='registered tool'):
                command_service._parse_llm_actions(json.dumps({
                    'actions':[{'tool':'execute_arbitrary_sql','args':{}}],
                    'confidence':1,
                }),Role.AICTE_OFFICIAL.value)
            async def multi_interpret(*args,**kwargs):
                return parsed,'llm-structured-groq'
            monkeypatch.setattr(command_service,'_interpret_text',multi_interpret)
            command,plan=await command_service.interpret(
                session,official,text,'multi-tool-plan-key-0001','multi-tool-plan-conversation')
            assert command.status=='planned'
            assert command.requires_confirmation is True
            assert [step['tool'] for step in plan['steps']]==['find_fdrs','prepare_reminders']
            assert plan['steps'][0]['resolved_targets'][0]['fdr_number']=='FDR-MULTI-1'
            assert plan['actions'][1]['args']['fdr_ids']==[fdr.id]
            coverage={item['key']:item for item in plan['objective_coverage']}
            assert coverage['maturity_search']['action_steps']==[1]
            assert coverage['reminder_drafts']['action_steps']==[2]

            await command_service.confirm(session,official,command.id,command.plan_hash)
            await command_service.execute(session,command.id)
            assert command.status=='succeeded'
            assert len(command.steps)==2
            assert command.steps[1]['result']['drafts_prepared']==1
            assert command.steps[1]['result']['drafts'][0]['status']=='draft_not_sent'
            assert 'no messages were sent' in command.steps[1]['result']['note'].lower()
            assert {item['status'] for item in command.interpreted_plan['objective_coverage']} == {'succeeded'}
        await engine.dispose()
    asyncio.run(run())


def test_worker_recovery_skips_succeeded_steps_and_blocks_uncertain_mutations(monkeypatch):
    from app.services import command_service

    async def run():
        engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
            connect_args={'check_same_thread': False})
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            actor = User(email='recovery-official@example.test', full_name='Official',
                password_hash='x', role=Role.AICTE_OFFICIAL.value, status='active', is_active=True)
            session.add(actor)
            await session.flush()
            prior_step = {
                'step': 1, 'task_id': 'count', 'tool': 'count_fdrs', 'status': 'succeeded',
                'result': {'answer': 'Previously completed count.', 'data': {'count': 0}},
            }
            command = CommandExecution(
                user_id=actor.id, raw_command='Count FDRs', idempotency_key='recovery-read',
                interpreted_plan={'actions': [{
                    'step': 1, 'task_id': 'count', 'tool': 'count_fdrs', 'args': {},
                    'resolved_targets': [], 'state_snapshot': [],
                }], 'state_snapshot': [], 'objective_coverage': []},
                authorization_result={'allowed': True}, requires_confirmation=False,
                status='running', worker_lease_until=datetime.now(timezone.utc)-timedelta(minutes=1),
                steps=[prior_step],
            )
            session.add(command)
            await session.flush()

            async def must_not_rerun(*args, **kwargs):
                raise AssertionError('A persisted successful task must not be executed again.')

            monkeypatch.setattr(command_service.TOOLS['count_fdrs'], 'execute', must_not_rerun)
            await command_service.execute(session, command.id)
            assert command.status == 'succeeded'
            assert command.steps[0]['status'] == 'succeeded'

            mutation = CommandExecution(
                user_id=actor.id, raw_command='Pause an FDR', idempotency_key='recovery-write',
                interpreted_plan={'actions': [{
                    'step': 1, 'task_id': 'pause', 'tool': 'pause_case',
                    'args': {'fdr_ref': 'FDR-UNCERTAIN'}, 'resolved_targets': [],
                    'state_snapshot': [],
                }], 'state_snapshot': [], 'objective_coverage': []},
                authorization_result={'allowed': True}, requires_confirmation=True,
                status='running', worker_lease_until=datetime.now(timezone.utc)-timedelta(minutes=1),
                steps=[{
                    'step': 1, 'task_id': 'pause', 'tool': 'pause_case', 'status': 'running',
                }],
            )
            session.add(mutation)
            await session.flush()
            await command_service.execute(session, mutation.id)
            assert mutation.status == 'blocked'
            assert mutation.steps[0]['status'] == 'blocked'
            assert all(
                phase['status'] == 'blocked'
                for phase in mutation.steps[0]['execution_steps']
                if phase['status'] != 'succeeded'
            )
            assert 'outcome requires official review' in mutation.steps[0]['error']
        await engine.dispose()

    asyncio.run(run())


def test_independent_read_tasks_run_in_parallel_and_preserve_partial_results(monkeypatch):
    from app.services import command_service

    async def run():
        engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
            connect_args={'check_same_thread': False})
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(command_service, 'SessionLocal', factory)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        active = 0
        max_active = 0

        async def delayed_result(payload):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1
            if payload == 'fail':
                raise RuntimeError('private diagnostic')
            return {'records': []}

        async def failed_count(*args, **kwargs):
            return await delayed_result('fail')

        async def successful_recent(*args, **kwargs):
            return await delayed_result('ok')

        monkeypatch.setattr(command_service.TOOLS['count_fdrs'], 'execute', failed_count)
        monkeypatch.setattr(command_service.TOOLS['list_recent_fdrs'], 'execute', successful_recent)
        async with factory() as session:
            actor = User(email='parallel-official@example.test', full_name='Official',
                password_hash='x', role=Role.AICTE_OFFICIAL.value, status='active', is_active=True)
            session.add(actor)
            await session.flush()
            actions = [
                {'step': 1, 'task_id': 'count', 'tool': 'count_fdrs', 'args': {},
                 'depends_on_tasks': [], 'state_snapshot': []},
                {'step': 2, 'task_id': 'recent', 'tool': 'list_recent_fdrs',
                 'args': {'limit': 2}, 'depends_on_tasks': [], 'state_snapshot': []},
            ]
            command = CommandExecution(
                user_id=actor.id, raw_command='Count and list recent FDRs',
                idempotency_key='parallel-independent-reads',
                interpreted_plan={'actions': actions, 'state_snapshot': [], 'objective_coverage': []},
                authorization_result={'allowed': True}, requires_confirmation=False,
                status='confirmed',
                steps=[
                    {'step': action['step'], 'task_id': action['task_id'],
                     'tool': action['tool'], 'status': 'pending'}
                    for action in actions
                ],
            )
            session.add(command)
            await session.flush()
            await command_service.execute(session, command.id)

            assert max_active == 2
            assert command.status == 'partially_completed'
            assert [step['status'] for step in command.steps] == ['failed', 'succeeded']
            assert [phase['status'] for phase in command.steps[0]['execution_steps']] == [
                'succeeded', 'failed', 'blocked',
            ]
            assert [phase['status'] for phase in command.steps[1]['execution_steps']] == [
                'succeeded', 'succeeded', 'succeeded',
            ]
            assert 'private diagnostic' not in (command.result_summary or '')
            assert 'successful results are shown' in command.result_summary
        await engine.dispose()

    asyncio.run(run())


def test_mixed_task_graph_continues_independent_work_and_blocks_only_dependents(monkeypatch):
    from app.services import command_service

    async def run():
        engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
            connect_args={'check_same_thread': False})
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async def fail_count(*args, **kwargs):
            raise RuntimeError('private tool failure')

        async def list_recent(*args, **kwargs):
            return {'records': []}

        async def should_not_run(*args, **kwargs):
            raise AssertionError('A dependent task must not run after its prerequisite failed.')

        monkeypatch.setattr(command_service.TOOLS['count_fdrs'], 'execute', fail_count)
        monkeypatch.setattr(command_service.TOOLS['list_recent_fdrs'], 'execute', list_recent)
        monkeypatch.setattr(command_service.TOOLS['get_fdr_details'], 'execute', should_not_run)
        async with factory() as session:
            actor = User(email='mixed-graph-official@example.test', full_name='Official',
                password_hash='x', role=Role.AICTE_OFFICIAL.value, status='active', is_active=True)
            session.add(actor)
            await session.flush()
            actions = [
                {'step': 1, 'task_id': 'count', 'tool': 'count_fdrs', 'args': {},
                 'depends_on_tasks': [], 'state_snapshot': []},
                {'step': 2, 'task_id': 'recent', 'tool': 'list_recent_fdrs',
                 'args': {'limit': 2}, 'depends_on_tasks': [], 'state_snapshot': []},
                {'step': 3, 'task_id': 'details', 'tool': 'get_fdr_details',
                 'args': {'fdr_ref': 'FDR-TEST'}, 'depends_on_tasks': ['count'],
                 'state_snapshot': []},
            ]
            command = CommandExecution(
                user_id=actor.id, raw_command='Count, list recent, and inspect a dependent record',
                idempotency_key='mixed-task-graph-failure',
                interpreted_plan={'actions': actions, 'state_snapshot': [], 'objective_coverage': []},
                authorization_result={'allowed': True}, requires_confirmation=False,
                status='confirmed',
                steps=[
                    {'step': action['step'], 'task_id': action['task_id'],
                     'tool': action['tool'], 'status': 'pending',
                     'depends_on_tasks': action['depends_on_tasks']}
                    for action in actions
                ],
            )
            session.add(command)
            await session.flush()
            await command_service.execute(session, command.id)

            assert [step['status'] for step in command.steps] == ['failed', 'succeeded', 'blocked']
            assert command.status == 'partially_completed'
            assert 'private tool failure' not in (command.result_summary or '')
            assert 'successful results are shown' in command.result_summary
        await engine.dispose()

    asyncio.run(run())


def test_command_objective_extractor_refuses_unsupported_work_and_detects_omitted_operations():
    from app.services.command_service import (
        _evaluate_objective_coverage, _parse_offline, _parse_scheduled_followup,
        _required_command_objectives, _validate_offline_intent,
    )

    objectives = _required_command_objectives(
        'Find FDRs expiring soon and prepare reminder drafts for them'
    )
    assert {item['key'] for item in objectives} == {'maturity_search', 'reminder_drafts'}
    review_objectives = _required_command_objectives(
        'What are the recorded details and unresolved discrepancies for FDR-1024?'
    )
    assert {item['key'] for item in review_objectives} == {
        'authorized_case_details', 'discrepancy_review',
    }
    assert 'maturity_search' not in {
        item['key'] for item in _required_command_objectives(
            'Show the 4 most recently created FDRs with maturity date and verification level.'
        )
    }
    scheduled_at, query = _parse_scheduled_followup('Find the latest FDRs and check again tomorrow')
    assert scheduled_at is not None and query == 'Find the latest FDRs'
    with pytest.raises(InvalidStateTransition, match='Only the configured demo bank gateway'):
        _required_command_objectives('Verify this FDR with a real bank')
    status_objectives = _required_command_objectives(
        'Check the recorded verification status for the 2 most recent FDRs'
    )
    assert {item['key'] for item in status_objectives} == {
        'recent_records', 'recorded_verification_status',
    }
    composed = _parse_offline(
        'Show the 2 most recent FDRs, then list unresolved discrepancies'
    )
    assert [item['tool'] for item in composed['actions']] == [
        'list_recent_fdrs', 'list_unresolved_discrepancies',
    ]
    verification_request = 'Verify and review the 2 most recent FDRs'
    assert {item['key'] for item in _required_command_objectives(verification_request)} == {
        'fresh_verification_run', 'recent_records',
    }
    verification_plan = _validate_offline_intent(
        verification_request, Role.AICTE_OFFICIAL.value
    )
    assert [action['tool'] for action in verification_plan] == [
        'recheck_document', 'list_recent_fdrs',
    ]
    assert verification_plan[0]['args'] == {'limit': 2}
    verification_with_status = _validate_offline_intent(
        'Verify and review the 2 most recent FDRs with verification level',
        Role.AICTE_OFFICIAL.value,
    )
    assert [action['tool'] for action in verification_with_status] == [
        'recheck_document', 'list_recent_fdrs',
    ]
    with pytest.raises(InvalidStateTransition, match='cannot send them'):
        _required_command_objectives('Send reminders for FDRs maturing soon')
    evaluated = _evaluate_objective_coverage(
        {'objective_coverage': [{'key': 'query', 'action_steps': [1], 'status': 'pending'}]},
        [{'step': 1, 'status': 'succeeded', 'result': {'data': {'truncated': True}}}],
        'succeeded',
    )
    assert evaluated['objective_coverage'][0]['status'] == 'partially_completed'


@pytest.mark.parametrize('task_statuses, terminal, expected', [
    (['succeeded', 'succeeded'], 'succeeded', 'completed'),
    (['succeeded', 'failed'], 'partially_completed', 'partially_completed'),
    (['blocked', 'pending'], 'blocked', 'blocked'),
    (['failed'], 'failed', 'failed'),
    (['cancelled'], 'cancelled', 'cancelled'),
])
def test_goal_completion_evaluator_tracks_original_tasks_and_actual_evidence(
    task_statuses, terminal, expected,
):
    from app.services.command_service import _evaluate_goal_completion

    actions = [
        {'task_id': f'task-{index}', 'tool': f'tool_{index}', 'resolved_targets': []}
        for index in range(1, len(task_statuses) + 1)
    ]
    steps = [
        {
            'task_id': f'task-{index}', 'tool': f'tool_{index}', 'status': status,
            **({'result': {'actual': True}} if status == 'succeeded' else {}),
        }
        for index, status in enumerate(task_statuses, 1)
    ]
    result = _evaluate_goal_completion({'actions': actions}, steps, terminal)
    evaluation = result['goal_evaluation']
    assert evaluation['status'] == expected
    assert evaluation['required_task_count'] == len(task_statuses)
    assert evaluation['completed_task_count'] == task_statuses.count('succeeded')


def test_confirmed_delayed_read_command_is_persisted_cancellable_and_outbox_scheduled(monkeypatch):
    from app.services import command_service

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            actor=User(email='scheduled-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(actor);await session.flush()
            text='Count FDR records and report back in 1 day'
            command,plan=await command_service.interpret(
                session,actor,text,'scheduled-command-key-0001','scheduled-command-conversation')
            assert command.status=='planned' and command.requires_confirmation
            assert plan['tool']=='count_fdrs'
            assert command.scheduled_at is not None
            await command_service.confirm(session,actor,command.id,command.plan_hash)
            assert command.status=='scheduled'
            wake=await session.scalar(select(OutboxEvent).where(
                OutboxEvent.aggregate_id==str(command.id),OutboxEvent.event_type=='COMMAND_EXECUTE'))
            assert wake is not None and wake.status=='pending'
            assert wake.next_attempt_at is not None
            command.scheduled_at=datetime.now(timezone.utc)-timedelta(minutes=1)
            await session.commit()
            from app.workers import tasks_commands
            monkeypatch.setattr(tasks_commands,'SessionLocal',factory)
            recovered=await tasks_commands._recover_expired_commands()
            assert recovered['due_scheduled_commands']==1
            recovery_wake=await session.scalar(select(OutboxEvent).where(
                OutboxEvent.aggregate_id==str(command.id),
                OutboxEvent.idempotency_key.like(f'command:{command.id}:scheduled-recover:%')))
            assert recovery_wake is not None
            await command_service.cancel(session,actor,command.id,'Cancel scheduled check.')
            assert command.status=='cancelled'
        await engine.dispose()
    asyncio.run(run())


def test_fdr_count_question_uses_authorized_database_count(monkeypatch):
    from app.services.command_service import _parse_offline, _required_command_objectives, _validate_offline_intent
    import app.services.command_service as command_service
    from app.services.command_tools import (
        CountFdrsArgs, ListRecentFdrsArgs, execute_count_fdrs,
        RecheckDocumentArgs, execute_list_recent_fdrs, preview_count_fdrs,
        preview_list_recent_fdrs, preview_recheck_document,
    )
    from app.services.llm_service import grounded_fallback

    async def deterministic_interpret(text, conversation=None, actor_role=None):
        return _validate_offline_intent(text, actor_role), 'deterministic-test'

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(command_service, '_interpret_text', deterministic_interpret)
        async with factory() as session:
            one=Institution(aicte_id='AICTE-CMD-COUNT-1',name='Count College One',state='Delhi',
                head_name='Principal',contact_email='count-one@example.test',
                contact_phone='9000000031',status='active')
            two=Institution(aicte_id='AICTE-CMD-COUNT-2',name='Count College Two',state='Punjab',
                head_name='Principal',contact_email='count-two@example.test',
                contact_phone='9000000032',status='active')
            session.add_all([one,two]);await session.flush()
            official=User(email='count-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            institution_user=User(email='count-user@example.test',full_name='Institution User',password_hash='x',
                role=Role.INSTITUTION.value,institution_id=one.id,status='active',is_active=True)
            session.add_all([official,institution_user])
            for index,institution in enumerate((one,one,two),1):
                session.add(FDR(institution_id=institution.id,fdr_number=f'COUNT-{index}',
                    bank_name='SBI',branch='Main',amount=1000,issue_date=date.today(),
                    maturity_date=date.today()+timedelta(days=30),
                    status='verified' if index==3 else 'submitted',
                    trust_badge='self_declared',declared_data={}))
            await session.flush()

            assert _parse_offline('how many total fdr r there check and tell') == {
                'intent':'COUNT_FDRS','args':{},
            }
            assert _parse_offline('count the fixed deposit records') == {
                'intent':'COUNT_FDRS','args':{},
            }
            assert _parse_offline('Pause FDR-COUNT-1') == {
                'intent':'PAUSE_CASE','args':{'fdr_ref':'FDR-COUNT-1'},
            }
            assert _parse_offline('hey give me summary abt last 2 fdrs') == {
                'intent':'LIST_RECENT_FDRS','args':{'limit':2},
            }
            assert _parse_offline('tell me about last five FDRs') == {
                'intent':'LIST_RECENT_FDRS','args':{'limit':5},
            }
            assert _parse_offline('show the last 2 submitted FDRs') == {
                'intent':'LIST_RECENT_FDRS','args':{'limit':2,'state':'submitted'},
            }
            combined_request = (
                'Count all FDR records I am authorized to see, then show the 4 most recently '
                'created FDRs with maturity date, record status, lifecycle state, and verification level.'
            )
            combined = _validate_offline_intent(combined_request, Role.AICTE_OFFICIAL.value)
            assert [action['tool'] for action in combined] == ['count_fdrs', 'list_recent_fdrs']
            assert combined[1]['args'] == {'limit': 4}
            assert {objective['key'] for objective in _required_command_objectives(combined_request)} == {
                'authorized_record_count', 'recent_records', 'recorded_verification_status',
            }
            assert await preview_count_fdrs(session,official,CountFdrsArgs()) == {
                'targets':[],'snapshot':[],
                'effect_summary':'Count all FDR records visible to this user in the portal: 3.',
                'warnings':[],'result_metadata':{'total_fdrs':3},
            }
            result=await execute_count_fdrs(session,institution_user,CountFdrsArgs(),{},None)
            assert result=={'total_fdrs':2}
            recent_official = await preview_list_recent_fdrs(
                session,official,ListRecentFdrsArgs(limit=2)
            )
            assert [item['fdr_number'] for item in recent_official['targets']] == [
                'COUNT-3','COUNT-2',
            ]
            async def workflow_for_target(_session, fdr_id):
                return type('WorkflowStub', (), {
                    'id': fdr_id + 100, 'workflow_version': 'fdr-case-v1',
                    'execution_state': 'not_started',
                })()

            monkeypatch.setattr(
                command_service, 'resolve_workflow_for_fdr', workflow_for_target
            )
            import app.services.command_tools as command_tools
            monkeypatch.setattr(
                command_tools, 'resolve_workflow_for_fdr', workflow_for_target
            )
            recheck_preview = await preview_recheck_document(
                session, official, RecheckDocumentArgs(limit=2)
            )
            assert [item['fdr_number'] for item in recheck_preview['targets']] == [
                'COUNT-3', 'COUNT-2',
            ]
            assert 'demo-bank-gateway' in recheck_preview['effect_summary']
            assert command_tools.TOOLS['recheck_document'].confirmation_check(
                {'limit': 2}, recheck_preview['targets']
            ) is True
            recent_submitted = await preview_list_recent_fdrs(
                session,official,ListRecentFdrsArgs(limit=2,state='submitted')
            )
            assert [item['fdr_number'] for item in recent_submitted['targets']] == ['COUNT-2','COUNT-1']
            recent_institution = await preview_list_recent_fdrs(
                session,institution_user,ListRecentFdrsArgs(limit=5)
            )
            assert [item['fdr_number'] for item in recent_institution['targets']] == [
                'COUNT-2','COUNT-1',
            ]
            assert 'COUNT-3' not in grounded_fallback('list_recent_fdrs', {
                'records': recent_institution['targets'],
            })
            recent_command, recent_plan = await interpret(
                session,institution_user,'hey give me summary abt last 2 fdrs',
                'recent-fdr-institution-read-1',
            )
            assert recent_command is not None
            assert recent_plan['tool'] == 'list_recent_fdrs'
            assert recent_plan['args'] == {'limit': 2}
            submitted_command, submitted_plan = await interpret(
                session,institution_user,'show the last 2 submitted FDRs',
                'recent-submitted-institution-read-1',
            )
            assert submitted_command is not None
            assert submitted_plan['args'] == {'limit': 2,'state':'submitted'}
            async def incomplete_llm_plan(*args, **kwargs):
                from app.schemas.workflow import CommandIntentModel
                return CommandIntentModel(intent='count_fdrs', args={}, confidence=0.99), 'llm-test'

            monkeypatch.setattr(command_service, '_interpret_text', incomplete_llm_plan)
            combined_command, combined_plan = await interpret(
                session,official,combined_request,'combined-count-and-recent-read-1',
            )
            assert combined_command is not None
            assert combined_plan['interpreter'] == 'deterministic-composed-count-and-recent-v1'
            assert [action['tool'] for action in combined_plan['actions']] == [
                'count_fdrs','list_recent_fdrs',
            ]
            assert all(
                objective['action_steps']
                for objective in combined_plan['objective_coverage']
            )
            monkeypatch.setattr(command_service, '_interpret_text', deterministic_interpret)
            verification_command, verification_plan = await interpret(
                session, official, 'Verify and review the 2 most recent FDRs',
                'verify-review-recent-two-confirmation',
            )
            assert verification_command is not None
            assert [action['tool'] for action in verification_plan['actions']] == [
                'recheck_document', 'list_recent_fdrs',
            ]
            assert verification_plan['actions'][0]['args'] == {'limit': 2}
            assert verification_command.requires_confirmation is True
            actual_result = await execute_list_recent_fdrs(
                session,institution_user,ListRecentFdrsArgs(limit=2),recent_plan,None
            )
            assert actual_result['count'] == 2
            assert [record['fdr_number'] for record in actual_result['records']] == [
                'COUNT-2','COUNT-1',
            ]
            institution_count, count_plan = await interpret(
                session,institution_user,'how many total FDRs are there','count-institution-api-read-1'
            )
            assert institution_count is not None
            assert count_plan['result_metadata']['total_fdrs'] == 2
            with pytest.raises(PermissionDenied):
                await interpret(session,institution_user,'Pause FDR-COUNT-1','count-institution-write-denied')
        await engine.dispose()
    asyncio.run(run())


def test_command_interpreter_uses_configured_llm_and_parses_structured_intent(monkeypatch):
    from types import SimpleNamespace
    import app.services.command_service as service

    class Response:
        def raise_for_status(self): pass
        def json(self):
            return {'choices': [{'message': {'content': '{"intent":"FIND_MATURING","args":{"days":45},"confidence":0.99}'}}]}

    class Client:
        def __init__(self, timeout): assert timeout == 3
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json, headers):
            assert url == 'https://groq.test/v1/chat/completions'
            assert json['model'] == 'test-groq-model'
            assert headers['Authorization'] == 'Bearer test-token'
            assert 'response_format' not in json
            assert '"find_maturing"' in json['messages'][0]['content']
            assert '<user_command>' in json['messages'][1]['content']
            return Response()

    monkeypatch.setattr(service, 'get_settings', lambda: SimpleNamespace(
        command_llm_enabled=True,
        command_llm_groq_api_url='https://groq.test/v1/chat/completions',
        command_llm_groq_api_key='test-token',
        command_llm_groq_model='test-groq-model',
        command_llm_provider_timeout=3,
    ))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    parsed, interpreter = asyncio.run(_interpret_text('Find FDRs maturing in 45 days'))
    assert parsed.intent == 'find_maturing'
    assert parsed.args == {'days': 45}
    assert interpreter == 'llm-structured-groq'


def test_llm_tool_catalog_is_built_from_registered_tools_and_role_permissions(monkeypatch):
    from dataclasses import replace
    from app.services.command_tools import TOOLS

    new_tool = replace(
        TOOLS['count_fdrs'],
        name='temporary_registered_capability',
        description='Count records using a newly registered test capability.',
        category='test',
        risk_class='low',
    )
    monkeypatch.setitem(TOOLS, 'temporary_registered_capability', new_tool)

    official={item['tool'] for item in _registered_tool_catalog(Role.AICTE_OFFICIAL.value)}
    admin_catalog=_registered_tool_catalog(Role.ADMIN.value)
    admin={item['tool'] for item in admin_catalog}
    institution={item['tool'] for item in _registered_tool_catalog(Role.INSTITUTION.value)}
    assert {'get_fdr_details','list_unresolved_discrepancies','analyze_maturing_discrepancies',
        'get_task_status','recheck_document'} <= official
    assert 'recheck_document' not in admin
    assert all(item['kind']=='read' and not item['confirmation_required'] for item in admin_catalog)
    assert 'get_fdr_details' in institution and 'recheck_document' not in institution
    dynamic = next(item for item in _registered_tool_catalog(Role.AICTE_OFFICIAL.value)
        if item['tool'] == 'temporary_registered_capability')
    assert dynamic['description'] == 'Count records using a newly registered test capability.'
    assert dynamic['argument_schema'] == TOOLS['temporary_registered_capability'].args_model.model_json_schema()
    assert dynamic['output_schema']['type'] == 'object'
    assert dynamic['risk_class'] == 'low'
    from app.services.command_service import _parse_llm_actions
    planned = _parse_llm_actions(json.dumps({
        'actions': [{'tool': 'temporary_registered_capability', 'args': {}}],
        'confidence': 1.0,
    }), Role.AICTE_OFFICIAL.value)
    assert planned[0]['tool'] == 'temporary_registered_capability'


def test_capability_registry_fails_closed_on_inconsistent_safety_metadata():
    from dataclasses import replace
    import pytest
    from app.services.command_tools import TOOLS, validate_tool_registry

    validate_tool_registry()
    invalid = replace(TOOLS['count_fdrs'], approval_policy='required')
    with pytest.raises(ValueError, match='Read-only capability'):
        validate_tool_registry({'count_fdrs': invalid})
    from app.services.command_tools import validate_tool_output
    with pytest.raises(ValueError, match='non-object'):
        validate_tool_output(TOOLS['count_fdrs'], ['not', 'an', 'object'])


def test_dynamic_task_graph_validates_dependencies_and_orders_ready_tasks_stably():
    from app.services.command_service import _parse_llm_actions

    plan = _parse_llm_actions(json.dumps({
        'actions': [
            {'task_id': 'report', 'tool': 'list_recent_fdrs', 'args': {'limit': 3},
             'depends_on_tasks': ['count']},
            {'task_id': 'count', 'tool': 'count_fdrs', 'args': {}},
        ],
    }), Role.AICTE_OFFICIAL.value)
    assert [action['task_id'] for action in plan] == ['count', 'report']
    assert plan[1]['depends_on_tasks'] == ['count']


@pytest.mark.parametrize('actions, message', [
    (
        [
            {'task_id': 'a', 'tool': 'count_fdrs', 'args': {}, 'depends_on_tasks': ['b']},
            {'task_id': 'b', 'tool': 'list_recent_fdrs', 'args': {'limit': 2},
             'depends_on_tasks': ['a']},
        ],
        'dependency cycle',
    ),
    (
        [{'task_id': 'a', 'tool': 'count_fdrs', 'args': {}, 'depends_on_tasks': ['missing']}],
        'unknown dependency',
    ),
])
def test_dynamic_task_graph_rejects_cycles_and_unknown_dependencies(actions, message):
    from app.services.command_service import _parse_llm_actions

    with pytest.raises(ValueError, match=message):
        _parse_llm_actions(json.dumps({'actions': actions}), Role.AICTE_OFFICIAL.value)


def test_provider_response_fences_and_common_intent_aliases_are_normalized(monkeypatch):
    from types import SimpleNamespace
    import app.services.command_service as service

    class Response:
        def raise_for_status(self): pass
        def json(self):
            return {'choices':[{'message':{'content':'```json\n{"action":"filter_fixed_deposits",'
                '"parameters":{"maturity_window_days":45}}\n```'}}]}

    class Client:
        def __init__(self,timeout): assert timeout==5
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def post(self,*args,**kwargs): return Response()

    monkeypatch.setattr(service,'get_settings',lambda:SimpleNamespace(command_llm_enabled=True,
        command_llm_groq_api_url='https://groq.test/v1/chat/completions',
        command_llm_groq_api_key='test-key', command_llm_groq_model='test-model',command_llm_provider_timeout=5))
    monkeypatch.setattr(service.httpx,'AsyncClient',Client)
    parsed,source=asyncio.run(service._interpret_text('Find FDRs maturing within 45 days'))
    assert parsed.intent=='find_maturing' and parsed.args=={'days':45}
    assert source=='llm-structured-groq'


def test_command_interpreter_falls_back_when_llm_is_unconfigured_or_offline(monkeypatch):
    from types import SimpleNamespace
    import httpx
    import app.services.command_service as service

    configured = SimpleNamespace(command_llm_enabled=True, command_llm_provider_timeout=1)
    monkeypatch.setattr(service, 'get_settings', lambda: configured)
    parsed, interpreter = asyncio.run(_interpret_text('Find FDRs maturing in 45 days'))
    assert parsed.intent == 'find_maturing' and interpreter == 'deterministic-allowlist-v1'

    configured.command_llm_groq_api_url = 'http://unavailable/v1/chat/completions'
    configured.command_llm_groq_api_key = 'test-key'
    configured.command_llm_groq_model = 'model'

    class Client:
        def __init__(self, timeout): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, *args, **kwargs): raise httpx.ConnectError('provider offline')

    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    parsed, interpreter = asyncio.run(_interpret_text('Find FDRs maturing in 45 days'))
    assert parsed.args == {'days': 45} and interpreter == 'deterministic-allowlist-v1'


def test_local_eager_command_runs_without_celery_or_beat(monkeypatch):
    from types import SimpleNamespace
    from app.models.workflow import CommandExecution
    from app.services import command_service, local_execution_service
    import app.services.llm_service as llm_service

    class LocalBus:
        async def broadcast(self,*args,**kwargs): return None

    async def grounded_answer(question, tool_name, result, fallback, conversation=None):
        assert question == 'Find FDRs maturing in 30 days'
        assert tool_name == 'find_fdrs'
        assert result == {'found': 0, 'returned_count': 0, 'truncated': False, 'results': []}
        assert 'No FDR records matched' in fallback
        return 'No FDRs match that maturity window.', 'llm-grounded'

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(local_execution_service,'get_settings',
            lambda:SimpleNamespace(celery_task_always_eager=True))
        monkeypatch.setattr(command_service,'get_event_bus',lambda:LocalBus())
        monkeypatch.setattr(llm_service,'generate_grounded_reply_with_source',grounded_answer)
        async with factory() as session:
            official=User(email='inline-cmd@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()
            command=CommandExecution(user_id=official.id,raw_command='Find FDRs maturing in 30 days',
                idempotency_key='inline-command-123',interpreted_plan={'tool':'find_fdrs',
                    'intent':'find_maturing','args':{'days':30},'resolved_targets':[],'state_snapshot':[]},
                plan_hash='a'*64,authorization_result={'allowed':True,'role':official.role},
                requires_confirmation=False,status='confirmed',steps=[])
            session.add(command);await session.flush()
            wake=OutboxEvent(aggregate_id=str(command.id),event_type='COMMAND_EXECUTE',
                payload={'command_id':command.id},idempotency_key='inline-command-wake-123',status='pending')
            session.add(wake);await session.commit()

            assert await local_execution_service.run_inline_command_if_enabled(session,command.id)
            await session.refresh(command);await session.refresh(wake)
            assert command.status=='succeeded'
            assert wake.status=='sent'
            assert command.result_summary=='No FDRs match that maturity window.'
            assert command.steps[0]['result']=={
                'answer':'No FDRs match that maturity window.',
                'answer_source':'llm-grounded',
                'data':{'found':0,'returned_count':0,'truncated':False,'results':[]},
            }
        await engine.dispose()
    asyncio.run(run())


def test_fdr_details_question_uses_authorized_database_records():
    from app.models.discrepancy import Discrepancy
    from app.models.workflow import VerificationRun
    from app.services.command_tools import TOOLS
    from app.services.command_service import _parse_offline

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            institution=Institution(aicte_id='AICTE-CMD-DETAILS',name='Details College',state='Delhi',
                head_name='Principal',contact_email='details@example.test',contact_phone='9000000004',
                status='active')
            session.add(institution);await session.flush()
            actor=User(email='details-user@example.test',full_name='Institution User',password_hash='x',
                role=Role.INSTITUTION.value,institution_id=institution.id,status='active',is_active=True)
            session.add(actor);await session.flush()
            fdr=FDR(institution_id=institution.id,fdr_number='FDR-DETAILS-1',bank_name='SBI',
                branch='Main',amount=1000,issue_date=date.today(),maturity_date=date.today()+timedelta(days=5),
                status='mismatch',trust_badge='mismatch',declared_data={},
                verification_level='mock_verified',is_synthetic=True)
            session.add(fdr);await session.flush()
            session.add_all([
                Discrepancy(fdr_id=fdr.id,field='amount',declared_value='1000',
                    extracted_value='900',source='ocr',severity='high',resolved=False),
                Discrepancy(fdr_id=fdr.id,field='holder',declared_value='private name',
                    extracted_value='another name',source='ocr',severity='high',resolved=False),
                VerificationRun(fdr_id=fdr.id,extraction_engine='test-ocr',source='mock_bank',
                    verification_level='mock_verified',declared_snapshot={'amount':1000},
                    extracted_fields={'amount':900},discrepancies=[],confidence=0.9),
            ])
            await session.commit()

            parsed=_parse_offline('What discrepancies and details are recorded for FDR-DETAILS-1?')
            assert parsed=={'intent':'GET_FDR_DETAILS','args':{'fdr_ref':'FDR-DETAILS-1'}}
            result=await TOOLS['get_fdr_details'].execute(
                session,actor,TOOLS['get_fdr_details'].args_model.model_validate(parsed['args']),{},None
            )
            assert result['fdr']['fdr_number']=='FDR-DETAILS-1'
            assert result['fdr']['is_synthetic'] is True
            assert result['workflow'] is None
            assert result['unresolved_discrepancies']==[{
                'field':'amount','declared_value':'1000','observed_value':'900',
                'source':'ocr','severity':'high','resolved':False,
            }]
            assert result['verification_runs'][0]['source']=='mock_bank'
            assert 'private name' not in str(result)
            with pytest.raises(NotFound):
                await TOOLS['get_fdr_details'].execute(
                    session,User(role=Role.INSTITUTION.value,institution_id=999),
                    TOOLS['get_fdr_details'].args_model.model_validate({'fdr_ref':'FDR-DETAILS-1'}),{},None
                )
        await engine.dispose()
    asyncio.run(run())


def test_offline_parser_recognizes_bank_prefixed_fdr_reference_and_resolves_exact_match():
    from app.services.command_service import _parse_offline
    from app.services.command_tools import resolve_fdr_reference

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            institution=Institution(aicte_id='AICTE-CMD-REFS',name='Reference College',state='Delhi',
                head_name='Principal',contact_email='refs@example.test',contact_phone='9000000006',
                status='active')
            session.add(institution);await session.flush()
            actor=User(email='refs-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(actor)
            exact=FDR(institution_id=institution.id,fdr_number='HDFC0123456789',bank_name='HDFC',
                branch='Main',amount=1000,issue_date=date.today(),maturity_date=date.today()+timedelta(days=5),
                status='submitted',trust_badge='self_declared',declared_data={})
            formatted=FDR(institution_id=institution.id,fdr_number='HDFC-0123456789',bank_name='HDFC',
                branch='Other',amount=2000,issue_date=date.today(),maturity_date=date.today()+timedelta(days=6),
                status='submitted',trust_badge='self_declared',declared_data={})
            session.add_all([exact,formatted])
            await session.flush()

            parsed=_parse_offline("what's the details about HDFC0123456789")
            assert parsed=={'intent':'GET_FDR_DETAILS','args':{'fdr_ref':'HDFC0123456789'}}
            assert (await resolve_fdr_reference(session,actor,'HDFC0123456789')).id==exact.id
            assert (await resolve_fdr_reference(session,actor,'HDFC-0123456789')).id==formatted.id
            with pytest.raises(InvalidStateTransition,match='different formatting'):
                await resolve_fdr_reference(session,actor,'hdfc0123456789')
        await engine.dispose()
    asyncio.run(run())


def test_fdr_maturity_search_counts_database_matches_when_results_are_capped():
    from app.core.clock import business_today
    from app.services.command_tools import FindFdrsArgs, preview_find_fdrs

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            institution=Institution(aicte_id='AICTE-CMD-LARGE',name='Large Dataset College',state='Delhi',
                head_name='Principal',contact_email='large@example.test',contact_phone='9000000005',
                status='active')
            session.add(institution);await session.flush()
            session.add_all([
                FDR(institution_id=institution.id,fdr_number=f'FDR-LARGE-{index:03d}',
                    bank_name='SBI',branch='Main',amount=1000,issue_date=date.today(),
                    maturity_date=business_today()+timedelta(days=2),status='submitted',
                    trust_badge='self_declared',declared_data={})
                for index in range(201)
            ])
            await session.flush()
            official=User(email='large-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()

            preview=await preview_find_fdrs(session,official,FindFdrsArgs(days=10))
            assert len(preview['targets'])==200
            assert preview['result_metadata']=={
                'matched_total':201,'returned_count':200,'truncated':True,
            }
            assert 'first 200' in preview['warnings'][0]
        await engine.dispose()
    asyncio.run(run())


def test_composite_maturity_and_discrepancy_tool_uses_authorized_database_rows():
    from app.core.clock import business_today
    from app.services.command_tools import AnalyzeMaturingDiscrepanciesArgs,execute_analyze_maturing_discrepancies

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            first=Institution(aicte_id='AICTE-ANALYZE-A',name='A College',state='Delhi',head_name='A',
                contact_email='a@example.test',contact_phone='9000000061',status='active')
            second=Institution(aicte_id='AICTE-ANALYZE-B',name='B College',state='Delhi',head_name='B',
                contact_email='b@example.test',contact_phone='9000000062',status='active')
            session.add_all([first,second]);await session.flush()
            user=User(email='analyze-user@example.test',full_name='Institution User',password_hash='x',
                role=Role.INSTITUTION.value,institution_id=first.id,status='active',is_active=True)
            session.add(user);await session.flush()
            match=FDR(institution_id=first.id,fdr_number='ANALYZE-MATCH-1',bank_name='SBI',branch='Main',
                amount=1000,issue_date=business_today(),maturity_date=business_today()+timedelta(days=30),
                status='submitted',trust_badge='self_declared',declared_data={})
            other=FDR(institution_id=second.id,fdr_number='ANALYZE-OTHER-1',bank_name='HDFC',branch='Main',
                amount=1000,issue_date=business_today(),maturity_date=business_today()+timedelta(days=30),
                status='submitted',trust_badge='self_declared',declared_data={})
            session.add_all([match,other]);await session.flush()
            session.add(Discrepancy(fdr_id=match.id,field='amount',declared_value='1000',
                extracted_value='900',source='ocr',severity='high',resolved=False))
            session.add(Discrepancy(fdr_id=other.id,field='amount',declared_value='1000',
                extracted_value='900',source='ocr',severity='high',resolved=False))
            result=await execute_analyze_maturing_discrepancies(session,user,
                AnalyzeMaturingDiscrepanciesArgs(days=45,limit=20),{},None)
            assert result['matching_fdrs']==1
            assert result['records_with_discrepancies']==1
            assert result['records'][0]['fdr_number']=='ANALYZE-MATCH-1'
            assert result['records'][0]['unresolved_discrepancies'][0]['field']=='amount'
        await engine.dispose()
    asyncio.run(run())


def test_reminder_action_creates_real_recipient_drafts_without_sending_or_fake_addresses():
    from app.core.clock import business_today
    from app.services.command_tools import PrepareRemindersArgs,execute_prepare_reminders,preview_prepare_reminders
    from app.models.notification import Notification

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            inst=Institution(aicte_id='AICTE-DRAFT-1',name='Reminder College',state='Delhi',
                head_name='Principal',contact_email='actual-contact@example.test',contact_phone='9000000065',status='active')
            session.add(inst);await session.flush()
            actor=User(email='draft-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(actor);await session.flush()
            fdr=FDR(institution_id=inst.id,fdr_number='DRAFT-REAL-1',bank_name='SBI',branch='Main',
                amount=1000,issue_date=business_today(),maturity_date=business_today()+timedelta(days=10),
                status='submitted',trust_badge='self_declared',declared_data={})
            session.add(fdr);await session.flush()
            session.add(WorkflowInstance(fdr_id=fdr.id,institution_id=inst.id,workflow_version='v1',
                execution_version=1,lifecycle_state='renewal_required',execution_state='waiting_human',
                authorization_state='pending'))
            await session.flush()
            args=PrepareRemindersArgs(days=30)
            preview=await preview_prepare_reminders(session,actor,args)
            assert preview['targets'][0]['recipient']=='actual-contact@example.test'
            result=await execute_prepare_reminders(session,actor,args,{'resolved_targets':preview['targets']})
            assert result['drafts_prepared']==1
            assert result['drafts'][0]['recipient']=='actual-contact@example.test'
            assert result['drafts'][0]['status']=='draft_not_sent'
            assert await session.scalar(select(Notification.id)) is None
        await engine.dispose()
    asyncio.run(run())


def test_escalation_uses_authorized_exception_decision_service_and_persists_resolution():
    from app.services.command_tools import EscalateCasesArgs,execute_escalate_cases,preview_escalate_cases
    from app.models.workflow import WorkflowEvent

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            inst=Institution(aicte_id='AICTE-ESCALATE-1',name='Escalate College',state='Delhi',
                head_name='Principal',contact_email='escalate@example.test',contact_phone='9000000066',status='active')
            session.add(inst);await session.flush()
            actor=User(email='escalate-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(actor);await session.flush()
            fdr=FDR(institution_id=inst.id,fdr_number='ESCALATE-REAL-1',bank_name='SBI',branch='Main',
                amount=1000,issue_date=date.today(),maturity_date=date.today()+timedelta(days=20),
                status='mismatch',trust_badge='mismatch',declared_data={})
            session.add(fdr);await session.flush()
            wf=WorkflowInstance(fdr_id=fdr.id,institution_id=inst.id,workflow_version='v1',execution_version=1,
                lifecycle_state='correction_required',execution_state='waiting_event',authorization_state='pending')
            session.add(wf);await session.flush()
            exception=ExceptionItem(workflow_instance_id=wf.id,reason_code='HIGH_DISCREPANCY',priority=3,status='open')
            session.add(exception);await session.flush()
            args=EscalateCasesArgs(fdr_ref=fdr.fdr_number,reason='Escalate for senior review')
            preview=await preview_escalate_cases(session,actor,args)
            result=await execute_escalate_cases(session,actor,args,
                {'resolved_targets':preview['targets'],'_command_id':77})
            await session.flush()
            assert result['escalated_count']==1
            assert exception.status=='resolved'
            assert wf.lifecycle_state=='escalated'
            assert await session.scalar(select(WorkflowEvent.id).where(
                WorkflowEvent.event_type=='OFFICIAL_ESCALATED_EXCEPTION'))
        await engine.dispose()
    asyncio.run(run())


def test_unsupported_conversation_gets_chat_reply_instead_of_command_conflict(monkeypatch):
    import app.services.command_service as service
    import app.services.llm_service as llm_service

    async def unavailable_command_parser(_text,_context=None,_role=None):
        raise InvalidStateTransition('This command is not in the supported allowlist. No action was performed.')

    async def chat_reply(question, fallback, conversation=None):
        assert question == 'Hi, what can you help me with?'
        assert 'language model is unavailable' in fallback
        assert conversation == []
        return 'Hello! I can help with general FDR guidance.', 'llm-chat'

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(service,'_interpret_text',unavailable_command_parser)
        monkeypatch.setattr(llm_service,'generate_command_chat_reply',chat_reply)
        async with factory() as session:
            official=User(email='chat-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()
            command, response=await interpret(session,official,'Hi, what can you help me with?','chat-key-123456')
            assert command is None
            assert response=={'mode':'chat','reply':'Hello! I can help with general FDR guidance.',
                'interpreter':'llm-chat','conversation_id':None,'message_id':1}
            saved=await session.scalar(select(CommandExecution))
            assert saved is not None and saved.status=='succeeded'
            assert saved.result_summary=='Hello! I can help with general FDR guidance.'
        await engine.dispose()
    asyncio.run(run())


def test_persisted_chat_context_can_resolve_followup_then_run_real_scoped_tool(monkeypatch):
    import app.services.command_service as service
    import app.services.llm_service as llm_service
    from app.schemas.workflow import CommandIntentModel

    async def interpret_with_context(text,conversation=None,actor_role=None):
        assert actor_role==Role.AICTE_OFFICIAL.value
        if text=='Please help me understand FDR-CONTEXT-42':
            raise InvalidStateTransition('Not a supported direct action.')
        if text=='What is the status of that operation?':
            raise InvalidStateTransition('Provider could not classify the contextual follow-up.')
        assert text=='What discrepancies does it have?'
        assert any(item['role']=='user' and 'FDR-CONTEXT-42' in item['content'] for item in conversation)
        assert any(item['role']=='assistant' and 'not queried records' in item['content']
            for item in conversation)
        return CommandIntentModel(intent='get_fdr_details',args={'fdr_ref':'FDR-CONTEXT-42'},confidence=.97),'llm-structured'

    async def chat_reply(question,fallback,conversation=None):
        assert conversation==[]
        return 'I have not queried records yet. I can check that FDR when you ask for its details.','llm-chat'

    async def grounded_reply(question,tool_name,result,fallback,conversation=None):
        if tool_name=='get_task_status':
            assert result['status']=='succeeded'
            return 'The earlier query completed successfully.','llm-grounded'
        assert tool_name=='get_fdr_details'
        assert result['fdr']['fdr_number']=='FDR-CONTEXT-42'
        assert result['unresolved_discrepancies']
        assert any(item['role']=='assistant' for item in conversation)
        return 'FDR-CONTEXT-42 has one stored unresolved amount discrepancy.','llm-grounded'

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(service,'_interpret_text',interpret_with_context)
        monkeypatch.setattr(llm_service,'generate_command_chat_reply',chat_reply)
        monkeypatch.setattr(llm_service,'generate_grounded_reply_with_source',grounded_reply)
        async with factory() as session:
            institution=Institution(aicte_id='AICTE-CONTEXT-42',name='Context College',state='Delhi',
                head_name='Principal',contact_email='context@example.test',contact_phone='9000000042',status='active')
            session.add(institution);await session.flush()
            official=User(email='context-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()
            fdr=FDR(institution_id=institution.id,fdr_number='FDR-CONTEXT-42',bank_name='SBI',branch='Main',
                amount=1000,issue_date=date.today(),maturity_date=date.today()+timedelta(days=60),
                status='submitted',trust_badge='self_declared',verification_level='extracted',
                declared_data={'fdr_number':'FDR-CONTEXT-42'})
            session.add(fdr);await session.flush()
            session.add(Discrepancy(fdr_id=fdr.id,field='amount',declared_value='1000',
                extracted_value='1100',source='ocr',severity='high',resolved=False))
            workflow=WorkflowInstance(fdr_id=fdr.id,institution_id=institution.id,workflow_version='v1',
                execution_version=1,lifecycle_state='submitted',execution_state='waiting_human',
                authorization_state='pending')
            session.add(workflow);await session.commit()

            conversation_id='conversation-context-42'
            first,chat=await service.interpret(session,official,'Please help me understand FDR-CONTEXT-42',
                'context-chat-key-0001',conversation_id)
            assert first is None and chat['mode']=='chat'
            await session.commit()
            second,plan=await service.interpret(session,official,'What discrepancies does it have?',
                'context-chat-key-0002',conversation_id)
            assert second and plan['tool']=='get_fdr_details'
            await service.execute(session,second.id)
            await session.commit()
            await session.refresh(second)
            assert second.status=='succeeded'
            assert second.steps[0]['result']['answer_source']=='llm-grounded'
            turns=list((await session.scalars(select(CommandExecution).where(
                CommandExecution.user_id==official.id,
                CommandExecution.conversation_id==conversation_id).order_by(CommandExecution.id))).all())
            assert len(turns)==2 and turns[0].interpreted_plan['mode']=='chat'
            third,task_plan=await service.interpret(session,official,
                'What is the status of that operation?','context-chat-key-0003',conversation_id)
            assert task_plan['tool']=='get_task_status'
            assert task_plan['args']['command_id']==second.id
            await service.execute(session,third.id);await session.commit();await session.refresh(third)
            assert third.status=='succeeded'
            other=User(email='other-context@example.test',full_name='Other',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(other);await session.flush()
            assert await service._conversation_context(session,other,conversation_id)==[]
        await engine.dispose()
    asyncio.run(run())


def test_command_api_sanitizes_legacy_worker_diagnostics():
    from app.api.v1.commands import _user_safe_steps, _user_safe_summary

    leaked = (
        'Execution failed safely: ValidationError: 1 validation error for ListRecentFdrsArgs '
        'state Extra inputs are not permitted'
    )
    assert _user_safe_summary(leaked, 32) == (
        "We couldn't complete this command. Please retry. Please contact support with command #32."
    )
    assert _user_safe_summary('The query completed with 4 records.', 32) == (
        'The query completed with 4 records.'
    )
    assert _user_safe_steps([{'step': 1, 'error': 'ValidationError: private diagnostic'}]) == [
        {'step': 1, 'error': 'This step could not be completed. Please retry or contact support.'}
    ]


def test_conversational_greeting_with_low_intent_confidence_routes_to_chat_not_error(monkeypatch):
    import app.services.command_service as service
    import app.services.llm_service as llm_service

    async def low_confidence_parser(text,conversation=None,actor_role=None):
        assert text=='Hi'
        raise InvalidStateTransition('Could not identify a supported command.')

    async def real_chat_path(question,fallback,conversation=None):
        assert question=='Hi' and conversation==[]
        return 'Hello! What would you like help with?','llm-chat'

    async def run():
        engine=create_async_engine('sqlite+aiosqlite:///:memory:',poolclass=StaticPool,
            connect_args={'check_same_thread':False})
        factory=async_sessionmaker(engine,expire_on_commit=False)
        async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(service,'_interpret_text',low_confidence_parser)
        monkeypatch.setattr(llm_service,'generate_command_chat_reply',real_chat_path)
        async with factory() as session:
            official=User(email='greeting-official@example.test',full_name='Official',password_hash='x',
                role=Role.AICTE_OFFICIAL.value,status='active',is_active=True)
            session.add(official);await session.flush()
            command,result=await service.interpret(session,official,'Hi','greeting-command-0001','greeting-conversation-1')
            assert command is None and result['mode']=='chat'
            assert result['reply']=='Hello! What would you like help with?'
            assert await session.scalar(select(CommandExecution.id).where(CommandExecution.conversation_id=='greeting-conversation-1'))
        await engine.dispose()
    asyncio.run(run())


def test_chat_reply_uses_configured_llm_without_structured_output(monkeypatch):
    from types import SimpleNamespace
    import app.services.llm_service as service

    class Response:
        def raise_for_status(self): pass
        def json(self): return {'choices':[{'message':{'content':'Hello! I can help with FDR questions.'}}]}

    class Client:
        def __init__(self,timeout): assert timeout==4
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def post(self,url,json,headers):
            assert url=='https://groq.test/v1/chat/completions'
            assert json['model']=='test-model'
            assert headers['Authorization']=='Bearer test-key'
            assert 'response_format' not in json
            assert 'never infer case-specific facts' in json['messages'][0]['content']
            assert json['messages'][1:3]==[
                {'role':'user','content':'Earlier followup: FDR-42'},
                {'role':'assistant','content':'Previous assistant chat context.'},
            ]
            assert json['messages'][-1]=={'role':'user','content':'Hello'}
            return Response()

    monkeypatch.setattr(service,'get_settings',lambda:SimpleNamespace(
        command_llm_enabled=True,command_llm_groq_api_url='https://groq.test/v1/chat/completions',
        command_llm_groq_api_key='test-key',command_llm_groq_model='test-model',command_llm_provider_timeout=4))
    monkeypatch.setattr(service.httpx,'AsyncClient',Client)
    reply,source=asyncio.run(service.generate_command_chat_reply('Hello','fallback',[
        {'role':'user','content':'Earlier followup: FDR-42'},
        {'role':'assistant','content':'Previous assistant chat context.'},
    ]))
    assert reply=='Hello! I can help with FDR questions.'
    assert source=='llm-chat-groq'


def test_llm_provider_chain_falls_through_in_priority_order(monkeypatch):
    from types import SimpleNamespace
    import app.services.llm_service as service

    calls = []
    class Response:
        def __init__(self, status, content='A real provider answer'):
            self.status, self.content = status, content
        def raise_for_status(self):
            if self.status >= 400:
                request = httpx.Request('POST', 'https://provider.test/chat')
                response = httpx.Response(self.status, request=request)
                raise httpx.HTTPStatusError('provider error', request=request, response=response)
        def json(self):
            return {'choices': [{'message': {'content': self.content}}]}

    class Client:
        def __init__(self, timeout): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json, headers):
            calls.append((url, json['model']))
            return Response(429 if 'groq' in url else 200)

    import httpx
    config = SimpleNamespace(
        command_llm_enabled=True, command_llm_provider_timeout=2,
        command_llm_groq_api_url='https://groq.test/chat', command_llm_groq_api_key='g',
        command_llm_groq_model='groq-model',
        command_llm_gemini_api_url='https://gemini.test/chat', command_llm_gemini_api_key='m',
        command_llm_gemini_model='gemini-model',
        command_llm_openrouter_api_url='https://openrouter.test/chat',
        command_llm_openrouter_api_key='o', command_llm_openrouter_model='router-model',
    )
    monkeypatch.setattr(service, 'get_settings', lambda: config)
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    reply, source = asyncio.run(service.generate_command_chat_reply('Hi', 'no answer'))
    assert reply == 'A real provider answer'
    assert source == 'llm-chat-gemini'
    assert calls == [
        ('https://groq.test/chat', 'groq-model'),
        ('https://gemini.test/chat', 'gemini-model'),
    ]


def test_chat_reply_hides_provider_diagnostics_from_user(monkeypatch, caplog):
    from types import SimpleNamespace
    import httpx
    import app.services.llm_service as service

    class Client:
        def __init__(self, timeout): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json, headers):
            request = httpx.Request('POST', url)
            response = httpx.Response(401, request=request)
            raise httpx.HTTPStatusError('Unauthorized', request=request, response=response)

    monkeypatch.setattr(service, 'get_settings', lambda: SimpleNamespace(
        command_llm_enabled=True, command_llm_groq_api_url='https://groq.test/v1/chat/completions',
        command_llm_groq_api_key='test-key', command_llm_groq_model='test-model', command_llm_provider_timeout=4,
    ))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    reply, source = asyncio.run(service.generate_command_chat_reply('Hello', 'fallback'))

    assert reply == 'I could not prepare a response at this time. No additional record lookup or action was performed.'
    assert '401' not in reply
    assert 'provider' not in reply.lower()
    assert source == 'llm-provider-error'
    assert 'provider groq returned HTTP 401' in caplog.text
    assert 'test-key' not in caplog.text


def test_grounded_assistant_reply_uses_llm_but_falls_back_when_disabled(monkeypatch):
    from types import SimpleNamespace
    import app.services.llm_service as service

    monkeypatch.setattr(service, 'get_settings', lambda: SimpleNamespace(command_llm_enabled=False))
    result = asyncio.run(service.generate_grounded_reply('What next?', 'get_case_state', {}, 'Fallback answer'))
    assert result == 'Fallback answer'


def test_grounded_assistant_reply_uses_tool_result_with_configured_llm(monkeypatch):
    from types import SimpleNamespace
    import app.services.llm_service as service

    class Response:
        def raise_for_status(self): pass
        def json(self): return {'choices': [{'message': {'content': 'Your FDR is awaiting review. Please wait for the official decision.'}}]}

    class Client:
        def __init__(self, timeout): assert timeout == 4
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json, headers):
            assert url == 'https://groq.test/v1/chat/completions'
            assert json['model'] == 'test-groq-model'
            assert headers['Authorization'] == 'Bearer test-token'
            assert 'awaiting_official_decision' in json['messages'][1]['content']
            assert 'what should I do' in json['messages'][1]['content']
            return Response()

    monkeypatch.setattr(service, 'get_settings', lambda: SimpleNamespace(
        command_llm_enabled=True,
        command_llm_groq_api_url='https://groq.test/v1/chat/completions',
        command_llm_groq_api_key='test-token',
        command_llm_groq_model='test-groq-model',
        command_llm_provider_timeout=4,
    ))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    result = asyncio.run(service.generate_grounded_reply(
        'what should I do', 'get_case_state', {'lifecycle_state': 'awaiting_official_decision'}, 'fallback'
    ))
    assert 'awaiting review' in result


def test_grounded_assistant_reply_falls_back_when_provider_is_unavailable(monkeypatch):
    from types import SimpleNamespace
    import httpx
    import app.services.llm_service as service

    class Client:
        def __init__(self, timeout): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, *args, **kwargs): raise httpx.ConnectError('provider offline')

    monkeypatch.setattr(service, 'get_settings', lambda: SimpleNamespace(
        command_llm_enabled=True, command_llm_groq_api_url='http://unavailable/v1/chat/completions',
        command_llm_groq_api_key='test-key', command_llm_groq_model='model', command_llm_provider_timeout=1,
    ))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    result = asyncio.run(service.generate_grounded_reply(
        'What next?', 'get_case_state', {'lifecycle_state': 'submitted'}, 'Deterministic next-step guidance.'
    ))
    assert result == 'Deterministic next-step guidance.'
