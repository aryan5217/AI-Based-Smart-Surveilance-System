import { useCallback, useEffect, useRef, useState } from 'react';
import { HardDrive, Moon, RefreshCw, ShieldAlert, Sun, Trash2, Upload } from 'lucide-react';
import { api } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import type { AccessLevel, AuditLogItem, FaceItem, SystemHealth } from '../types/api';

const ACCESS_LEVELS: AccessLevel[] = [
  'authorized',
  'watchlist',
  'suspicious',
  'banned',
  'criminal',
];

export function SettingsPage() {
  const { config } = useAuth();
  const { mode, setMode } = useTheme();

  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [faces, setFaces] = useState<FaceItem[]>([]);
  const [biometricsEnabled, setBiometricsEnabled] = useState(
    Boolean(config?.biometrics_enabled),
  );
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sweeping, setSweeping] = useState(false);

  // Biometric enrollment state (only active when backend enables BIOMETRICS_ENABLED=true)
  const [faceName, setFaceName] = useState('');
  const [faceLevel, setFaceLevel] = useState<AccessLevel>('authorized');
  const [faceFile, setFaceFile] = useState<File | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [enrolling, setEnrolling] = useState(false);
  const [deleteFaceTarget, setDeleteFaceTarget] = useState<FaceItem | null>(null);

  const loadSettingsData = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const [healthRes, facesRes, auditRes] = await Promise.all([
        api.getSystemHealth(signal),
        api.getFaces(200, signal),
        api.getAuditLogs(50, signal),
      ]);
      setHealth(healthRes);
      setFaces(facesRes.faces);
      setBiometricsEnabled(facesRes.biometrics_enabled);
      setAuditLogs(auditRes.logs);
    } catch (err) {
      if ((err as Error).name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Unable to load system settings');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadSettingsData(controller.signal);
    return () => controller.abort();
  }, [loadSettingsData]);

  const handleRetentionSweep = async () => {
    setSweeping(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.runRetentionSweep();
      setNotice(
        `Retention sweep removed ${res.deleted_footage} footage files and ${res.deleted_snapshots} snapshots.`,
      );
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Retention sweep failed');
    } finally {
      setSweeping(false);
    }
  };

  const handleRegisterFace = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!biometricsEnabled || !faceFile) return;
    setEnrolling(true);
    setError(null);
    setNotice(null);
    try {
      await api.registerFace(faceName.trim(), faceLevel, faceFile);
      setFaceName('');
      setFaceFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
      setNotice('Biometric profile registered in SQLite registry.');
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to register face');
    } finally {
      setEnrolling(false);
    }
  };

  const handleAccessChange = async (faceId: number, level: AccessLevel) => {
    setError(null);
    try {
      await api.updateFaceAccessLevel(faceId, level);
      setFaces((prev) =>
        prev.map((f) => (f.id === faceId ? { ...f, access_level: level } : f)),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update access level');
    }
  };

  const handleDeleteFace = async () => {
    if (!deleteFaceTarget) return;
    setError(null);
    try {
      await api.deleteFace(deleteFaceTarget.id);
      setDeleteFaceTarget(null);
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to delete face record');
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Settings and governance</h1>
          <p className="page-header__subtitle">
            Interface theme, retention posture, biometric governance status, and security audit trail
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadSettingsData()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
        </div>
      ) : null}

      {notice ? (
        <div className="notice-banner" role="status">
          <span>{notice}</span>
        </div>
      ) : null}

      <div className="two-col-grid">
        <section className="panel" aria-labelledby="appearance-heading">
          <div className="panel__header">
            <h2 id="appearance-heading" className="panel__title">
              Appearance and console preferences
            </h2>
          </div>
          <div className="panel__body meter-list">
            <div className="field">
              <span className="field__label">Color theme</span>
              <div className="page-header__actions">
                <button
                  type="button"
                  className={mode === 'dark' ? 'btn btn--primary' : 'btn'}
                  aria-pressed={mode === 'dark'}
                  onClick={() => setMode('dark')}
                >
                  <Moon size={15} strokeWidth={1.6} aria-hidden="true" />
                  Matte graphite (Dark)
                </button>
                <button
                  type="button"
                  className={mode === 'light' ? 'btn btn--primary' : 'btn'}
                  aria-pressed={mode === 'light'}
                  onClick={() => setMode('light')}
                >
                  <Sun size={15} strokeWidth={1.6} aria-hidden="true" />
                  Daylight (Light)
                </button>
              </div>
            </div>

            <dl className="kv-list">
              <div className="kv-item">
                <dt>Application</dt>
                <dd>{config?.app_name || 'Sentinel AI'}</dd>
              </div>
              <div className="kv-item">
                <dt>Authentication</dt>
                <dd>{config?.auth_required ? 'Server-side session + CSRF' : 'Disabled'}</dd>
              </div>
              <div className="kv-item">
                <dt>SQLite database</dt>
                <dd>{health?.database_ready ? 'Connected' : 'Checking'}</dd>
              </div>
              <div className="kv-item">
                <dt>Retention policy</dt>
                <dd className="mono">
                  {health
                    ? `${health.storage.retention_days} days, ${health.storage.quota_gb} GB quota`
                    : '-'}
                </dd>
              </div>
            </dl>

            <div>
              <button
                type="button"
                className="btn"
                disabled={sweeping}
                onClick={() => void handleRetentionSweep()}
              >
                <HardDrive size={15} strokeWidth={1.6} aria-hidden="true" />
                {sweeping ? 'Running retention sweep' : 'Run storage retention sweep'}
              </button>
            </div>
          </div>
        </section>

        <section className="panel" aria-labelledby="biometrics-heading">
          <div className="panel__header">
            <h2 id="biometrics-heading" className="panel__title">
              Biometric recognition governance
            </h2>
            <StatusChip
              tone={biometricsEnabled ? 'warning' : 'neutral'}
              label={biometricsEnabled ? 'Enabled by policy' : 'Disabled by default'}
            />
          </div>
          <div className="panel__body meter-list">
            {!biometricsEnabled ? (
              <div className="notice-banner notice-banner--warning" role="note">
                <div className="notice-banner__content">
                  <ShieldAlert className="notice-banner__icon" size={18} strokeWidth={1.6} aria-hidden="true" />
                  <p>
                    Biometric enrollment and face recognition are disabled by default (
                    <code className="inline-code">BIOMETRICS_ENABLED=false</code>). Enrollment
                    remains locked until consent, retention, and access-control policies are
                    explicitly approved in server configuration.
                  </p>
                </div>
              </div>
            ) : (
              <form className="login-form" onSubmit={(e) => void handleRegisterFace(e)}>
                <div className="field">
                  <label htmlFor="face-name" className="field__label">
                    Full name
                  </label>
                  <input
                    id="face-name"
                    type="text"
                    className="input"
                    required
                    maxLength={80}
                    value={faceName}
                    onChange={(e) => setFaceName(e.target.value)}
                    disabled={enrolling}
                  />
                </div>
                <div className="field">
                  <label htmlFor="face-level" className="field__label">
                    Access tier
                  </label>
                  <select
                    id="face-level"
                    className="select"
                    value={faceLevel}
                    onChange={(e) => setFaceLevel(e.target.value as AccessLevel)}
                    disabled={enrolling}
                  >
                    {ACCESS_LEVELS.map((lvl) => (
                      <option key={lvl} value={lvl}>
                        {lvl}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="face-image" className="field__label">
                    Reference photo (JPEG or PNG)
                  </label>
                  <input
                    ref={fileInputRef}
                    id="face-image"
                    type="file"
                    accept="image/jpeg,image/png"
                    className="input"
                    required
                    onChange={(e) => setFaceFile(e.target.files?.[0] ?? null)}
                    disabled={enrolling}
                  />
                </div>
                <button
                  type="submit"
                  className="btn btn--primary"
                  disabled={enrolling || !faceFile}
                >
                  <Upload size={15} strokeWidth={1.6} aria-hidden="true" />
                  {enrolling ? 'Registering' : 'Register profile'}
                </button>
              </form>
            )}

            {faces.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Access tier</th>
                      <th scope="col">Added</th>
                      <th scope="col" className="num">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {faces.map((face) => (
                      <tr key={face.id}>
                        <td>{face.name}</td>
                        <td>
                          <select
                            aria-label={`Access tier for ${face.name}`}
                            className="select"
                            value={face.access_level}
                            onChange={(e) =>
                              void handleAccessChange(face.id, e.target.value as AccessLevel)
                            }
                          >
                            {ACCESS_LEVELS.map((lvl) => (
                              <option key={lvl} value={lvl}>
                                {lvl}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="mono">{face.added_on}</td>
                        <td>
                          <div className="table-actions">
                            <button
                              type="button"
                              className="btn btn--sm btn--danger"
                              onClick={() => setDeleteFaceTarget(face)}
                              aria-label={`Remove ${face.name}`}
                            >
                              <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                              Remove
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="panel__meta">No biometric profiles stored in SQLite.</p>
            )}
          </div>
        </section>
      </div>

      <section className="panel" aria-labelledby="audit-log-heading">
        <div className="panel__header">
          <h2 id="audit-log-heading" className="panel__title">
            Security audit log
          </h2>
          <span className="panel__meta mono">Latest {auditLogs.length} entries</span>
        </div>
        {loading ? (
          <div className="skeleton-stack">
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : auditLogs.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No audit events yet</p>
            <p className="state-box__desc">
              Authentication, camera state changes, deletions, and blocked access attempts are logged here.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Actor</th>
                  <th scope="col">Action</th>
                  <th scope="col">Outcome</th>
                  <th scope="col">Resource</th>
                  <th scope="col">Detail</th>
                </tr>
              </thead>
              <tbody>
                {auditLogs.map((entry) => (
                  <tr key={entry.id}>
                    <td className="mono">{entry.timestamp}</td>
                    <td>{entry.actor || '-'}</td>
                    <td className="mono">{entry.action}</td>
                    <td>
                      <StatusChip
                        tone={
                          entry.outcome === 'success'
                            ? 'success'
                            : entry.outcome === 'denied' || entry.outcome === 'failure'
                              ? 'danger'
                              : 'neutral'
                        }
                        label={entry.outcome}
                      />
                    </td>
                    <td className="mono">{entry.resource || '-'}</td>
                    <td className="panel__meta">{entry.detail || '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <Modal
        isOpen={Boolean(deleteFaceTarget)}
        title="Remove biometric profile"
        size="sm"
        onClose={() => setDeleteFaceTarget(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setDeleteFaceTarget(null)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn--danger"
              onClick={() => void handleDeleteFace()}
            >
              Remove profile
            </button>
          </>
        }
      >
        <p>
          Remove <strong>{deleteFaceTarget?.name}</strong> and delete its reference image from disk?
        </p>
      </Modal>
    </>
  );
}
