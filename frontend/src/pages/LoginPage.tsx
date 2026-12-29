import { useEffect, useState } from 'react';
import { Lock, Moon, Sun } from 'lucide-react';
import { ApiError } from '../api/client';
import { HairlineMark } from '../components/HairlineMark';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';

export function LoginPage() {
  const { config, error: bootError, login } = useAuth();
  const { mode, toggleMode } = useTheme();
  const [adminId, setAdminId] = useState('');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    document.title = `Sign in — ${config?.app_name || 'Sentinel AI'}`;
  }, [config?.app_name]);

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError(null);
    setSubmitting(true);
    try {
      await login(adminId.trim(), password);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        const wait = err.retryAfter ? ` Try again in ${err.retryAfter}s.` : '';
        setFormError(`${err.message}${wait}`);
      } else if (err instanceof Error) {
        setFormError(err.message);
      } else {
        setFormError('Sign in failed');
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="login-shell">
      <section className="login-panel" aria-labelledby="login-heading">
        <div className="login-panel__head">
          <div>
            <h1 id="login-heading" className="page-header__title">
              {config?.app_name || 'Sentinel AI'}
            </h1>
            <p className="page-header__subtitle">
              Local surveillance operations console
            </p>
          </div>
          <div className="topbar__right">
            <HairlineMark />
            <button
              type="button"
              className="btn btn--ghost btn--icon"
              onClick={toggleMode}
              aria-label={mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            >
              {mode === 'dark' ? (
                <Sun size={18} strokeWidth={1.6} aria-hidden="true" />
              ) : (
                <Moon size={18} strokeWidth={1.6} aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        {bootError ? (
          <div className="notice-banner notice-banner--danger" role="alert">
            <span>{bootError}</span>
          </div>
        ) : null}

        {formError ? (
          <div className="notice-banner notice-banner--danger" role="alert">
            <span>{formError}</span>
          </div>
        ) : null}

        <form className="login-form" onSubmit={(e) => void handleSubmit(e)}>
          <div className="field">
            <label htmlFor="admin-id" className="field__label">
              Username
            </label>
            <input
              id="admin-id"
              name="admin_id"
              type="text"
              className="input"
              placeholder="Username (e.g. Admin)"
              autoComplete="username"
              required
              value={adminId}
              onChange={(e) => setAdminId(e.target.value)}
              disabled={submitting}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-password" className="field__label">
              Password
            </label>
            <input
              id="admin-password"
              name="password"
              type="password"
              className="input"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={submitting}
            />
          </div>

          <button type="submit" className="btn btn--primary" disabled={submitting}>
            <Lock size={16} strokeWidth={1.6} aria-hidden="true" />
            {submitting ? 'Signing in' : 'Sign in'}
          </button>
        </form>

        <p className="panel__meta">
          Sessions are verified server-side and immediately revoke active camera and event streams on sign out.
        </p>
      </section>
    </main>
  );
}
