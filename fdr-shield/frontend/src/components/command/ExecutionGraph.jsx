import { useMemo, useState } from 'react';
import { Activity, Check, Circle, Clock3, GitBranch, X } from 'lucide-react';

const statusLabel = (status) => ({ succeeded:'Completed', completed:'Completed', running:'Running', failed:'Failed', blocked:'Blocked', requires_approval:'Approval required', waiting:'Waiting', skipped:'Skipped', pending:'Pending' })[status] || 'Pending';
const dateTime = (value) => value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : null;
const FINISHED = new Set(['succeeded', 'failed', 'partially_completed', 'blocked', 'cancelled']);
const RESOLVED = new Set(['succeeded', 'failed', 'skipped', 'blocked', 'cancelled']);
const hasStarted = (status) => Boolean(status) && status !== 'pending';

const taskTitle = (task) => task.objective || task.description || task.effect_summary || task.tool || `Task ${task.step}`;

function normalizePhases(task) {
  const source = Array.isArray(task.execution_steps) ? task.execution_steps : [];
  if (source.length) {
    return source.map((phase, index) => {
      const step = Number.isInteger(phase.step) ? phase.step : index + 1;
      return {
        ...phase,
        id: `${task.task_id}:step-${step}`,
        step,
        label: phase.label || phase.description || taskTitle(task) || `Step ${step}`,
        status: phase.status || 'pending',
        task_id: task.task_id,
        task_step: task.step,
      };
    });
  }
  return [{
    id: `${task.task_id}:step-1`,
    step: 1,
    label: taskTitle(task),
    status: task.status || 'pending',
    task_id: task.task_id,
    task_step: task.step,
    synthetic: true,
  }];
}

const phaseClass = (status, selected) => {
  const base = status === 'succeeded' ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
    : status === 'running' ? 'is-running border-indigo-300 bg-indigo-50 text-indigo-800'
      : status === 'failed' || status === 'blocked' ? 'border-red-200 bg-red-50 text-red-800'
        : status === 'waiting' || status === 'requires_approval' ? 'border-amber-200 bg-amber-50 text-amber-800'
          : 'border-slate-200 bg-white text-slate-600';
  return `${base}${selected ? ' outline outline-2 outline-indigo-300' : ''}`;
};

export default function ExecutionGraph({ tasks = [], plan = [], commandStatus, logs = false }) {
  const [selectedId, setSelectedId] = useState(null);

  const { allTasks, shownTasks, phasesTotal, phasesShown } = useMemo(() => {
    const source = tasks.length ? tasks : plan;
    const rows = source.map((task, index) => ({
      ...task,
      task_id: task.task_id || `step-${index + 1}`,
      step: task.step || index + 1,
      status: task.status || (FINISHED.has(commandStatus) ? 'succeeded' : 'pending'),
    }));
    const ids = new Map(rows.flatMap((row) => [[row.task_id, row.task_id], [String(row.step), row.task_id]]));
    const dependencies = (row) => [...new Set([
      ...(row.depends_on_tasks || row.dependencies || []),
      ...(Number.isInteger(row.depends_on) ? [rows[row.depends_on - 1]?.task_id].filter(Boolean) : []),
    ].map((id) => ids.get(String(id))).filter((id) => id && id !== row.task_id))];

    const allTasks = rows.map((row) => {
      const task = { ...row, dependencies: dependencies(row) };
      return { ...task, title: taskTitle(task), phases: normalizePhases(task) };
    });

    const byId = new Map(allTasks.map((task) => [task.task_id, task]));
    const finished = FINISHED.has(commandStatus);
    const predecessor = new Map(allTasks.map((task, index) => [task.task_id, allTasks[index - 1]?.task_id]));
    // Reveal a task only when it has actually started, or when everything it
    // depends on has resolved. Pending future tasks stay hidden; no synthetic
    // progress is drawn. A task that starts out of order is revealed at once.
    const isTaskRevealable = (task) => {
      if (finished || hasStarted(task.status)) return true;
      const deps = task.dependencies.length
        ? task.dependencies
        : [predecessor.get(task.task_id)].filter(Boolean);
      return deps.every((dep) => RESOLVED.has(byId.get(dep)?.status));
    };
    let visible = finished ? allTasks : allTasks.filter(isTaskRevealable);
    if (!visible.length) visible = allTasks.slice(0, 1);

    const shownTasks = visible.map((task) => {
      // Inside a task, a phase appears only when it has started or when the
      // phase before it resolved. The first phase is the visible next step.
      const visiblePhases = task.phases.filter((phase, index) => {
        if (finished || task.status === 'succeeded' || hasStarted(phase.status)) return true;
        if (index === 0) return true;
        return RESOLVED.has(task.phases[index - 1].status);
      });
      return { ...task, visiblePhases: visiblePhases.length ? visiblePhases : task.phases.slice(0, 1) };
    });

    return {
      allTasks,
      shownTasks,
      phasesTotal: allTasks.reduce((count, task) => count + task.phases.length, 0),
      phasesShown: shownTasks.reduce((count, task) => count + task.visiblePhases.length, 0),
    };
  }, [tasks, plan, commandStatus]);

  if (!allTasks.length) return <div className="rounded-xl border border-dashed p-6 text-center text-sm text-slate-500">Execution plan and task-level details are unavailable for this command.</div>;

  if (logs) {
    const events = allTasks.flatMap((task) => [
      ...(task.tool_calls || []).map((call) => ({ label: call.tool || task.tool, status: call.stage, occurred_at: call.occurred_at, tool: call.tool || task.tool, task_id: task.task_id })),
      ...(task.execution_steps || []).map((phase) => ({ ...phase, tool: task.tool, task_id: task.task_id })),
      ...(!task.tool_calls?.length && !task.execution_steps?.length && (task.started_at || task.completed_at || task.error)
        ? [{ label: task.description || task.tool, status: task.status, started_at: task.started_at, completed_at: task.completed_at, error: task.error, tool: task.tool, task_id: task.task_id }]
        : []),
    ]).sort((a, b) => Date.parse(a.occurred_at || a.started_at || a.completed_at || 0) - Date.parse(b.occurred_at || b.started_at || b.completed_at || 0));
    return events.length ? <ol className="divide-y divide-slate-100">{events.map((event, index) => <li className="flex gap-3 py-3 text-sm" key={`${event.task_id}-${index}`}><span className="shrink-0 font-mono text-xs text-slate-400">{dateTime(event.occurred_at || event.started_at || event.completed_at) || 'Time not recorded'}</span><span className={`mt-1 size-2 shrink-0 rounded-full ${event.status === 'succeeded' ? 'bg-emerald-500' : event.status === 'failed' ? 'bg-red-500' : event.status === 'running' || event.status === 'started' ? 'animate-pulse bg-indigo-500' : 'bg-slate-300'}`}/><span className="min-w-0"><span className="font-medium text-slate-800">{event.label || event.description || event.tool || 'Execution step'}</span><span className="ml-2 text-xs text-slate-500">{statusLabel(event.status)}{event.tool ? ` · ${event.tool}` : ''}</span>{event.error && <span className="mt-1 block text-xs text-red-700">{event.error}</span>}</span></li>)}</ol>
      : <p className="rounded-xl border border-dashed p-5 text-sm text-slate-500">No persisted execution events are available yet.</p>;
  }

  const shownPhases = shownTasks.flatMap((task) => task.visiblePhases.map((phase) => ({ ...phase, task })));
  const selected = shownPhases.find((phase) => phase.id === selectedId)
    || shownPhases.find((phase) => phase.status === 'running')
    || shownPhases.find((phase) => ['failed', 'blocked', 'requires_approval', 'waiting'].includes(phase.status))
    || shownPhases[0]
    || null;
  const hiddenCount = phasesTotal - phasesShown;

  return <div>
    <div className="mb-3 flex items-center justify-between gap-3">
      <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-500"><GitBranch size={14}/> Agent execution plan</p>
      <span className="text-xs text-slate-400">{phasesShown} of {phasesTotal} steps shown · select for details</span>
    </div>
    <div className="space-y-3" aria-label="Dynamic command execution graph">
      {shownTasks.map((task) => (
        <section
          key={task.task_id}
          className="rounded-xl border border-slate-100 bg-slate-50/60 p-3"
          aria-label={`Task ${task.step}: ${task.title}`}
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <p className="min-w-0 truncate text-xs font-semibold text-slate-700" title={`Task ${task.step}: ${task.title}`}>
              Task {task.step}: {task.title}
            </p>
            <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-medium text-slate-500 ring-1 ring-slate-200">
              {statusLabel(task.status)} · {task.task_id}
            </span>
          </div>
          <div className="flex min-h-[92px] items-center gap-2 overflow-x-auto pb-1">
            {task.visiblePhases.map((phase, index) => {
              const previous = task.visiblePhases[index - 1];
              return (
                <div className="flex shrink-0 items-center gap-2" key={phase.id}>
                  {index > 0 && (
                    <span aria-hidden="true" className={`text-lg font-light ${RESOLVED.has(previous.status) ? 'text-emerald-400' : 'text-slate-300'}`}>→</span>
                  )}
                  <button
                    type="button"
                    onClick={() => setSelectedId(phase.id)}
                    aria-pressed={selected?.id === phase.id}
                    className={`cc-graph-node w-48 rounded-xl border p-3 text-left shadow-sm transition hover:-translate-y-0.5 ${phaseClass(phase.status, selected?.id === phase.id)}`}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span className="text-[10px] font-semibold uppercase tracking-wide">Step {phase.step}</span>
                      {phase.status === 'succeeded' ? <Check size={14}/> : phase.status === 'failed' ? <X size={14}/> : phase.status === 'running' ? <Activity size={14} className="animate-pulse"/> : <Circle size={13}/>}
                    </span>
                    <span className="mt-2 line-clamp-2 text-xs font-semibold" title={phase.label}>{phase.label}</span>
                    <span className="mt-1 block text-[10px]">{statusLabel(phase.status)}</span>
                  </button>
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
    {hiddenCount > 0 && (
      <p className="mt-2 text-xs text-slate-500" aria-live="polite">
        {hiddenCount} upcoming step{hiddenCount === 1 ? '' : 's'} will appear here as the command execution reaches {hiddenCount === 1 ? 'it' : 'them'}.
      </p>
    )}
    {selected && <section className="mt-2 rounded-xl border border-slate-200 bg-slate-50 p-4" aria-live="polite">
      <div className="flex items-start justify-between gap-3"><div><p className="text-xs font-semibold uppercase tracking-wide text-indigo-700">Selected step · {statusLabel(selected.status)}</p><h3 className="mt-1 font-semibold text-slate-900">{selected.label}</h3></div><span className="rounded-full bg-white px-2 py-1 text-xs text-slate-500">{selected.task.tool || selected.task.assigned_agent || 'Agent details unavailable'}</span></div>
      <p className="mt-2 text-sm text-slate-600">Task {selected.task.step}: {selected.task.title}</p>
      <p className="mt-1 text-sm text-slate-600">{selected.detail || selected.task.effect_summary || 'Step details are provided by the persisted command execution.'}</p>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500"><span className="flex items-center gap-1"><Clock3 size={13}/>Started {dateTime(selected.started_at || selected.task.started_at) || 'not recorded'}</span><span>Finished {dateTime(selected.completed_at || selected.task.completed_at) || 'not recorded'}</span><span>Dependencies {selected.task.dependencies.join(', ') || 'None recorded'}</span></div>
      {(selected.error || selected.task.error) && <p className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{selected.error || selected.task.error}</p>}
      {selected.task.result?.answer && <p className="mt-3 text-xs text-slate-500">The task returned a result; open the detailed result below to read it in full.</p>}
    </section>}
  </div>;
}
