import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { client } from '../api/client';
import Login from '../pages/auth/Login';
import AccountSecurity from '../pages/auth/AccountSecurity';

vi.mock('../api/client', () => ({
  client: { post: vi.fn(), get: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

const GOOGLE_CLIENT_ID = 'test-client.apps.googleusercontent.com';

function installGoogleIdentity() {
  const state = { callback: null, initialized: null };
  window.google = {
    accounts: {
      id: {
        initialize: vi.fn((config) => {
          state.callback = config.callback;
          state.initialized = config;
        }),
        renderButton: vi.fn(),
      },
    },
  };
  return state;
}

async function triggerGoogleCredential(state, credential = 'valid-google-id-token') {
  await waitFor(() => expect(state.callback).toBeTypeOf('function'));
  await act(async () => {
    state.callback({ credential });
  });
}

describe('Google Sign-In frontend integration', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_GOOGLE_CLIENT_ID', GOOGLE_CLIENT_ID);
    client.get.mockReset();
    client.post.mockReset();
    client.patch.mockReset();
    client.delete.mockReset();
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    delete window.google;
  });

  it('sends the Google credential for the selected portal and redirects MFA challenges to /mfa', async () => {
    const state = installGoogleIdentity();
    client.post.mockResolvedValue({ data: { mfa_required: true, user: null, csrf_token: 'csrf' } });

    render(
      <MemoryRouter initialEntries={['/login?portal=official']}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/mfa" element={<p>Two-factor challenge</p>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(state.initialized?.client_id).toBe(GOOGLE_CLIENT_ID);
    expect(screen.getByTestId('google-identity-button')).toBeInTheDocument();

    await triggerGoogleCredential(state);

    expect(await screen.findByText('Two-factor challenge')).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledWith('/auth/google', {
      id_token: 'valid-google-id-token',
      portal: 'official',
    });
  });

  it('shows the account-state error returned by the backend for a blocked Google account', async () => {
    const state = installGoogleIdentity();
    client.post.mockRejectedValue({
      response: {
        status: 403,
        data: { error: { code: 'ACCOUNT_STATUS', message: 'This account is disabled. Contact a Super Admin for assistance.' } },
      },
    });

    render(
      <MemoryRouter initialEntries={['/login?portal=official']}>
        <Routes><Route path="/login" element={<Login />} /></Routes>
      </MemoryRouter>,
    );

    await triggerGoogleCredential(state);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'This account is disabled. Contact a Super Admin for assistance.',
    );
  });

  it('links Google from Account Security and refreshes the linked state', async () => {
    const state = installGoogleIdentity();
    client.get.mockResolvedValue({
      data: { google_linked: false, google_email: null, has_password: true, provider: 'google' },
    });
    client.post.mockResolvedValue({
      data: { linked: true, google_linked: true, google_email: 'user@example.test', has_password: true },
    });

    render(
      <MemoryRouter>
        <AccountSecurity />
      </MemoryRouter>,
    );

    expect(await screen.findByText('Google Sign-In')).toBeInTheDocument();
    expect(screen.getByText('Not linked')).toBeInTheDocument();

    await triggerGoogleCredential(state);

    expect(await screen.findByText('Linked to')).toBeInTheDocument();
    expect(screen.getByText('user@example.test')).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledWith('/auth/google/link', {
      id_token: 'valid-google-id-token',
    });
  });

  it('confirms before unlinking Google and reports LAST_LOGIN_METHOD clearly', async () => {
    client.get.mockResolvedValue({
      data: { google_linked: true, google_email: 'user@example.test', has_password: true, provider: 'google' },
    });
    client.delete.mockRejectedValue({
      response: {
        status: 409,
        data: { error: { code: 'LAST_LOGIN_METHOD', message: 'Google is your only sign-in method.' } },
      },
    });

    render(
      <MemoryRouter>
        <AccountSecurity />
      </MemoryRouter>,
    );

    expect(await screen.findByText('Linked to')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Unlink Google/i }));

    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Unlink Google' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Google is your only sign-in method. Set a password using Forgot password before unlinking Google.',
    );
    expect(client.delete).toHaveBeenCalledWith('/auth/google/link');
    expect(screen.getByRole('link', { name: 'Forgot password' })).toHaveAttribute('href', '/forgot-password');
  });

  it('unlinks Google after confirmation when a password remains', async () => {
    client.get.mockResolvedValue({
      data: { google_linked: true, google_email: 'user@example.test', has_password: true, provider: 'google' },
    });
    client.delete.mockResolvedValue({
      data: { unlinked: true, google_linked: false, google_email: null, has_password: true },
    });

    render(
      <MemoryRouter>
        <AccountSecurity />
      </MemoryRouter>,
    );

    expect(await screen.findByText('Linked to')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Unlink Google/i }));
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Unlink Google' }));

    await waitFor(() => expect(screen.getByText('Not linked')).toBeInTheDocument());
    expect(screen.queryByText('Linked to')).not.toBeInTheDocument();
    expect(client.delete).toHaveBeenCalledWith('/auth/google/link');
  });
});
