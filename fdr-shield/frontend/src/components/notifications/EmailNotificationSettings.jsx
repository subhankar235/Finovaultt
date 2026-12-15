import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';

export default function EmailNotificationSettings() {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState('account');
  const [email, setEmail] = useState('');
  const [message, setMessage] = useState('');
  const settings = useQuery({
    queryKey: ['notification-email-preference'],
    queryFn: () => client.get('/notifications/email-preference').then((response) => response.data),
  });
  useEffect(() => {
    if (!settings.data) return;
    setMode(settings.data.recipient_mode || 'account');
    setEmail(settings.data.custom_email || '');
  }, [settings.data]);
  const save = useMutation({
    mutationFn: () => client.put('/notifications/email-preference', {
      recipient_mode: mode,
      custom_email: mode === 'custom' ? email : null,
    }),
    onSuccess: async ({ data }) => {
      setMessage(data.message || 'Notification recipient preference saved.');
      await queryClient.invalidateQueries({ queryKey: ['notification-email-preference'] });
    },
    onError: () => setMessage('Could not save the notification email setting. Please retry.'),
  });

  return (
    <details className="mt-5 rounded-xl border border-slate-200 bg-white p-4">
      <summary className="cursor-pointer text-sm font-semibold text-slate-800">
        Email notification settings
      </summary>
      {settings.isLoading ? <p className="mt-3 text-sm text-slate-500">Loading settings…</p> : (
        <div className="mt-4 max-w-2xl space-y-3">
          <p className="text-sm text-slate-600">
            Account email: <strong>{settings.data?.account_email || 'Unavailable'}</strong>
          </p>
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input type="radio" name="notification-email-mode" value="account"
              checked={mode === 'account'} onChange={() => setMode('account')} />
            Use my registered account email
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input type="radio" name="notification-email-mode" value="custom"
              checked={mode === 'custom'} onChange={() => setMode('custom')} />
            Send notifications to another email
          </label>
          {mode === 'custom' && (
            <div>
              <label className="block text-sm font-medium text-slate-700" htmlFor="custom-notification-email">
                Custom recipient email
              </label>
              <input id="custom-notification-email" type="email" required maxLength={255}
                autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                placeholder="you@example.com" />
              <p className="mt-1 text-xs text-slate-500">
                {settings.data?.custom_email_verified
                  ? 'This address is verified.'
                  : 'A verification link is required before this address receives notifications.'}
              </p>
            </div>
          )}
          <button type="button" disabled={save.isPending || (mode === 'custom' && !email.trim())}
            onClick={() => save.mutate()}
            className="rounded-lg bg-indigo-700 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">
            {save.isPending ? 'Saving…' : mode === 'custom' ? 'Save and verify email' : 'Use account email'}
          </button>
          {message && <p role="status" className="text-sm text-indigo-700">{message}</p>}
        </div>
      )}
    </details>
  );
}
