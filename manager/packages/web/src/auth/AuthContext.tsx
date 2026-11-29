import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { setApiAuthHooks } from '../api/client';
import { useOidcConfig } from '../config/ConfigContext';
import { createOidcAuthClient, isStaleStateError, type AuthClient, type AuthUser } from './authClient';

// 'disabled' = no oidc section in /config.json (local development): no gate, no credentials.
export type AuthStatus = 'disabled' | 'loading' | 'unauthenticated' | 'authenticated' | 'error';

interface AuthState {
  status: AuthStatus;
  user: AuthUser | null;
  /** True when the session ended after having been used (401, token expiry), not a first visit. */
  expired: boolean;
  /** True after local logout fallback when the identity provider session may remain active. */
  loggedOut: boolean;
  errorMessage: string | null;
  /** True when the callback's `state` had no stored entry in this tab and the one automatic retry was already used. */
  staleState: boolean;
}

export interface AuthContextValue extends AuthState {
  login(): void;
  logout(): void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const DISABLED: AuthState = { status: 'disabled', user: null, expired: false, loggedOut: false, errorMessage: null, staleState: false };
const LOADING: AuthState = { status: 'loading', user: null, expired: false, loggedOut: false, errorMessage: null, staleState: false };
const SIGNED_OUT: AuthState = { status: 'unauthenticated', user: null, expired: false, loggedOut: false, errorMessage: null, staleState: false };
const LOGGED_OUT_KEY = 'beluga:logged-out';

// D-MLOGIN-5: a callback whose `state` has no entry in this tab's sessionStorage (browser Back
// to the Keycloak page after the code was consumed, a reloaded or bookmarked /auth/callback URL,
// a login finished in another tab, or a login slower than the 15-minute stale-state sweep) used
// to strand the user on the raw library error "No matching state found in storage". The SSO
// cookie makes a fresh sign-in a no-prompt round trip, so that one case restarts sign-in once
// per tab. A sessionStorage marker bounds it: a second mismatch within the window shows a
// localized notice and the manual button instead of redirecting again (no loop, D-MLOGIN-3).
// Other callback errors (network, token validation, an IdP `error=` response whose state is
// found) keep the plain error screen. The library looks state up first, so a reloaded error
// callback with a consumed state also gets the one bounded retry.
// Cost: matches the library's error text (isStaleStateError in authClient.ts); a test there runs
// the real oidc-client-ts callback so an upgrade that changes the text fails CI.
// Escape hatch: drop isStaleStateError and the error screen shows again.
const LOGIN_RETRY_KEY = 'beluga:login-retry';
const LOGIN_RETRY_WINDOW_MS = 5 * 60 * 1000;
function claimLoginRetry(now: number): boolean {
  try {
    const previous = Number(window.sessionStorage.getItem(LOGIN_RETRY_KEY));
    if (Number.isFinite(previous) && previous > 0 && now - previous < LOGIN_RETRY_WINDOW_MS) return false;
    window.sessionStorage.setItem(LOGIN_RETRY_KEY, String(now));
    return true;
  } catch {
    // Without storage the loop guard cannot persist across the redirect, so never auto-retry.
    return false;
  }
}

function clearLoginRetry(): void {
  try {
    window.sessionStorage.removeItem(LOGIN_RETRY_KEY);
  } catch {
    // Storage is optional.
  }
}

function hasStoredLogout(): boolean {
  try {
    return window.sessionStorage.getItem(LOGGED_OUT_KEY) !== null;
  } catch {
    return false;
  }
}

function storeLogout(): void {
  try {
    window.sessionStorage.setItem(LOGGED_OUT_KEY, 'true');
  } catch {
    // Keep the in-memory signed-out state even when browser storage is blocked.
  }
}

function clearStoredLogout(): void {
  try {
    window.sessionStorage.removeItem(LOGGED_OUT_KEY);
  } catch {
    // Storage is optional; explicit login still clears the in-memory state.
  }
}

function errorState(error: unknown): AuthState {
  return {
    status: 'error',
    user: null,
    expired: false,
    loggedOut: false,
    errorMessage: error instanceof Error ? error.message : String(error),
    staleState: false,
  };
}

interface AuthProviderProps {
  /** Test seam; production builds the client from the runtime `oidc` config. */
  client?: AuthClient;
  children: React.ReactNode;
}

export const AuthProvider: React.FC<AuthProviderProps> = ({ client: injected, children }) => {
  const oidc = useOidcConfig();
  const queryClient = useQueryClient();
  const client = useMemo(
    () => injected ?? (oidc ? createOidcAuthClient(oidc) : null),
    [injected, oidc],
  );
  const [state, setState] = useState<AuthState>(client ? LOADING : DISABLED);
  const tokenRef = useRef<string | null>(null);
  const started = useRef(false);

  const signedIn = useCallback((user: AuthUser) => {
    clearStoredLogout();
    clearLoginRetry();
    tokenRef.current = user.accessToken;
    setState({ status: 'authenticated', user, expired: false, loggedOut: false, errorMessage: null, staleState: false });
  }, []);

  // Drops credentials and cached responses so a signed-out screen never shows stale data.
  const signedOut = useCallback((expired: boolean, loggedOut = false) => {
    tokenRef.current = null;
    queryClient.clear();
    setState({ ...SIGNED_OUT, expired, loggedOut });
  }, [queryClient]);

  // Layout effect: registered before any child's passive effect starts a query.
  useLayoutEffect(() => {
    if (!client) return undefined;
    setApiAuthHooks({
      getAccessToken: () => tokenRef.current,
      // D-MLOGIN-3: 401 shows the sign-in screen with an "expired" notice instead of
      // redirecting automatically; an auto-redirect would loop forever if the API keeps
      // rejecting a valid Keycloak token (e.g. an `aud` mismatch).
      onUnauthorized: () => {
        if (tokenRef.current === null) return;
        tokenRef.current = null;
        void client.clear().finally(() => signedOut(true));
      },
    });
    return () => setApiAuthHooks(null);
  }, [client, signedOut]);

  useEffect(() => {
    if (!client) return undefined;
    return client.subscribe({ onUser: signedIn, onLost: () => void client.clear().finally(() => signedOut(true)) });
  }, [client, signedIn, signedOut]);

  useEffect(() => {
    // The callback code is single-use; guard against StrictMode's second effect run.
    if (!client || started.current) return;
    started.current = true;
    const url = new URL(window.location.href);
    const onCallback = url.pathname === client.redirectPath;
    const run = onCallback ? client.handleCallback(url.href) : client.restore();
    run.then(
      (user) => {
        if (onCallback) window.history.replaceState(null, '', '/');
        if (user) signedIn(user);
        else setState({ ...SIGNED_OUT, loggedOut: hasStoredLogout() });
      },
      (error: unknown) => {
        if (onCallback) window.history.replaceState(null, '', '/');
        if (onCallback && isStaleStateError(error)) {
          if (claimLoginRetry(Date.now())) {
            // Stay on the "redirecting" screen; login() writes a fresh state before leaving.
            client.login().catch((retryError: unknown) => setState(errorState(retryError)));
          } else {
            setState({ ...errorState(error), errorMessage: null, staleState: true });
          }
          return;
        }
        setState(errorState(error));
      },
    );
  }, [client, signedIn]);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login: () => {
        if (!client) return;
        clearStoredLogout();
        setState(LOADING);
        try {
          client.login().catch((error: unknown) => setState(errorState(error)));
        } catch (error: unknown) {
          setState(errorState(error));
        }
      },
      logout: () => {
        if (!client) return;
        tokenRef.current = null;
        queryClient.clear();
        // RP-initiated logout (end_session) navigates away; if the IdP has no
        // end_session_endpoint, fall back to a local sign-out.
        client.logout().catch(() => {
          storeLogout();
          return client.clear().finally(() => signedOut(false, true));
        });
      },
    }),
    [state, client, queryClient, signedOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return value;
}
