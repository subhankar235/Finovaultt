import { useEffect, useRef, useState } from 'react';

function getGoogleIdentity() {
  return typeof window !== 'undefined' ? window.google?.accounts?.id : null;
}

/**
 * Shared Google Identity Services button used by Login and Account Security.
 * The GIS script is loaded in index.html; this component waits for it to be
 * available, initializes the client ID, and renders Google's official button.
 */
export default function GoogleIdentityButton({
  onCredential,
  onReady,
  text = 'signin_with',
  width = 350,
  theme = 'outline',
  size = 'large',
  className = '',
}) {
  const containerRef = useRef(null);
  const credentialRef = useRef(onCredential);
  const readyRef = useRef(onReady);
  const [unavailable, setUnavailable] = useState(false);
  const clientId = import.meta.env.VITE_GOOGLE_CLIENT_ID;

  useEffect(() => {
    credentialRef.current = onCredential;
  }, [onCredential]);

  useEffect(() => {
    readyRef.current = onReady;
  }, [onReady]);

  useEffect(() => {
    if (!clientId || typeof window === 'undefined') return undefined;
    let cancelled = false;
    let timer = null;
    let attempts = 0;

    const initialize = () => {
      if (cancelled) return;
      const gsi = getGoogleIdentity();
      if (!gsi) {
        attempts += 1;
        if (attempts > 100) {
          setUnavailable(true);
          return;
        }
        timer = window.setTimeout(initialize, 100);
        return;
      }
      gsi.initialize({
        client_id: clientId,
        callback: (response) => credentialRef.current?.(response),
        ux_mode: 'popup',
      });
      if (containerRef.current) {
        gsi.renderButton(containerRef.current, {
          theme,
          size,
          width,
          logo_alignment: 'center',
          text,
        });
      }
      readyRef.current?.();
    };

    initialize();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [clientId, text, width, theme, size]);

  if (!clientId) return null;

  return (
    <div className={className}>
      <div ref={containerRef} data-testid="google-identity-button" />
      {unavailable && (
        <p role="alert" className="text-sm leading-5 text-rose-700">
          Google Sign-In could not load. Check your connection or use another sign-in method.
        </p>
      )}
    </div>
  );
}
