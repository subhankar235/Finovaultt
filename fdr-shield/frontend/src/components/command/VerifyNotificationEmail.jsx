import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { client } from '../../api/client';
import ResponseRenderer from '../../components/command/ResponseRenderer';

export default function VerifyNotificationEmail() {
  const [searchParams] = useSearchParams();
  const [message, setMessage] = useState('Review this verification link before confirming.');
  const [status, setStatus] = useState('checking');
  const [submitting, setSubmitting] = useState(false);
  const confirmationInFlight = useRef(false);
  const token = searchParams.get('token');
  useEffect(() => {
    let live = true;
    if (!token) {
      setStatus('invalid');
      setMessage('This verification link is incomplete.');
      return () => { live = false; };
    }
    setStatus('checking');
    client
      .get('/notifications/email-preference/verify/status', { params: { token } })
      .then(({ data }) => {
        if (!live) return;
        if (data.status === 'active') {
          setStatus('ready');
          setMessage('Confirm that you want to verify this notification email.');
        } else if (data.status === 'expired') {
          setStatus('invalid');
          setMessage('This verification link has expired. Request a new one from email settings.');
        } else if (data.status === 'already_used') {
          setStatus('invalid');
          setMessage('This verification link has already been used.');
        } else if (data.status === 'replaced') {
          setStatus('invalid');
          setMessage('This verification link was replaced by a newer request.');
        } else {
          setStatus('invalid');
          setMessage('This verification link is invalid. Request a new one from email settings.');
        }
      })
      .catch((error) => {
        if (!live) return;
        const status = error?.response?.status;
        if (status === 409 || status === 422) {
          setStatus('invalid');
          setMessage(error?.response?.data?.error?.message || 'This verification link is invalid.');
        } else if (status === 404) {
          setStatus('invalid');
          setMessage('Email verification service is unavailable because the backend route is not deployed. Please retry later.');
        } else {
          setStatus('invalid');
          setMessage('Could not contact the verification service. Please check your connection and retry.');
        }
      });
    return () => { live = false; };
  }, [token]);

  async function confirmVerification() {
    if (!token || confirmationInFlight.current) return;
    confirmationInFlight.current = true;
    setSubmitting(true);
    try {
      await client.post('/notifications/email-preference/verify', { token });
      setStatus('success');
      setMessage('Email Verified Successfully. You can return to NidhiTrack.');
    } catch (error) {
      setStatus('invalid');
      const code = error?.response?.data?.error?.code;
      const safeMessages = {
        TOKEN_EXPIRED: 'This verification link has expired. Request a new one from email settings.',
        TOKEN_ALREADY_USED: 'This verification link has already been used.',
        TOKEN_REPLACED: 'This verification link was replaced by a newer request.',
        TOKEN_NOT_FOUND: 'This verification link is invalid. Request a new one from email settings.',
      };
      setMessage(safeMessages[code] || error?.response?.data?.error?.message || 'Could not verify this email.');
    } finally {
      confirmationInFlight.current = false;
      setSubmitting(false);
    }
  }

  return (
    <main className="mx-auto max-w-xl p-8">
      <h1 className="text-2xl font-semibold">Notification email verification</h1>
      <p role="status" className="mt-3 text-slate-700">{message}</p>
      {status === 'ready' && (
        <button type="button" onClick={confirmVerification} disabled={submitting}
          className="mt-5 rounded-lg bg-indigo-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
          {submitting ? 'Verifying…' : 'Verify Email'}
        </button>
      )}
      <Link to="/login" className="mt-5 inline-block text-indigo-700 underline">Sign in</Link>
    </main>
  );
}