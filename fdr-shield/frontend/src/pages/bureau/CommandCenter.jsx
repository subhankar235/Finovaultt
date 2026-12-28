import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';
import { useAuthStore } from '../../store/authStore';
import AIResponseRenderer from '../../components/command/AIResponseRenderer';
import AnswerSkeleton from '../../components/command/AnswerSkeleton';
import PremiumResponseRenderer from '../../components/command/PremiumResponseRenderer';
import { cleanReply, commandStatusMessage, isCanceledRequest, userFacingError } from '../../utils/assistantMessages';
import ExecutionGraph from '../../components/command/ExecutionGraph';
import AgentMemoryPanel from '../../components/command/AgentMemoryPanel';
import EmailNotificationSettings from '../../components/notifications/EmailNotificationSettings';
import ScheduleManager from '../../components/command/ScheduleManager';

const taskLabels = {
  list_recent_fdrs: 'Retrieve recent FDR records',
  count_fdrs: 'Count authorized FDR records',
  find_fdrs: 'Find FDRs matching the maturity criteria',
  list_cases: 'Review matching workflow cases',
  get_fdr_details: 'Review FDR details and recorded evidence',
  analyze_maturing_discrepancies: 'Analyze maturity and discrepancy records',
  list_unresolved_discrepancies: 'Review unresolved discrepancies',
  recheck_document: 'Reprocess the selected FDR documents',
  prepare_reminders: 'Prepare reminder drafts',
  escalate_cases: 'Escalate matching cases',
  explain_case_status: 'Review workflow status',
  get_task_status: 'Retrieve the saved command status',
};

function taskLabel(tool) {
  return taskLabels[tool] || 'Complete the requested FDR operation';
}

function formatRemainingTime(seconds) {
  const rounded = Math.max(1, Math.ceil(seconds));
  if (rounded < 60) return `${rounded}s`;
  const minutes = Math.floor(rounded / 60);
  const remainingSeconds = rounded % 60;
  return remainingSeconds ? `${minutes}m ${remainingSeconds}s` : `${minutes}m`;
}

function StructuredToolResult({ step }) {
  const data = step?.result?.data;
  if (!data || typeof data !== 'object') return null;
  return <PremiumResponseRenderer data={data} />;
}
function getConversationId(userId){
  const key=`fdr-command-conversation:${userId||'session'}`;
  let value=sessionStorage.getItem(key);
  if(!value){value=crypto.randomUUID();sessionStorage.setItem(key,value);}
  return value;
}

export default function CommandCenter({ adminMode = false, portalLabel }) {
  const [text, setText] = useState('');
  const [active, setActive] = useState(null);
  const [chatMessages, setChatMessages] = useState([]);
  const [showAllHistory, setShowAllHistory] = useState(false);
  const [progress, setProgress] = useState(null);
  const [clockNow, setClockNow] = useState(Date.now());
  const [sseActive, setSseActive] = useState(false);
  const [executionTab, setExecutionTab] = useState('plan');
  const qc = useQueryClient();
  const userId=useAuthStore(state=>state.user?.id);
  const [conversationId]=useState(()=>getConversationId(userId));
  const interpretAbortRef = useRef(null);
  const interpretInFlightRef = useRef(false);
  useEffect(() => () => { interpretAbortRef.current?.abort?.(); }, []);

  useEffect(() => {
    if (!progress?.queued || !['confirmed', 'running'].includes(progress.status)) return undefined;
    setClockNow(Date.now());
    const timer = setInterval(() => setClockNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [progress?.command_id, progress?.queued, progress?.status]);

  const history = useQuery({
    queryKey: ['command-history',conversationId],
    queryFn: () => client.get('/commands',{params:{conversation_id:conversationId,page:1,size:100}}).then((r) => r.data),
    refetchInterval: 5000,
  });
  const historyItems = history.data || [];
  const orderedHistoryItems = [...historyItems].sort((a, b) =>
    new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime()
  );
  const visibleHistoryItems = showAllHistory ? orderedHistoryItems : [];
  const conversationMessages = chatMessages.filter((message) => ['chat', 'pending', 'failed'].includes(message.mode));
  const visibleChatMessages = showAllHistory ? conversationMessages : conversationMessages.slice(-1);

  useEffect(()=>{
    if(!history.data)return;
    const persisted=[...history.data].reverse().map(item=>({
      question:item.raw_command,
      reply:item.mode==='chat'?cleanReply(item.assistant_reply):(item.result_summary||commandStatusMessage(item.status)),
      interpreter:item.interpreter,
      mode:item.mode,
      commandId:item.id,
      createdAt:item.created_at,
    }));
    setChatMessages(current=>{
      const persistedIds=new Set(persisted.map(message=>message.commandId));
      // A delayed initial history response must not erase a reply delivered by
      // the newer interpret request; drop the local copy once history includes it.
      const newerLocal=current.filter(message=>
        message.mode==='pending'||!message.commandId||!persistedIds.has(message.commandId));
      return [...persisted,...newerLocal];
    });
  },[history.data]);

  const matchesPending = (message, variables) => message.mode === 'pending' && (
    (variables.localId && message.localId === variables.localId)
    || (!variables.localId && message.question === variables.text)
  );

  const interpret = useMutation({
    mutationFn: (variables) => {
      const controller = variables.controller || new AbortController();
      interpretAbortRef.current = controller;
      if (controller.signal.aborted) {
        const canceled = new Error('Request canceled');
        canceled.name = 'CanceledError';
        canceled.code = 'ERR_CANCELED';
        return Promise.reject(canceled);
      }
      return client.post('/commands/interpret', {
        text: variables.text,
        idempotency_key: variables.idempotency_key,
        conversation_id: variables.conversation_id,
      }, { signal: controller.signal }).finally(() => {
        if (interpretAbortRef.current === controller) interpretAbortRef.current = null;
      });
    },
    onSuccess: ({ data }, variables) => {
      if (data.mode === 'chat') {
        setChatMessages((messages) => {
          const pendingIndex=messages.findLastIndex(message=>matchesPending(message,variables));
          const reply={question:variables.text,reply:cleanReply(data.reply),interpreter:data.interpreter,
            mode:'chat',commandId:data.message_id,localId:variables.localId};
          if(pendingIndex<0)return [...messages,reply];
          const next=[...messages];next[pendingIndex]=reply;return next;
        });
        qc.invalidateQueries({queryKey:['command-history',conversationId]});
        setActive(null);
        setProgress(null);
        return;
      }
      // Action requests move to the operational execution panel; never leave
      // their conversational placeholder pending as a stuck skeleton.
      setChatMessages((messages) => messages.filter((message) => !matchesPending(message, variables)));
      setActive(data);
      setProgress(data.command_id ? {
        command_id: data.command_id,
        status: data.status,
        queued: Boolean(data.queued),
        steps: data.steps || [],
        result_summary: data.result_summary,
        workflow_references: data.workflow_references || [],
        scheduled_at: data.scheduled_at,
        execution: data.execution,
      } : null);
      qc.invalidateQueries({ queryKey: ['command-history',conversationId] });
    },
    onError:(error,variables)=>{
      if (isCanceledRequest(error)) {
        setChatMessages((messages) => messages.filter((message) => !matchesPending(message, variables)));
        return;
      }
      const message = userFacingError(error, 'That request could not be processed. Please try rephrasing it or try again.');
      setChatMessages((messages) => messages.map((entry) => (
        matchesPending(entry, variables)
          ? {...entry, mode:'failed', reply:message}
          : entry
      )));
    },
    onSettled: () => {
      interpretInFlightRef.current = false;
    },
  });

  const confirm = useMutation({
    mutationFn: () => client.post(`/commands/${active.command_id}/confirm`, { plan_hash: active.plan_hash }),
    onSuccess: ({ data }) => {
      setProgress((prev) => ({
        ...prev,
        ...data,
        steps: data.steps ?? prev?.steps,
      }));
      qc.invalidateQueries({ queryKey: ['command-history',conversationId] });
    },
  });

  const cancel = useMutation({
    mutationFn: () => client.post(`/commands/${progress?.command_id || active?.command_id}/cancel`, {
      reason: 'Cancelled by the authenticated user.',
    }),
    onSuccess: ({ data }) => {
      setProgress((prev) => ({ ...prev, status: data.status }));
      qc.invalidateQueries({ queryKey: ['command-history',conversationId] });
    },
  });

  // Background SSE progress streaming with polling fallback (Phase 8.5 & 9.4)
  useEffect(() => {
    const id = progress?.command_id;
    if (!id || !progress?.queued || progress?.status === 'scheduled') return;

    let stream;
    let pollTimer;
    let stopped = false;
    const api = import.meta.env.VITE_API_URL || '/api/v1';
    const terminalStatuses = ['succeeded', 'failed', 'partially_completed', 'blocked', 'cancelled'];

    function applyUpdate(payload) {
      setProgress((current) => ({
        ...current,
        ...payload,
        command_id: id,
        queued: !terminalStatuses.includes(payload.status),
      }));
      if (terminalStatuses.includes(payload.status)) {
        stopped = true;
        if (stream) stream.close();
        if (pollTimer) clearInterval(pollTimer);
        setSseActive(false);
        qc.invalidateQueries({ queryKey: ['command-history', conversationId] });
      }
    }

    function startPolling() {
      if (stopped || pollTimer) return;
      const pollOnce = () => {
        client.get(`/commands/${id}`).then((r) => applyUpdate(r.data)).catch(() => {});
      };
      pollOnce();
      pollTimer = setInterval(pollOnce, 2500);
    }

    try {
      stream = new EventSource(`${api}/commands/${id}/stream`, { withCredentials: true });

      stream.onopen = () => {
        if (!stopped) setSseActive(true);
      };

      stream.addEventListener('command.progress', (event) => {
        try {
          applyUpdate(JSON.parse(event.data));
        } catch {
          // ignore parse error
        }
      });

      stream.onerror = () => {
        // Fallback: close failing SSE and poll with Axios (refreshes expired JWT if needed)
        setSseActive(false);
        if (stream) stream.close();
        startPolling();
      };
    } catch {
      setSseActive(false);
      startPolling();
    }

    return () => {
      stopped = true;
      if (stream) stream.close();
      if (pollTimer) clearInterval(pollTimer);
    };
  }, [progress?.command_id, progress?.queued, progress?.status, conversationId, qc]);

  function submit(e) {
    e.preventDefault();
    if (interpretInFlightRef.current || interpret.isPending) return;
    const request=text.trim();
    if(!request)return;
    interpretInFlightRef.current = true;
    const localId = crypto.randomUUID();
    const controller = new AbortController();
    interpretAbortRef.current = controller;
    setActive(null);
    setProgress(null);
    setChatMessages(messages=>[...messages,{localId,question:request,reply:'',mode:'pending'}]);
    setText('');
    interpret.mutate({text:request,idempotency_key:crypto.randomUUID(),conversation_id:conversationId,localId,controller});
  }

  function retryMessage(question, localId) {
    if (interpretInFlightRef.current || interpret.isPending) return;
    interpretInFlightRef.current = true;
    const retryId = crypto.randomUUID();
    const controller = new AbortController();
    interpretAbortRef.current = controller;
    setChatMessages((messages) => messages.map((message) => (
      (localId ? message.localId === localId : (message.mode === 'failed' && message.question === question))
        ? { ...message, localId: retryId, mode: 'pending', reply: '' }
        : message
    )));
    interpret.mutate({ text: question, idempotency_key: crypto.randomUUID(), conversation_id: conversationId, localId: retryId, controller });
  }

  function cancelInterpret() {
    interpretAbortRef.current?.abort?.();
  }

  // Parse Step 9.4 plan contract: [{step, tool, resolved_targets, effect_summary, requires_confirmation}]
  const planSteps = Array.isArray(active?.plan) ? active.plan
    : (active?.plan?.steps || (active?.plan ? [active.plan] : []))
      .concat(progress?.interpreted_plan?.steps || []);
  const firstStep = planSteps[0] || {};
  const targetEntries = planSteps.length > 1
    ? planSteps.flatMap((step) => step.resolved_targets || [])
    : (firstStep.resolved_targets || active?.plan?.resolved_targets || []);
  const uniqueTargets = new Map();
  targetEntries.forEach((target, index) => {
    const key = target.fdr_id != null ? `fdr:${target.fdr_id}`
      : target.workflow_id != null ? `workflow:${target.workflow_id}`
        : target.notification_id != null ? `notification:${target.notification_id}`
          : `target:${index}`;
    if (!uniqueTargets.has(key)) uniqueTargets.set(key, target);
  });
  const targets = [...uniqueTargets.values()];
  const effectSummary = planSteps.length > 1
    ? planSteps.map((step) => step.effect_summary).filter(Boolean).join(' ')
    : (firstStep.effect_summary || active?.plan?.effect_summary);
  const toolName = planSteps.length > 1
    ? `${planSteps.length} registered steps`
    : (firstStep.tool || active?.plan?.tool || active?.plan?.intent);
  const confirmedCommandStatus = active?.command_id === progress?.command_id &&
    ['confirmed','scheduled','running','succeeded','failed','partially_completed','blocked','cancelled'].includes(progress?.status)
    ? progress.status : null;

  return (
    <section>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.14em] text-indigo-700">
            {portalLabel || (adminMode ? 'Super Admin · Read-only command subset' : 'AICTE Official · Natural-Language Command Center')}
          </p>
          <h1 className="mb-1 mt-1 text-3xl font-bold tracking-tight text-slate-950">Command Center</h1>
        </div>
        {progress?.queued && (
          <span className={`rounded-full px-3 py-1 text-xs font-semibold ${sseActive ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>
            {sseActive ? '● SSE Live Stream' : '○ Polling Fallback (3s)'}
          </span>
        )}
      </div>

      <p className="mb-6 max-w-3xl text-sm text-slate-600">
        Ask in your own words about authorized FDR details, verification observations, discrepancies, or workflow status.
        Answers use records you are authorized to see; the assistant cannot certify that an FDR is genuine.
        Supported changes use allowlisted tools and require confirmation where appropriate.
      </p>

      <div className="cc-summary-grid mb-5">
        {[['Execution history', historyItems.length, 'Saved commands'], ['In progress', historyItems.filter((item) => ['confirmed','running'].includes(item.status)).length, 'Queued or running'], ['Needs review', historyItems.filter((item) => ['failed','blocked','partially_completed'].includes(item.status)).length, 'Incomplete executions']].map(([label, value, hint]) => <article className="cc-summary-card" key={label}><span>{label}</span><strong>{value}</strong><small>{hint}</small></article>)}
      </div>
      <form onSubmit={submit} className="cc-composer mb-5 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
        <label className="block text-sm font-semibold text-slate-800">
          Ask a question or describe an FDR task
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="mt-3 min-h-20 w-full resize-y rounded-xl border border-slate-200 bg-slate-50/70 p-3 text-sm outline-none transition focus:border-indigo-400 focus:bg-white focus:ring-4 focus:ring-indigo-100"
            placeholder="Ask about authorized FDR records, discrepancies, maturity, or describe an operation…"
            minLength={1}
            maxLength={2000}
            required
          />
        </label>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            disabled={interpret.isPending}
            className="rounded-lg bg-indigo-700 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-indigo-800 disabled:opacity-50"
          >
            {interpret.isPending ? 'Preparing…' : 'Send'}
          </button>
          {interpret.isPending && (
            <button
              type="button"
              onClick={cancelInterpret}
              aria-label="Stop response"
              className="rounded-lg border border-slate-300 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
            >
              Stop
            </button>
          )}
        </div>
      </form>

      <AgentMemoryPanel commandId={progress?.command_id} />
      <EmailNotificationSettings />
      <ScheduleManager />

      {visibleChatMessages.length > 0 && (
        <section className="mt-5 space-y-3" aria-label="Assistant conversation" aria-live="polite">
          {visibleChatMessages.map((message, index) => (
            <article key={message.localId || message.commandId || `${index}-${message.question}`} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-sm font-semibold text-slate-700">{message.question}</p>
              {message.mode === 'pending' && !message.reply && <AnswerSkeleton className="mt-3" />}
              {message.mode === 'chat' && message.reply && <AIResponseRenderer content={`Assistant: ${message.reply}`} className="mt-3"/>}
              {message.mode === 'failed' && (
                <div role="alert" className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900">
                  <span>{message.reply || 'That request could not be completed. Please try again.'}</span>
                  <button
                    type="button"
                    onClick={() => retryMessage(message.question, message.localId)}
                    disabled={interpret.isPending}
                    className="rounded-lg border border-rose-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-rose-900 hover:bg-rose-100 disabled:opacity-50"
                  >
                    Try again
                  </button>
                </div>
              )}
            </article>
          ))}
        </section>
      )}

      {active && (
        <article className="mt-5 rounded-xl border border-indigo-200 bg-white p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-semibold">Execution plan</h2>
          </div>
          <p className="mt-1 text-sm text-slate-700">{effectSummary}</p>
          {planSteps.length > 0 && (
            <ol className="mt-4 space-y-2 rounded-lg border bg-slate-50 p-3 text-sm">
              {planSteps.map((step, index) => (
                <li key={`${step.task_id || step.step || index}-${step.tool}`}>
                  <span className="font-semibold">Task {index + 1}: {taskLabel(step.tool)}</span>
                  {step.requires_confirmation && <span className="ml-2 text-xs text-amber-800">confirmation required</span>}
                  <p className="mt-1 text-slate-600">{step.effect_summary}</p>
                  {step.execution_steps?.length > 0 && (
                    <ol className="mt-2 ml-4 list-decimal space-y-1 border-l-2 border-slate-200 pl-4 text-xs text-slate-600">
                      {step.execution_steps.map((substep) => (
                        <li key={substep.step}>{substep.label}</li>
                      ))}
                    </ol>
                  )}
                </li>
              ))}
            </ol>
          )}

          <h3 className="mt-4 font-medium text-slate-900">
            Server-resolved targets ({targets.length})
          </h3>
          {targets.length === 0 ? (
            <p className="mt-2 text-xs italic text-slate-500">No targets matched the criteria.</p>
          ) : (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
              {targets.map((target, index) => (
                <li key={`${target.fdr_id || target.workflow_id || target.notification_id || 'target'}-${index}`}>
                  <strong>{target.fdr_number || `FDR #${target.fdr_id || '—'}`}</strong>
                  {target.fdr_id != null ? ` · record #${target.fdr_id}` : ''}
                  {target.bank_name ? ` · ${target.bank_name}` : ''}
                  {target.amount != null ? ` · amount ${Number(target.amount).toLocaleString()}` : ''}
                  {target.maturity_date ? ` · matures ${target.maturity_date}` : ''}
                  {target.record_status ? ` · ${target.record_status}` : ''}
                  {target.lifecycle_state ? ` · ${target.lifecycle_state}` : ''}
                  {target.duplicate_reference && (
                    <span className="ml-2 font-semibold text-amber-800">duplicate FDR number; distinguish by record #</span>
                  )}
                  {target.error ? ` · error: ${target.error}` : ''}
                </li>
              ))}
            </ul>
          )}

          {active.warnings?.length > 0 && (
            <div className="mt-3 rounded bg-amber-50 p-3 text-xs text-amber-900">
              {active.warnings.map((w, idx) => (
                <p key={idx}>⚠️ {w}</p>
              ))}
            </div>
          )}

          <div className="mt-4 rounded-lg bg-slate-50 p-3 text-xs text-slate-600">
            ℹ️ Target case states are checked at confirmation. Scheduled read-only queries fetch current authorized data when they run.
          </div>

          {active.requires_confirmation ? (
            <button
              onClick={() => confirm.mutate()}
              disabled={confirm.isPending || Boolean(confirmedCommandStatus)}
              className="mt-4 rounded-lg bg-indigo-950 px-4 py-2 font-semibold text-white disabled:opacity-50"
            >
              {confirm.isPending ? 'Confirming…' : confirmedCommandStatus === 'scheduled' ? 'Follow-up scheduled'
                : confirmedCommandStatus === 'confirmed' ? 'Command queued'
                : confirmedCommandStatus === 'running' ? 'Command running'
                  : confirmedCommandStatus === 'succeeded' ? 'Command completed'
                    : confirmedCommandStatus === 'failed' ? 'Command failed'
                    : confirmedCommandStatus === 'cancelled' ? 'Command cancelled'
                      : active.scheduled_at ? 'Confirm scheduled follow-up' : 'Confirm and execute'}
            </button>
          ) : (
            <p className={`mt-4 rounded p-3 text-sm ${active.status==='succeeded'?'bg-green-50 text-green-900':active.status==='failed'?'bg-red-50 text-red-900':'bg-blue-50 text-blue-900'}`}>
              {active.status==='succeeded'?'✓ Read-only query completed using authorized portal data.':
                active.status==='failed'?'The query failed; no successful result was produced.':
                  'Read-only query queued; results will appear when execution finishes.'}
            </p>
          )}

          {confirm.isError && (
            <p role="alert" className="mt-3 text-sm text-red-700">
              {userFacingError(confirm.error, 'This plan is no longer current or could not be confirmed. Please build it again and retry.')}
            </p>
          )}
        </article>
      )}

      {progress && (
        <article className="cc-execution mt-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="font-semibold text-slate-900">
                Command #{progress.command_id} · <span className="uppercase text-indigo-700">{progress.status}</span>
              </h2>
              <p className="mt-1 text-sm text-slate-600">
                {progress.status === 'scheduled' ? `Read-only follow-up scheduled${progress.scheduled_at ? ` for ${new Date(progress.scheduled_at).toLocaleString()}` : ''}.`
                  : progress.execution?.stage === 'dispatch_recovery' ? 'Delivery was retried because no worker claimed this command.'
                  : progress.status === 'confirmed' ? 'Waiting for an available command worker.'
                  : progress.execution?.stage === 'executing_tool' ? 'A registered operation is running.'
                   : progress.execution?.stage === 'waiting_workflows'
                     ? 'Waiting for the linked FDR workflows to finish; this command is not complete yet.'
                   : progress.status === 'running' ? (progress.current_step
                  ? `Reviewing the requested FDR information. ${progress.current_step}.`
                  : 'Reviewing the requested FDR information.')
                  : progress.status === 'succeeded' ? 'The planned operations have completed.'
                    : progress.status === 'partially_completed' ? 'Some steps completed, but the full request remains incomplete.'
                      : progress.status === 'blocked' ? 'This request cannot continue because required information is unavailable.'
                        : progress.status === 'failed' ? 'The request could not be completed.'
                          : progress.status === 'cancelled' ? 'The request was cancelled.' : 'Preparing the requested operation.'}
              </p>
            </div>
            {['planned', 'confirmed', 'scheduled', 'running'].includes(progress.status) && (
              <button
                onClick={() => cancel.mutate()}
                disabled={cancel.isPending}
                className="rounded border border-red-300 px-3 py-1 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
              >
                {cancel.isPending ? 'Stopping…' : 'Cancel command'}
              </button>
            )}
          </div>
          {progress.execution && (
            <p className="mt-2 text-xs text-slate-500">
              Stage: {progress.execution.stage || progress.status}
              {progress.execution.queue_name ? ` · queue ${progress.execution.queue_name}` : ''}
              {progress.execution.queue_wait_ms != null
                ? ` · queue wait ${(progress.execution.queue_wait_ms / 1000).toFixed(1)}s` : ''}
              {progress.execution.dispatch_recovery_attempts
                ? ` · delivery recovery ${progress.execution.dispatch_recovery_attempts}` : ''}
            </p>
          )}
          {progress.workflow_references?.length > 0 && (
            <ul className="mt-2 space-y-1 text-xs text-slate-600">
              {progress.workflow_references.map((reference) => (
                <li key={`${reference.workflow_id}-${reference.task_id}`}>
                  FDR workflow #{reference.workflow_id} · {reference.status}
                </li>
              ))}
            </ul>
          )}

          {(() => {
            const visibleTasks = planSteps.length
              ? planSteps.map((task, index) => {
                const saved = (progress.steps || []).find((item) =>
                  item.task_id === task.task_id || item.step === (task.step || index + 1));
                const hasPersistedPhases = Array.isArray(saved?.execution_steps)
                  && saved.execution_steps.length > 0;
                const phases = hasPersistedPhases
                  ? saved.execution_steps
                  : saved && saved.status !== 'pending'
                    ? [{
                      step: 1,
                      label: 'Task result (detailed phase status unavailable)',
                      status: saved.status,
                    }]
                    : task.execution_steps || [];
                return {
                  ...task,
                  ...saved,
                  step: task.step || index + 1,
                  task_id: task.task_id || saved?.task_id,
                  tool: task.tool || saved?.tool,
                  status: saved?.status || 'pending',
                  execution_steps: phases,
                };
              })
              : (progress.steps || []);
            const allPhases = visibleTasks.flatMap((task) =>
              task.execution_steps?.length
                ? task.execution_steps
                : [{ status: task.status }]
            );
            const done = allPhases.filter((step) => step.status === 'succeeded').length;
            const total = allPhases.length;
            const completedTasks = visibleTasks.filter((task) => task.status === 'succeeded').length;
            const counts = {
              completed: done,
              running: allPhases.filter((step) => step.status === 'running').length,
              waiting: allPhases.filter((step) => step.status === 'waiting').length,
              pending: allPhases.filter((step) => step.status === 'pending').length,
              failed: allPhases.filter((step) => step.status === 'failed').length,
              blocked: allPhases.filter((step) => step.status === 'blocked').length,
            };
            const percentage = progress.status === 'succeeded' ? 100
              : Math.min(99, total ? Math.round(done / total * 100) : 0);
            const isRunning = progress.status === 'running' &&
              progress.execution?.stage !== 'waiting_workflows';
            const isQueued = progress.status === 'confirmed';
            const hasMeasuredProgress = progress.status === 'succeeded' || done > 0;
            const claimedAt = progress.execution?.claimed_at
              ? Date.parse(progress.execution.claimed_at) : NaN;
            const elapsedSeconds = Number.isFinite(claimedAt)
              ? Math.max(0, (clockNow - claimedAt) / 1000) : 0;
            const estimatedSecondsRemaining = isRunning && done > 0 && done < total &&
              elapsedSeconds > 0
              ? elapsedSeconds * (total - done) / done : null;
            return (
              <>
                <div className="mb-4 flex flex-wrap gap-2 border-b border-slate-100 pb-3">
                  {[['plan','Execution plan'],['timeline','Timeline'],['logs','Execution events']].map(([key,label])=><button key={key} type="button" onClick={()=>setExecutionTab(key)} className={`rounded-lg px-3 py-2 text-xs font-semibold ${executionTab===key?'bg-indigo-50 text-indigo-800':'text-slate-500 hover:bg-slate-50'}`}>{label}</button>)}
                </div>
                {executionTab === 'plan' && <ExecutionGraph tasks={visibleTasks} plan={planSteps} commandStatus={progress.status}/>}
                {executionTab === 'logs' && <ExecutionGraph tasks={visibleTasks} plan={planSteps} commandStatus={progress.status} logs/>}
                <div className="mt-5" aria-label="Execution progress">
                  <div className="mb-1 flex justify-between text-sm">
                    <span className="font-medium">
                       {progress.status === 'scheduled' ? 'Scheduled · waiting for its run time'
                         : isQueued ? 'Queued · waiting for a worker'
                           : progress.execution?.stage === 'waiting_workflows'
                             ? 'Waiting for background workflows · command is still in progress'
                           : isRunning && !hasMeasuredProgress
                            ? `Working${progress.current_step ? ` · ${progress.current_step}` : '…'}`
                           : `${percentage}% completed · ${completedTasks} of ${visibleTasks.length} tasks · ${done} of ${total} steps`}
                    </span>
                    {(hasMeasuredProgress && progress.status !== 'succeeded') || isRunning ? (
                      <span className="flex flex-col items-end text-slate-500">
                        {hasMeasuredProgress && progress.status !== 'succeeded' && (
                          <span>{Math.max(0, 100 - percentage)}% remaining</span>
                        )}
                        {isRunning && (
                          <span
                            className="font-medium text-indigo-700"
                            title="Estimate updates every second and recalculates when execution steps complete."
                            aria-live="polite"
                          >
                            {estimatedSecondsRemaining != null
                              ? `Est. ${formatRemainingTime(estimatedSecondsRemaining)} left`
                              : done >= total && total > 0
                                ? 'Finishing up…'
                                : 'Estimating time left…'}
                          </span>
                        )}
                      </span>
                    ) : null}
                  </div>
                  <div
                    role="progressbar"
                    aria-label="Execution progress"
                    aria-valuemin={hasMeasuredProgress ? 0 : undefined}
                    aria-valuemax={hasMeasuredProgress ? 100 : undefined}
                    aria-valuenow={hasMeasuredProgress ? percentage : undefined}
                    aria-valuetext={hasMeasuredProgress
                      ? `${percentage}% complete; ${completedTasks} of ${visibleTasks.length} tasks and ${done} of ${total} steps completed`
                      : progress.status === 'scheduled' ? 'Scheduled; waiting for run time'
                        : isQueued ? 'Queued; waiting for a worker' : 'Work in progress'}
                    className="h-3 overflow-hidden rounded-full bg-slate-200"
                  >
                    {progress.status === 'scheduled' ? (
                      <div className="h-full w-full bg-slate-300" />
                    ) : hasMeasuredProgress ? (
                      <div className="flex h-full">
                        <div className="h-full rounded-l-full bg-indigo-700 transition-[width] duration-500"
                          style={{ width: `${percentage}%` }} />
                        {isRunning && percentage < 100 && (
                          <div className="h-full min-w-2 flex-1 animate-pulse bg-indigo-300" />
                        )}
                      </div>
                    ) : (
                      <div className="h-full w-1/3 animate-pulse rounded-full bg-indigo-500" />
                    )}
                  </div>
                </div>
                <ol className="mt-4 space-y-2">
                  {visibleTasks.map((task, index) => (
                    <li className="rounded-lg border p-3 text-sm" key={task.task_id || index}>
                      <div className="flex items-start justify-between gap-3">
                        <span className="font-medium">
                          Task {index + 1}: {taskLabel(task.tool)}{task.task_id ? ` · ${task.task_id}` : ''}
                        </span>
                        <span className={`shrink-0 font-semibold ${
                        task.status === 'succeeded' ? 'text-green-700'
                            : ['failed', 'blocked'].includes(task.status) ? 'text-red-700'
                               : task.status === 'running' ? 'text-indigo-700'
                                 : task.status === 'waiting' ? 'text-amber-700' : 'text-slate-500'
                        }`}>{task.status === 'succeeded' ? 'Completed' : task.status === 'running' ? 'In progress'
                          : task.status === 'failed' ? 'Failed' : task.status === 'blocked' ? 'Blocked'
                            : task.status === 'cancelled' ? 'Cancelled'
                              : task.status === 'waiting' ? 'Waiting for workflow' : 'Pending'}</span>
                      </div>
                      {task.execution_steps?.length > 0 && (
                        <ol className="mt-2 ml-4 list-decimal space-y-1 border-l-2 border-slate-200 pl-4 text-xs">
                          {task.execution_steps.map((substep) => (
                            <li key={substep.step} className="flex justify-between gap-3">
                              <span>{substep.label}</span>
                              <span className={`shrink-0 font-medium ${
                                substep.status === 'succeeded' ? 'text-green-700'
                                  : ['failed', 'blocked'].includes(substep.status) ? 'text-red-700'
                                     : substep.status === 'running' ? 'text-indigo-700'
                                       : substep.status === 'waiting' ? 'text-amber-700' : 'text-slate-500'
                              }`}>{substep.status === 'succeeded' ? 'Completed'
                                : substep.status === 'running' ? 'In progress'
                                  : substep.status === 'failed' ? 'Failed'
                                    : substep.status === 'blocked' ? 'Blocked'
                                       : substep.status === 'cancelled' ? 'Cancelled'
                                         : substep.status === 'waiting' ? 'Waiting for workflow' : 'Pending'}</span>
                            </li>
                          ))}
                        </ol>
                      )}
                    </li>
                  ))}
                </ol>
                <p className="mt-2 text-xs text-slate-600" aria-live="polite">
                  Tasks: completed {completedTasks}/{visibleTasks.length}. Steps: completed {counts.completed}/{total} · Running {counts.running} · Waiting {counts.waiting} · Pending {counts.pending} · Failed {counts.failed} · Blocked {counts.blocked}
                </p>
              </>
            );
          })()}

          {progress.result_summary && (
            (() => {
              const answerSteps = (progress.steps || []).filter((step) => step.result?.answer);
              const resultLink = progress.command_id ? (
                <Link
                  to={`results/${progress.command_id}`}
                  className="inline-flex rounded-lg border border-indigo-200 px-3 py-2 text-sm font-medium text-indigo-800 hover:bg-indigo-50"
                >
                  Open detailed result
                </Link>
              ) : null;
              if (!answerSteps.length) {
                return <div className="mt-3 rounded bg-slate-50 p-4">
                  <AIResponseRenderer content={progress.result_summary}/>
                  {resultLink && <div className="mt-3">{resultLink}</div>}
                </div>;
              }
              return (
                <div className="mt-3 space-y-3 rounded-lg bg-slate-50 p-4">
                  {answerSteps.map((step) => (
                    <section key={step.task_id || step.step || step.tool}>
                      {answerSteps.length > 1 && (
                        <h4 className="mb-1 text-sm font-semibold text-slate-700">
                          {step.step ? `Step ${step.step}: ` : ''}{taskLabel(step.tool)}
                        </h4>
                      )}
                      <AIResponseRenderer content={step.result.answer}/>
                      <StructuredToolResult step={step} />
                      {step.result?.data && <AIResponseRenderer data={step.result.data}/>}
                    </section>
                  ))}
                  {resultLink && <div className="pt-1">{resultLink}</div>}
                </div>
              );
            })()
          )}

          {cancel.isError && (
            <p role="alert" className="mt-3 text-sm text-red-700">
              {userFacingError(cancel.error, 'The command could not be cancelled. Please try again.')}
            </p>
          )}
        </article>
      )}

      <div className="mb-3 mt-8 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xl font-semibold">{showAllHistory ? 'Command history · newest first' : 'Previous commands'}</h2>
        {(historyItems.length > 0 || chatMessages.length > 1) && (
          <button
            type="button"
            aria-expanded={showAllHistory}
            onClick={() => setShowAllHistory((visible) => !visible)}
            className="rounded-lg border border-indigo-200 px-3 py-2 text-sm font-medium text-indigo-800 hover:bg-indigo-50"
          >
            {showAllHistory ? 'Hide previous results' : `Show previous results (${historyItems.length})`}
          </button>
        )}
      </div>
      {history.isLoading ? (
        <p>Loading command history…</p>
      ) : history.isError ? (
        <p role="alert" className="text-red-700">Could not load command history.</p>
      ) : !historyItems.length ? (
        showAllHistory ? <p className="text-sm text-slate-500">No saved command results yet.</p> : null
      ) : (
        showAllHistory && <div className="space-y-2">
          {visibleHistoryItems.map((item) => (
            <button
              key={item.id}
              onClick={() => {
                setActive(null);
                client
                  .get(`/commands/${item.id}`)
                  .then((r) =>
                    setProgress({
                      ...r.data,
                      command_id: item.id,
                      queued: ['confirmed', 'scheduled', 'running'].includes(r.data.status),
                    })
                  )
              }}
              className="w-full rounded-xl border border-slate-200 bg-white p-4 text-left text-sm shadow-sm hover:border-indigo-300 hover:shadow"
            >
              <span className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium text-slate-900">{item.raw_command}</span>
                <span className={`rounded-full px-2 py-1 text-xs font-semibold ${['succeeded'].includes(item.status)?'bg-emerald-50 text-emerald-700':['failed','blocked'].includes(item.status)?'bg-red-50 text-red-700':'bg-indigo-50 text-indigo-700'}`}>{item.status}</span>
              </span>
              <span className="mt-1 block text-xs text-slate-500">
                {item.created_at ? new Date(item.created_at).toLocaleString() : 'Time not recorded'}
              </span>
              {item.result_summary && (
                <span className="mt-2 block border-t pt-2 text-left text-slate-700">{item.result_summary}</span>
              )}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
