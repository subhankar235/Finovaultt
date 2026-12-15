import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';
import { useAuthStore } from '../../store/authStore';

const defaultZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

function localIso(value) {
  return value ? new Date(value).toLocaleString() : '—';
}

function latencySeconds(started, finished) {
  if (!started || !finished) return null;
  const delta = (new Date(finished).getTime() - new Date(started).getTime()) / 1000;
  return Number.isFinite(delta) ? Math.max(0, Math.round(delta)) : null;
}

export default function ScheduleManager() {
  const queryClient = useQueryClient();
  const role = useAuthStore((state) => state.user?.role);
  const portal = role === 'institution' ? 'institution' : role === 'admin' ? 'admin' : 'official';
  const [formOpen, setFormOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [selectedHistory, setSelectedHistory] = useState(null);
  const [name, setName] = useState('');
  const [commandText, setCommandText] = useState('');
  const [timezone, setTimezone] = useState(defaultZone);
  const [mode, setMode] = useState('once');
  const [runAt, setRunAt] = useState('');
  const [frequency, setFrequency] = useState('HOURLY');
  const [interval, setIntervalValue] = useState('1');
  const [rrule, setRrule] = useState('');
  const [notify, setNotify] = useState(true);
  const [message, setMessage] = useState('');

  const schedulesQuery = useQuery({
    queryKey: ['scheduled-tasks'],
    queryFn: () => client.get('/schedules').then((response) => response.data),
    refetchInterval: 15000,
  });
  const historyQuery = useQuery({
    queryKey: ['schedule-executions', selectedHistory],
    queryFn: () => client.get(`/schedules/${selectedHistory}/executions`).then((response) => response.data),
    enabled: Boolean(selectedHistory),
  });
  const selected = useMemo(
    () => (schedulesQuery.data || []).find((item) => item.id === editingId),
    [schedulesQuery.data, editingId],
  );
  useEffect(() => {
    if (!selected) return;
    setName(selected.name);
    setCommandText(selected.command_text);
    setTimezone(selected.timezone);
    setNotify(selected.notify_on_completion);
    if (selected.trigger_definition.mode === 'once') {
      setMode('once');
      setRunAt(selected.trigger_definition.run_at?.slice(0, 16) || '');
    } else {
      setMode('rrule');
      setRrule(selected.trigger_definition.rrule || '');
    }
  }, [selected]);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ['scheduled-tasks'] });
    if (selectedHistory) await queryClient.invalidateQueries({ queryKey: ['schedule-executions', selectedHistory] });
  };
  const save = useMutation({
    mutationFn: () => {
      const trigger_definition = mode === 'once'
        ? { kind: 'temporal', mode: 'once', run_at: runAt }
        : {
          kind: 'temporal',
          mode: 'rrule',
          rrule: rrule.trim() || `FREQ=${frequency};INTERVAL=${Number(interval)}`,
        };
      const body = { name, command_text: commandText, timezone, trigger_definition, notify_on_completion: notify };
      return editingId
        ? client.patch(`/schedules/${editingId}`, body)
        : client.post('/schedules', body);
    },
    onSuccess: async () => {
      setMessage(editingId ? 'Schedule updated.' : 'Schedule created.');
      setEditingId(null);
      setFormOpen(false);
      await refresh();
    },
    onError: (error) => setMessage(error?.response?.data?.error?.message || 'Could not save this schedule.'),
  });
  const control = useMutation({
    mutationFn: ({ id, action }) => action === 'cancel'
      ? client.delete(`/schedules/${id}`)
      : client.post(`/schedules/${id}/${action}`, {}),
    onSuccess: async () => {
      setMessage('Schedule status updated.');
      await refresh();
    },
    onError: (error) => setMessage(error?.response?.data?.error?.message || 'Schedule update failed.'),
  });
  const confirmRun = useMutation({
    mutationFn: async (commandId) => {
      const { data: command } = await client.get(`/commands/${commandId}`);
      if (command.status !== 'planned' || !command.plan_hash) {
        throw new Error('This scheduled action is no longer awaiting confirmation.');
      }
      return client.post(`/commands/${commandId}/confirm`, { plan_hash: command.plan_hash });
    },
    onSuccess: async () => {
      setMessage('Scheduled action confirmed and queued through the normal Command Center safeguards.');
      await refresh();
      await queryClient.invalidateQueries({ queryKey: ['command-history'] });
    },
    onError: (error) => setMessage(error?.response?.data?.error?.message || error.message || 'Could not confirm this scheduled action.'),
  });

  const openNew = () => {
    setEditingId(null);
    setName('');
    setCommandText('');
    setTimezone(defaultZone);
    setMode('once');
    setRunAt('');
    setRrule('');
    setFrequency('HOURLY');
    setIntervalValue('1');
    setNotify(true);
    setMessage('');
    setFormOpen(true);
  };
  const openEdit = (item) => {
    setMessage('');
    setEditingId(item.id);
    setFormOpen(true);
  };

  return (
    <details className="mt-5 rounded-xl border border-slate-200 bg-white p-4">
      <summary className="cursor-pointer text-sm font-semibold text-slate-800">
        Scheduled tasks
      </summary>
      <div className="mt-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-slate-600">
            Time-based schedules run through the existing Command Center. Mutating commands still
            require the existing confirmation; unsupported event/condition triggers are rejected.
          </p>
          <button type="button" onClick={openNew}
            className="rounded-lg bg-indigo-700 px-3 py-2 text-xs font-semibold text-white">
            Create schedule
          </button>
        </div>

        {formOpen && (
          <form className="mt-4 grid gap-3 rounded-lg border border-slate-200 p-4 md:grid-cols-2"
            onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
            <label className="text-sm text-slate-700">
              Schedule name
              <input required maxLength={200} value={name} onChange={(event) => setName(event.target.value)}
                className="mt-1 w-full rounded border border-slate-300 px-3 py-2" />
            </label>
            <label className="text-sm text-slate-700">
              IANA timezone
              <input required value={timezone} onChange={(event) => setTimezone(event.target.value)}
                placeholder="Asia/Kolkata" className="mt-1 w-full rounded border border-slate-300 px-3 py-2" />
            </label>
            <label className="text-sm text-slate-700 md:col-span-2">
              Command to run
              <textarea required maxLength={2000} value={commandText}
                onChange={(event) => setCommandText(event.target.value)}
                placeholder="For example: Show all FDRs approaching maturity"
                className="mt-1 min-h-20 w-full rounded border border-slate-300 px-3 py-2" />
            </label>
            <label className="text-sm text-slate-700">
              Trigger type
              <select value={mode} onChange={(event) => setMode(event.target.value)}
                className="mt-1 w-full rounded border border-slate-300 px-3 py-2">
                <option value="once">One time</option>
                <option value="rrule">Recurring (RFC 5545)</option>
              </select>
            </label>
            {mode === 'once' ? (
              <label className="text-sm text-slate-700">
                Run at (in your selected timezone)
                <input required type="datetime-local" value={runAt}
                  onChange={(event) => setRunAt(event.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 px-3 py-2" />
              </label>
            ) : (
              <div className="text-sm text-slate-700">
                <label>
                  Common interval
                  <div className="mt-1 flex gap-2">
                    <input type="number" min="1" max="999" value={interval}
                      onChange={(event) => setIntervalValue(event.target.value)}
                      className="w-24 rounded border border-slate-300 px-3 py-2" />
                    <select value={frequency} onChange={(event) => setFrequency(event.target.value)}
                      className="rounded border border-slate-300 px-3 py-2">
                      <option value="MINUTELY">minutes</option><option value="HOURLY">hours</option>
                      <option value="DAILY">days</option><option value="WEEKLY">weeks</option>
                      <option value="MONTHLY">months</option>
                    </select>
                  </div>
                </label>
                <label className="mt-2 block">
                  Or enter RRULE
                  <input value={rrule} onChange={(event) => setRrule(event.target.value)}
                    placeholder="FREQ=MONTHLY;BYDAY=MO;BYSETPOS=2"
                    className="mt-1 w-full rounded border border-slate-300 px-3 py-2" />
                </label>
              </div>
            )}
            <label className="flex items-center gap-2 text-sm text-slate-700">
              <input type="checkbox" checked={notify} onChange={(event) => setNotify(event.target.checked)} />
              Email me when each run reaches a terminal status
            </label>
            <div className="flex gap-2 md:col-span-2">
              <button disabled={save.isPending} className="rounded bg-indigo-700 px-3 py-2 text-sm text-white disabled:opacity-50">
                {save.isPending ? 'Saving…' : editingId ? 'Save changes' : 'Create schedule'}
              </button>
              <button type="button" onClick={() => { setFormOpen(false); setEditingId(null); }}
                className="rounded border px-3 py-2 text-sm">Close</button>
            </div>
          </form>
        )}

        {message && <p role="status" className="mt-3 text-sm text-indigo-700">{message}</p>}
        {schedulesQuery.isLoading ? <p className="mt-4 text-sm text-slate-500">Loading schedules…</p> : (
          <div className="mt-4 space-y-3">
            {(schedulesQuery.data || []).length === 0 && (
              <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No schedules yet.</p>
            )}
            {(schedulesQuery.data || []).map((item) => (
              <article key={item.id} className="rounded-lg border border-slate-200 p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h3 className="font-semibold text-slate-800">{item.name}</h3>
                    <p className="mt-1 text-sm text-slate-600">{item.command_text}</p>
                    <p className="mt-1 text-xs text-slate-500">
                      {item.status} · {item.timezone} · Next: {localIso(item.next_run_at)} · Last: {localIso(item.last_run_at)}
                    </p>
                    <p className="mt-1 text-xs text-slate-500">
                      Trigger: {item.trigger_definition?.mode === 'once'
                        ? `Once at ${item.trigger_definition?.run_at}`
                        : item.trigger_definition?.rrule || 'Temporal'}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {item.status === 'active' && <button onClick={() => control.mutate({ id: item.id, action: 'pause' })} className="text-xs text-indigo-700 underline">Pause</button>}
                    {item.status === 'paused' && <button onClick={() => control.mutate({ id: item.id, action: 'resume' })} className="text-xs text-indigo-700 underline">Resume</button>}
                    {['active', 'paused'].includes(item.status) && <button onClick={() => control.mutate({ id: item.id, action: 'cancel' })} className="text-xs text-red-700 underline">Cancel</button>}
                    {['active', 'paused'].includes(item.status) && <button onClick={() => openEdit(item)} className="text-xs text-indigo-700 underline">Edit</button>}
                    <button onClick={() => setSelectedHistory(selectedHistory === item.id ? null : item.id)} className="text-xs text-indigo-700 underline">Run history</button>
                  </div>
                </div>
                {selectedHistory === item.id && (
                    <div className="mt-3 border-t pt-3">
                    {historyQuery.isLoading ? <p className="text-xs text-slate-500">Loading run history…</p> : (
                      (historyQuery.data || []).length === 0
                        ? <p className="text-xs text-slate-500">No executions yet.</p>
                        : <ul className="space-y-2">{historyQuery.data.map((run) => (
                          <li key={run.id} className="flex flex-wrap justify-between gap-2 text-xs text-slate-600">
                            <span>{localIso(run.scheduled_for)} · {run.status}{run.error ? ` · ${run.error}` : ''}</span>
                            <span>
                              Dispatcher {latencySeconds(run.scheduled_for, run.dispatcher_detected_at) ?? '—'}s
                              {' · '}Queue {latencySeconds(run.queued_at, run.started_at) ?? '—'}s
                              {' · '}Trigger {latencySeconds(run.scheduled_for, run.started_at) ?? '—'}s
                              {' · '}Execution {latencySeconds(run.started_at, run.completed_at) ?? '—'}s
                              {' · '}Notification {latencySeconds(run.completed_at, run.notification_sent_at) ?? '—'}s
                            </span>
                            {run.email_delivery && (
                              <span>
                                Email: {run.email_delivery.status} → {run.email_delivery.recipient}
                                {run.email_delivery.delivered_at ? ` · delivered ${localIso(run.email_delivery.delivered_at)}` : ''}
                              </span>
                            )}
                            {run.status === 'awaiting_approval' && run.command_id && (
                              <button type="button" onClick={() => confirmRun.mutate(run.command_id)}
                                disabled={confirmRun.isPending} className="text-amber-800 underline disabled:opacity-50">
                                Review and confirm action
                              </button>
                            )}
                            {run.command_id && <a href={`/${portal}/command/results/${run.command_id}`} className="text-indigo-700 underline">Open command result</a>}
                          </li>
                        ))}</ul>
                    )}
                  </div>
                )}
              </article>
            ))}
          </div>
        )}
      </div>
    </details>
  );
}
