import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertCircle, CheckCircle2, KeyRound, Link2, Loader2, ShieldCheck, Unlink } from 'lucide-react';
import ConfirmDialog from '../../components/common/ConfirmDialog';
import { ErrorState, LoadingState, useToast } from '../../components/common/PageStates';
import GoogleIdentityButton from '../../components/auth/GoogleIdentityButton';
import { getIdentities, linkGoogle, unlinkGoogle } from '../../api/auth.api';

function googleErrorMessage(error, fallback) {
  const status = error?.response?.status;
  const body = error?.response?.data?.error;
  const code = body?.code;
  if (!error?.response) return 'Cannot reach the account service. Check your connection and try again.';
  if (status === 429 || code === 'RATE_LIMITED') return 'Too many attempts. Try again later.';
  if (code === 'GOOGLE_NOT_CONFIGURED') return 'Google Sign-In is not configured on the server.';
  if (code === 'EMAIL_MISMATCH') return 'Use the Google account with the same email address as this account.';
  if (code === 'GOOGLE_ALREADY_LINKED') return 'That Google account is already linked to another user.';
  if (code === 'INVALID_TOKEN' || code === 'TOKEN_EXPIRED' || code === 'EMAIL_NOT_VERIFIED') {
    return 'Google could not verify that account. Try again or choose another Google account.';
  }
  if (code === 'LAST_LOGIN_METHOD') {
    return 'Google is your only sign-in method. Set a password using Forgot password before unlinking Google.';
  }
  if (code === 'ACCOUNT_STATUS' || code === 'INSTITUTION_INACTIVE') {
    return body?.message || 'Your account must be active to change Google Sign-In settings.';
  }
  if (code === 'VERIFICATION_FAILED' || code === 'GOOGLE_LINK_FAILED') {
    return 'Google could not complete the request right now. Please try again.';
  }
  return body?.message || fallback;
}

export default function AccountSecurity() {
  const toast = useToast();
  const [identity, setIdentity] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState('');
  const [confirmUnlink, setConfirmUnlink] = useState(false);

  const loadIdentities = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const data = await getIdentities();
      setIdentity(data);
    } catch (error) {
      setLoadError(error);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadIdentities();
  }, [loadIdentities]);

  const closeConfirm = useCallback(() => setConfirmUnlink(false), []);

  async function handleGoogleCredential(response) {
    const idToken = response?.credential;
    if (!idToken) {
      setActionError('Google linking was cancelled.');
      return;
    }
    setBusy('link');
    setActionError('');
    try {
      const result = await linkGoogle(idToken);
      setIdentity((current) => ({
        google_linked: true,
        google_email: result.google_email || result.email || current?.google_email || null,
        has_password: result.has_password ?? current?.has_password ?? true,
        provider: 'google',
      }));
      toast('Google account linked.');
    } catch (error) {
      setActionError(googleErrorMessage(error, 'Google account could not be linked. Please try again.'));
    } finally {
      setBusy('');
    }
  }

  async function handleUnlink() {
    setBusy('unlink');
    setActionError('');
    try {
      await unlinkGoogle();
      setIdentity((current) => ({ ...current, google_linked: false, google_email: null }));
      setConfirmUnlink(false);
      toast('Google account unlinked.');
    } catch (error) {
      setConfirmUnlink(false);
      if (error?.response?.data?.error?.code === 'LAST_LOGIN_METHOD') {
        setIdentity((current) => ({ ...current, has_password: false }));
      }
      setActionError(googleErrorMessage(error, 'Google account could not be unlinked. Please try again.'));
    } finally {
      setBusy('');
    }
  }

  if (loading) return <LoadingState label="Loading account security" />;
  if (loadError) {
    return <ErrorState error={loadError} onRetry={loadIdentities} label="Account security settings could not be loaded." />;
  }

  const googleLinked = Boolean(identity?.google_linked);
  const hasPassword = Boolean(identity?.has_password);

  return (
    <section className="mx-auto w-full max-w-4xl space-y-6" aria-labelledby="account-security-title">
      <header className="border-b border-[#D8E1EA] pb-5">
        <p className="text-xs font-bold uppercase tracking-[.14em] text-[#3182F6]">Account settings</p>
        <h1 id="account-security-title" className="mt-1 text-2xl font-bold tracking-tight text-[#273544]">Account security</h1>
        <p className="mt-2 max-w-2xl text-sm leading-6 text-[#526173]">
          Manage how you sign in. Google Sign-In uses your verified Google email and never requests Gmail, Drive, or Calendar access.
        </p>
      </header>

      <div className="grid gap-4">
        <article className="rounded-xl border border-[#D8E1EA] bg-white p-5 shadow-sm sm:p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex min-w-0 items-start gap-3">
              <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-[#EAF3FF] text-[#2563EB]"><ShieldCheck size={22} aria-hidden="true" /></span>
              <div className="min-w-0">
                <h2 className="text-lg font-bold text-[#273544]">Google Sign-In</h2>
                <p className="mt-1 text-sm text-[#526173]">
                  {googleLinked
                    ? <>Linked to <strong className="break-all text-[#273544]">{identity?.google_email || 'your Google account'}</strong></>
                    : 'Sign in with your verified Google account.'}
                </p>
              </div>
            </div>
            <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-bold ${googleLinked ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-[#D8E1EA] bg-[#F5F8FC] text-[#526173]'}`}>
              {googleLinked ? <CheckCircle2 size={14} aria-hidden="true" /> : <Link2 size={14} aria-hidden="true" />}
              {googleLinked ? 'Linked' : 'Not linked'}
            </span>
          </div>

          {actionError && (
            <p role="alert" className="mt-4 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm leading-5 text-rose-900">
              <AlertCircle size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>{actionError}</span>
            </p>
          )}

          {!googleLinked && hasPassword && (
            <div className="mt-5 border-t border-[#E7EDF4] pt-5">
              <p className="mb-3 text-sm text-[#526173]">Link the Google account with the same email address as this account.</p>
              {busy === 'link' ? (
                <p role="status" className="inline-flex items-center gap-2 text-sm font-semibold text-[#526173]"><Loader2 size={16} className="animate-spin" aria-hidden="true" />Linking Google account…</p>
              ) : (
                <GoogleIdentityButton
                  onCredential={handleGoogleCredential}
                  text="continue_with"
                  width={320}
                />
              )}
            </div>
          )}

          {!googleLinked && !hasPassword && (
            <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm leading-6 text-amber-950">
              Sign-in with a password is required before Google can be linked as a backup method.
            </div>
          )}

          {googleLinked && hasPassword && (
            <div className="mt-5 flex flex-wrap items-center gap-3 border-t border-[#E7EDF4] pt-5">
              <button
                type="button"
                onClick={() => { setActionError(''); setConfirmUnlink(true); }}
                disabled={busy === 'unlink'}
                className="inline-flex min-h-10 items-center gap-2 rounded-lg border border-rose-200 bg-white px-4 py-2 text-sm font-semibold text-rose-800 transition hover:bg-rose-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3182F6] disabled:cursor-wait disabled:opacity-60"
              >
                {busy === 'unlink' ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <Unlink size={16} aria-hidden="true" />}
                {busy === 'unlink' ? 'Unlinking…' : 'Unlink Google'}
              </button>
              <p className="text-xs leading-5 text-[#64748B]">You can still sign in with your password after unlinking.</p>
            </div>
          )}

          {googleLinked && !hasPassword && (
            <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm leading-6 text-amber-950">
              Google is your only sign-in method. Set a password first using <Link to="/forgot-password" className="font-semibold underline decoration-amber-700 underline-offset-2 hover:text-amber-800">Forgot password</Link>, then unlink Google so you do not lose access to your account.
            </div>
          )}
        </article>

        <article className="rounded-xl border border-[#D8E1EA] bg-white p-5 shadow-sm sm:p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex min-w-0 items-start gap-3">
              <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-[#E3F5EC] text-[#16845A]"><KeyRound size={22} aria-hidden="true" /></span>
              <div>
                <h2 className="text-lg font-bold text-[#273544]">Password sign-in</h2>
                <p className="mt-1 text-sm text-[#526173]">
                  {hasPassword ? 'A password is configured for this account.' : 'No password is configured for this account.'}
                </p>
              </div>
            </div>
            <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-bold ${hasPassword ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
              {hasPassword ? 'Available' : 'Not set'}
            </span>
          </div>
        </article>
      </div>

      <ConfirmDialog
        open={confirmUnlink}
        title="Unlink Google account?"
        message="You will no longer be able to sign in with Google. Your password sign-in will remain available."
        confirmLabel="Unlink Google"
        busy={busy === 'unlink'}
        onConfirm={handleUnlink}
        onCancel={closeConfirm}
      />
    </section>
  );
}
