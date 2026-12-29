import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { api, setApiCsrfToken, setUnauthorizedHandler } from '../api/client';
import type { ClientConfig, SessionUser, UserRole } from '../types/api';

export type AuthState = 'loading' | 'authenticated' | 'unauthenticated';

interface AuthContextValue {
  status: AuthState;
  config: ClientConfig | null;
  user: SessionUser | null;
  role: UserRole;
  isAdmin: boolean;
  canOperate: boolean;
  error: string | null;
  login: (adminId: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshConfig: () => Promise<ClientConfig | null>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<AuthState>('loading');
  const [config, setConfig] = useState<ClientConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  const refreshConfig = useCallback(async (): Promise<ClientConfig | null> => {
    const reqId = ++seqRef.current;
    try {
      const cfg = await api.getConfig();
      if (reqId !== seqRef.current) return null;
      setConfig(cfg);
      setError(null);
      if (cfg.authenticated || !cfg.auth_required) {
        setApiCsrfToken(cfg.csrf_token || '');
        setStatus('authenticated');
      } else {
        setApiCsrfToken('');
        setStatus('unauthenticated');
      }
      return cfg;
    } catch (err) {
      if (reqId !== seqRef.current) return null;
      setError(err instanceof Error ? err.message : 'Unable to reach Sentinel AI backend');
      setApiCsrfToken('');
      setStatus('unauthenticated');
      return null;
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setUnauthorizedHandler(() => {
      seqRef.current += 1;
      setStatus('unauthenticated');
      setConfig((prev) =>
        prev ? { ...prev, authenticated: false, csrf_token: undefined, user: undefined } : prev,
      );
    });
    void refreshConfig();
    return () => {
      controller.abort();
      setUnauthorizedHandler(null);
    };
  }, [refreshConfig]);

  const login = useCallback(
    async (adminId: string, password: string) => {
      const reqId = ++seqRef.current;
      const res = await api.login(adminId, password);
      if (reqId !== seqRef.current) return;
      setApiCsrfToken(res.csrf_token || '');
      const cfg = await refreshConfig();
      if (cfg && cfg.auth_required && !cfg.authenticated) {
        throw new Error(
          'Session cookie was not accepted by the browser. Verify HTTPS or SESSION_COOKIE_SECURE settings.',
        );
      }
    },
    [refreshConfig],
  );

  const logout = useCallback(async () => {
    seqRef.current += 1;
    try {
      await api.logout();
    } catch {
      // Clear local session state even if network call fails
    } finally {
      setApiCsrfToken('');
      setStatus('unauthenticated');
      setConfig((prev) =>
        prev ? { ...prev, authenticated: false, csrf_token: undefined, user: undefined } : prev,
      );
    }
  }, []);

  const user: SessionUser | null = config?.user ?? null;
  const role: UserRole = user?.role ?? 'viewer';
  const isAdmin = role === 'admin';
  const canOperate = role === 'admin' || role === 'operator';

  const value = useMemo(
    () => ({
      status,
      config,
      user,
      role,
      isAdmin,
      canOperate,
      error,
      login,
      logout,
      refreshConfig,
    }),
    [status, config, user, role, isAdmin, canOperate, error, login, logout, refreshConfig],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return ctx;
}
