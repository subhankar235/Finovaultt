import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { client } from '../../api/client';

export default function VerifyNotificationEmail() {
  const [searchParams] = useSearchParams();
  const [message, setMessage] = useState('Verifying email address…');
  const token = searchParams.get('token');
  useEffect(() => {
    let live = true;
    if (!token) {
      setMessage('This verification link is incomplete.');
      return () => { live = false; };
    }
    client.get('/notifications/email-preference/verify', { params: { token } })
      .then(() => { if (live) setMessage('Email address verified. You can return to NidhiTrack.'); })
      .catch(() => { if (live) setMessage('This verification link is invalid or expired. Request a new one from email settings.'); });
    return () => { live = false; };
  }, [token]);
  return (
    <main className="mx-auto max-w-xl p-8">
      <h1 className="text-2xl font-semibold">Notification email verification</h1>
      <p role="status" className="mt-3 text-slate-700">{message}</p>
      <Link to="/login" className="mt-5 inline-block text-indigo-700 underline">Sign in</Link>
    </main>
  );
}
