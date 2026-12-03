// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';
import { shouldRetryQuery } from './api/client';
import { AuthProvider } from './auth/AuthContext';
import type { AuthClient, AuthUser } from './auth/authClient';
import { ConfigProvider } from './config/ConfigContext';
import type { AppConfig } from './config/loadConfig';
import { getTranslations } from './i18n/getTranslations';

// The real OverviewView pulls many endpoints; this probe exercises the same fetch layer
// (useDomainApiHealth -> apiGet) and the real ErrorState, which is all the auth contract needs.
vi.mock('./views/OverviewView', async () => {
  const { useDomainApiHealth } = await import('./api/hooks');
  const { ErrorState } = await import('./components/QueryState');
  const { getTranslations: translations } = await import('./i18n/getTranslations');
  return {
    OverviewView: () => {
      const query = useDomainApiHealth();
      if (query.error) return <ErrorState t={translations('en-US')} error={query.error} />;
      return <div>{query.data ? 'api-ok' : 'api-pending'}</div>;
    },
  };
});

const t = getTranslations('en-US');
const user: AuthUser = { name: 'alice', groups: ['admins', 'analysts'], accessToken: 'tok-1' };
const oidcConfig: AppConfig = {
  apiBaseUrl: 'http://api.test',
  oidc: { issuer: 'https://sso.test/realms/beluga', clientId: 'beluga-manager', redirectPath: '/auth/callback' },
};

function fakeClient(overrides: Partial<AuthClient> = {}) {
  const client = {
    redirectPath: '/auth/callback',
    restore: vi.fn().mockResolvedValue(null),
    handleCallback: vi.fn().mockResolvedValue(user),
    login: vi.fn().mockResolvedValue(undefined),
    logout: vi.fn().mockResolvedValue(undefined),
    clear: vi.fn().mockResolvedValue(undefined),
    subscribe: vi.fn().mockReturnValue(() => undefined),
    ...overrides,
  };
  return client satisfies AuthClient;
}

function mount(config: AppConfig, client?: AuthClient) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: shouldRetryQuery } } });
  return render(
    <React.StrictMode>
      <ConfigProvider config={config}>
        <QueryClientProvider client={queryClient}>
          <AuthProvider client={client}>
            <App />
          </AuthProvider>
        </QueryClientProvider>
      </ConfigProvider>
    </React.StrictMode>,
  );
}

function stubFetch(status = 200) {
  const fetchMock = vi.fn().mockImplementation(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith('/api/v1/me')) {
      return status === 200
        ? Response.json({ sub: 'user-1', name: user.name, groups: user.groups })
        : new Response('', { status });
    }
    return status === 200 ? Response.json({ status: 'ok' }) : new Response('', { status });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  // Tests that do not call stubFetch() still mount a signed-in App whose probe queries
  // /api/v1/me and /api/v1/health. Without this default the real fetch did a DNS lookup of
  // api.test (RFC 6761 reserved, never resolves) that harden-runner logged as a blocked
  // egress host in Manager CI (D-CI-EGRESS-1). Reject like an unreachable host instead.
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

describe('App login gate', () => {
  it('does not show the card on first render and automatically starts sign-in once', async () => {
    const fetchMock = stubFetch();
    const client = fakeClient();
    mount(oidcConfig, client);

    expect(screen.queryByRole('button', { name: t.auth.loginButton })).toBeNull();
    expect(screen.getByRole('status').textContent).toContain(t.auth.redirecting);
    await waitFor(() => expect(client.login).toHaveBeenCalledOnce());
    expect(client.login).toHaveBeenCalledOnce();
    expect(screen.queryByText('api-pending')).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('does not automatically redirect on restore failure and keeps the manual button', async () => {
    const client = fakeClient({ restore: vi.fn().mockRejectedValue(new Error('restore_failed')) });
    mount(oidcConfig, client);

    expect(await screen.findByText(`${t.auth.loginFailed}: restore_failed`)).toBeTruthy();
    expect(screen.getByRole('button', { name: t.auth.loginButton })).toBeTruthy();
    expect(client.login).not.toHaveBeenCalled();
  });

  it('shows the error card and manual button when automatic login fails', async () => {
    const client = fakeClient({ login: vi.fn().mockRejectedValue(new Error('login_failed')) });
    mount(oidcConfig, client);

    expect(await screen.findByText(`${t.auth.loginFailed}: login_failed`)).toBeTruthy();
    expect(screen.getByRole('button', { name: t.auth.loginButton })).toBeTruthy();
    expect(screen.queryByRole('status')).toBeNull();
    expect(client.login).toHaveBeenCalledOnce();
  });

  it('shows the error card for a synchronous automatic login throw and allows manual retry', async () => {
    const login = vi.fn()
      .mockImplementationOnce(() => { throw new Error('sync_login_failed'); })
      .mockResolvedValueOnce(undefined);
    const client = fakeClient({ login });
    mount(oidcConfig, client);

    expect(await screen.findByText(`${t.auth.loginFailed}: sync_login_failed`)).toBeTruthy();
    const button = screen.getByRole('button', { name: t.auth.loginButton });
    expect(login).toHaveBeenCalledOnce();
    fireEvent.click(button);
    expect(login).toHaveBeenCalledTimes(2);
  });

  it('does not automatically redirect after the session expires', async () => {
    stubFetch(401);
    const client = fakeClient({ restore: vi.fn().mockResolvedValue(user) });
    mount(oidcConfig, client);

    expect(await screen.findByText(t.auth.sessionExpired)).toBeTruthy();
    expect(client.login).not.toHaveBeenCalled();
  });

  it('shows the user, groups and logout after sign-in and sends the bearer token', async () => {
    const fetchMock = stubFetch();
    const client = fakeClient({ restore: vi.fn().mockResolvedValue(user) });
    mount(oidcConfig, client);

    expect(await screen.findByText('alice')).toBeTruthy();
    expect(await screen.findByText('admins, analysts')).toBeTruthy();
    await screen.findByText('api-ok');
    expect(fetchMock).toHaveBeenCalledWith('http://api.test/api/v1/me', {
      headers: { Authorization: 'Bearer tok-1' },
    });
    expect(fetchMock).toHaveBeenCalledWith('http://api.test/api/v1/health', {
      headers: { Authorization: 'Bearer tok-1' },
    });

    fireEvent.click(screen.getByRole('button', { name: t.auth.logout }));
    expect(client.logout).toHaveBeenCalledOnce();
  });

  it('shows the signed-out card after logout fallback and only logs in on manual action', async () => {
    const client = fakeClient({
      restore: vi.fn().mockResolvedValue(user),
      logout: vi.fn().mockRejectedValue(new Error('end_session_failed')),
    });
    mount(oidcConfig, client);

    expect(await screen.findByText('alice')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: t.auth.logout }));

    expect(await screen.findByText(t.auth.loggedOut)).toBeTruthy();
    expect(screen.getByRole('button', { name: t.auth.loginButton })).toBeTruthy();
    expect(client.login).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: t.auth.loginButton }));
    expect(client.login).toHaveBeenCalledOnce();
  });

  it('keeps fallback logout across remounts until manual login', async () => {
    const client = fakeClient({
      restore: vi.fn().mockResolvedValue(user),
      logout: vi.fn().mockRejectedValue(new Error('end_session_failed')),
    });
    const first = mount(oidcConfig, client);
    expect(await screen.findByText('alice')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: t.auth.logout }));
    expect(await screen.findByText(t.auth.loggedOut)).toBeTruthy();
    first.unmount();

    const afterReload = fakeClient();
    const second = mount(oidcConfig, afterReload);
    expect(await screen.findByText(t.auth.loggedOut)).toBeTruthy();
    expect(afterReload.restore).toHaveBeenCalledOnce();
    expect(afterReload.login).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: t.auth.loginButton }));
    expect(afterReload.login).toHaveBeenCalledOnce();
    second.unmount();

    const afterManualLoginReload = fakeClient();
    mount(oidcConfig, afterManualLoginReload);
    await waitFor(() => expect(afterManualLoginReload.login).toHaveBeenCalledOnce());
  });

  it('does not crash when sessionStorage throws during fallback logout and restore', async () => {
    const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    const removeItem = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new Error('blocked'); });
    try {
      const client = fakeClient({
        restore: vi.fn().mockResolvedValue(user),
        logout: vi.fn().mockRejectedValue(new Error('end_session_failed')),
      });
      mount(oidcConfig, client);
      expect(await screen.findByText('alice')).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: t.auth.logout }));
      expect(await screen.findByText(t.auth.loggedOut)).toBeTruthy();
      expect(setItem).toHaveBeenCalledWith('beluga:logged-out', 'true');
      expect(getItem.mock.calls.some(([key]) => key === 'beluga:logged-out')).toBe(false);
      expect(removeItem.mock.calls.some(([key]) => key === 'beluga:logged-out')).toBe(true);
    } finally {
      getItem.mockRestore();
      setItem.mockRestore();
      removeItem.mockRestore();
    }
  });

  it('returns to the sign-in screen with an expiry notice on HTTP 401', async () => {
    stubFetch(401);
    const client = fakeClient({ restore: vi.fn().mockResolvedValue(user) });
    mount(oidcConfig, client);

    expect(await screen.findByText(t.auth.sessionExpired)).toBeTruthy();
    expect(screen.getByRole('button', { name: t.auth.loginButton })).toBeTruthy();
    expect(client.clear).toHaveBeenCalled();
    expect(screen.queryByText('alice')).toBeNull();
  });

  it('shows an access-denied panel on HTTP 403 and keeps the session', async () => {
    const fetchMock = stubFetch(403);
    const client = fakeClient({ restore: vi.fn().mockResolvedValue(user) });
    mount(oidcConfig, client);

    expect(await screen.findByText(t.auth.forbiddenTitle)).toBeTruthy();
    expect(screen.getByText('alice')).toBeTruthy();
    expect(client.clear).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledWith('http://api.test/api/v1/me', {
      headers: { Authorization: 'Bearer tok-1' },
    });
    expect(fetchMock).toHaveBeenCalledWith('http://api.test/api/v1/health', {
      headers: { Authorization: 'Bearer tok-1' },
    });
  });

  it('completes the login on the callback path, then cleans the URL', async () => {
    stubFetch();
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=xyz');
    const client = fakeClient();
    mount(oidcConfig, client);

    expect(await screen.findByText('alice')).toBeTruthy();
    expect(client.handleCallback).toHaveBeenCalledWith('http://localhost:3000/auth/callback?code=abc&state=xyz');
    expect(client.restore).not.toHaveBeenCalled();
    expect(window.location.pathname).toBe('/');
  });

  it('shows the failure on the sign-in screen when the callback is rejected', async () => {
    stubFetch();
    window.history.replaceState(null, '', '/auth/callback?error=access_denied');
    mount(oidcConfig, fakeClient({ handleCallback: vi.fn().mockRejectedValue(new Error('access_denied')) }));

    expect(await screen.findByText(`${t.auth.loginFailed}: access_denied`)).toBeTruthy();
    expect(window.location.pathname).toBe('/');
  });

  it('restarts sign-in once when the callback state is missing from this tab (D-MLOGIN-5)', async () => {
    stubFetch();
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=consumed');
    const client = fakeClient({ handleCallback: vi.fn().mockRejectedValue(new Error('No matching state found in storage')) });
    mount(oidcConfig, client);

    await waitFor(() => expect(client.login).toHaveBeenCalledOnce());
    expect(window.location.pathname).toBe('/');
    expect(window.location.search).toBe('');
    expect(screen.queryByText(/No matching state/)).toBeNull();
    expect(screen.getByRole('status').textContent).toContain(t.auth.redirecting);
    expect(window.sessionStorage.getItem('beluga:login-retry')).not.toBeNull();
  });

  it('shows a localized notice instead of redirecting again on a second state mismatch', async () => {
    stubFetch();
    window.sessionStorage.setItem('beluga:login-retry', String(Date.now() - 1000));
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=consumed');
    const client = fakeClient({ handleCallback: vi.fn().mockRejectedValue(new Error('No matching state found in storage')) });
    mount(oidcConfig, client);

    expect(await screen.findByText(t.auth.loginStateMismatch)).toBeTruthy();
    expect(screen.queryByText(/No matching state/)).toBeNull();
    expect(client.login).not.toHaveBeenCalled();
    expect(window.location.pathname).toBe('/');
    fireEvent.click(screen.getByRole('button', { name: t.auth.loginButton }));
    expect(client.login).toHaveBeenCalledOnce();
  });

  it('retries again once the previous retry is outside the window', async () => {
    stubFetch();
    window.sessionStorage.setItem('beluga:login-retry', String(Date.now() - 10 * 60 * 1000));
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=consumed');
    const client = fakeClient({ handleCallback: vi.fn().mockRejectedValue(new Error('No matching state found in storage')) });
    mount(oidcConfig, client);

    await waitFor(() => expect(client.login).toHaveBeenCalledOnce());
  });

  it('clears the retry marker after a successful callback', async () => {
    stubFetch();
    window.sessionStorage.setItem('beluga:login-retry', String(Date.now()));
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=xyz');
    mount(oidcConfig, fakeClient());

    expect(await screen.findByText('alice')).toBeTruthy();
    expect(window.sessionStorage.getItem('beluga:login-retry')).toBeNull();
  });

  it('does not auto-retry other callback errors', async () => {
    stubFetch();
    window.history.replaceState(null, '', '/auth/callback?code=abc&state=xyz');
    const client = fakeClient({ handleCallback: vi.fn().mockRejectedValue(new Error('invalid_grant')) });
    mount(oidcConfig, client);

    expect(await screen.findByText(`${t.auth.loginFailed}: invalid_grant`)).toBeTruthy();
    expect(client.login).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem('beluga:login-retry')).toBeNull();
  });

  it('marks login disabled and sends no credentials when config has no oidc section', async () => {
    const fetchMock = stubFetch();
    mount({ apiBaseUrl: 'http://api.test' });

    expect(await screen.findByText(t.auth.loginDisabled)).toBeTruthy();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('http://api.test/api/v1/health'));
    expect(screen.queryByRole('button', { name: t.auth.loginButton })).toBeNull();
  });
});
