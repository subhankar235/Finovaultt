import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';

export default function AgentMemoryPanel({ commandId }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(null);
  const [comment, setComment] = useState('');
  const [notice, setNotice] = useState('');
  const preferenceQuery = useQuery({
    queryKey: ['agent-preference'],
    queryFn: () => client.get('/commands/agent/preference').then((response) => response.data),
  });
  const feedbackQuery = useQuery({
    queryKey: ['agent-feedback'],
    queryFn: () => client.get('/commands/agent/feedback').then((response) => response.data),
  });
  const savePreference = useMutation({
    mutationFn: (preference_text) => client.put('/commands/agent/preference', { preference_text }),
    onSuccess: async () => {
      setNotice('Preference saved. It guides response style only, not permissions or evidence.');
      await queryClient.invalidateQueries({ queryKey: ['agent-preference'] });
    },
  });
  const deletePreference = useMutation({
    mutationFn: () => client.delete('/commands/agent/preference'),
    onSuccess: async () => {
      setDraft('');
      setNotice('Saved preference deleted.');
      await queryClient.invalidateQueries({ queryKey: ['agent-preference'] });
    },
  });
  const submitFeedback = useMutation({
    mutationFn: ({ rating }) => client.post('/commands/agent/feedback', {
      command_id: commandId,
      rating,
      comment: comment.trim() || null,
    }),
    onSuccess: async () => {
      setComment('');
      setNotice('Thanks. Feedback is saved to your account; it does not train or change the agent automatically.');
      await queryClient.invalidateQueries({ queryKey: ['agent-feedback'] });
    },
  });
  const deleteFeedback = useMutation({
    mutationFn: (feedbackId) => client.delete(`/commands/agent/feedback/${feedbackId}`),
    onSuccess: async () => {
      setNotice('Feedback deleted.');
      await queryClient.invalidateQueries({ queryKey: ['agent-feedback'] });
    },
  });
  const preference = draft ?? preferenceQuery.data?.preference_text ?? '';

  return (
    <details className="mt-5 rounded-xl border border-slate-200 bg-white p-4">
      <summary className="cursor-pointer text-sm font-semibold text-slate-800">
        Agent preferences &amp; feedback
      </summary>
      <div className="mt-4 grid gap-5 lg:grid-cols-2">
        <section>
          <h3 className="text-sm font-medium text-slate-800">Saved response preference</h3>
          <p className="mt-1 text-xs text-slate-500">
            Optional, private to your account, and used only as bounded presentation guidance.
            Do not include passwords, secrets, or sensitive case details.
          </p>
          <textarea
            aria-label="Saved agent preference"
            maxLength={1000}
            value={preference}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="For example: Keep summaries brief and use tables for record lists."
            className="mt-2 min-h-20 w-full rounded-lg border border-slate-200 p-3 text-sm"
          />
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={!preference.trim() || savePreference.isPending}
              onClick={() => savePreference.mutate(preference)}
              className="rounded-lg bg-indigo-700 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">
              Save preference
            </button>
            <button type="button" disabled={!preferenceQuery.data?.preference_text || deletePreference.isPending}
              onClick={() => deletePreference.mutate()}
              className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 disabled:opacity-50">
              Delete saved preference
            </button>
          </div>
        </section>
        <section>
          <h3 className="text-sm font-medium text-slate-800">Feedback on this command</h3>
          <p className="mt-1 text-xs text-slate-500">
            Feedback is saved to your account. It does not alter model weights, permissions, or
            future execution decisions automatically.
          </p>
          {commandId ? (
            <>
              <textarea aria-label="Feedback comment" maxLength={500} value={comment}
                onChange={(event) => setComment(event.target.value)}
                placeholder="Optional: what was helpful or incorrect?"
                className="mt-2 min-h-16 w-full rounded-lg border border-slate-200 p-3 text-sm" />
              <div className="mt-2 flex gap-2">
                <button type="button" disabled={submitFeedback.isPending}
                  onClick={() => submitFeedback.mutate({ rating: 'helpful' })}
                  className="rounded-lg border border-emerald-200 px-3 py-2 text-xs font-semibold text-emerald-800">
                  Helpful
                </button>
                <button type="button" disabled={submitFeedback.isPending}
                  onClick={() => submitFeedback.mutate({ rating: 'not_helpful' })}
                  className="rounded-lg border border-amber-200 px-3 py-2 text-xs font-semibold text-amber-800">
                  Not helpful
                </button>
              </div>
            </>
          ) : <p className="mt-2 text-xs text-slate-500">Select a command result to leave feedback.</p>}
          <ul className="mt-3 max-h-32 space-y-2 overflow-y-auto">
            {(feedbackQuery.data || []).map((item) => (
              <li key={item.id} className="flex items-center justify-between gap-2 text-xs text-slate-500">
                <span>Command #{item.command_id ?? '—'} · {String(item.rating || 'feedback').replace('_', ' ')}{item.comment ? ` · ${item.comment}` : ''}</span>
                <button type="button" aria-label={`Delete feedback for command ${item.command_id}`}
                  onClick={() => deleteFeedback.mutate(item.id)}
                  className="shrink-0 text-indigo-700 underline">Delete</button>
              </li>
            ))}
          </ul>
        </section>
      </div>
      {notice && <p role="status" className="mt-3 text-xs text-indigo-700">{notice}</p>}
      {(savePreference.isError || deletePreference.isError || submitFeedback.isError || deleteFeedback.isError) && (
        <p role="alert" className="mt-3 text-xs text-red-700">Could not save that change. Please retry.</p>
      )}
    </details>
  );
}
