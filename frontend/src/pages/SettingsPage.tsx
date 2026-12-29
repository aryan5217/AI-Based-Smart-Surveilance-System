import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Bell,
  HardDrive,
  Moon,
  RefreshCw,
  Send,
  ShieldAlert,
  Sun,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import type {
  AccessLevel,
  AuditLogItem,
  FaceItem,
  NotificationChannel,
  NotificationLogItem,
  NotificationSettings,
  SystemHealth,
} from '../types/api';

const ACCESS_LEVELS: AccessLevel[] = [
  'authorized',
  'watchlist',
  'suspicious',
  'banned',
  'criminal',
];

const EVENT_TYPES = ['weapon', 'detection', 'face', 'motion', 'system'];

export function SettingsPage() {
  const { config, isAdmin, canOperate } = useAuth();
  const { mode, setMode } = useTheme();

  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [faces, setFaces] = useState<FaceItem[]>([]);
  const [facesBiometrics, setFacesBiometrics] = useState<boolean | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [notifSettings, setNotifSettings] = useState<NotificationSettings | null>(null);
  const [notifLogs, setNotifLogs] = useState<NotificationLogItem[]>([]);
  const [savingNotif, setSavingNotif] = useState(false);
  const [testingChannel, setTestingChannel] = useState<NotificationChannel | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sweeping, setSweeping] = useState(false);

  const [faceName, setFaceName] = useState('');
  const [faceLevel, setFaceLevel] = useState<AccessLevel>('authorized');
  const [faceFile, setFaceFile] = useState<File | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [enrolling, setEnrolling] = useState(false);
  const [deletingFace, setDeletingFace] = useState(false);
  const [deleteFaceTarget, setDeleteFaceTarget] = useState<FaceItem | null>(null);

  const biometricsEnabled =
    health?.biometrics_enabled ?? facesBiometrics ?? Boolean(config?.biometrics_enabled);

  const loadSettingsData = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const [healthRes, notifRes] = await Promise.all([
          api.getSystemHealth(signal),
          api.getNotificationSettings(signal),
        ]);
        setHealth(healthRes);
        setNotifSettings(notifRes.settings);

        if (canOperate) {
          const [facesRes, logsRes] = await Promise.all([
            api.getFaces(200, signal),
            api.getNotificationLogs(25, signal),
          ]);
          setFaces(facesRes.faces);
          setFacesBiometrics(facesRes.biometrics_enabled);
          setNotifLogs(logsRes.logs);
        }

        if (isAdmin) {
          const auditRes = await api.getAuditLogs(50, signal);
          setAuditLogs(auditRes.logs);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load system settings');
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [canOperate, isAdmin],
  );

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

  const toggleNotifEventType = (evt: string) => {
    setNotifSettings((prev) => {
      if (!prev) return prev;
      const exists = prev.event_types.includes(evt);
      return {
        ...prev,
        event_types: exists
          ? prev.event_types.filter((x) => x !== evt)
          : [...prev.event_types, evt],
      };
    });
  };

  const handleSaveNotifications = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!notifSettings || !isAdmin) return;
    setSavingNotif(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.updateNotificationSettings(notifSettings);
      setNotifSettings(res.settings);
      setNotice('Notification channels and routing filters saved.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save notification settings');
    } finally {
      setSavingNotif(false);
    }
  };

  const handleTestNotification = async (channel: NotificationChannel) => {
    if (!isAdmin) return;
    setTestingChannel(channel);
    setError(null);
    setNotice(null);
    try {
      const res = await api.sendTestNotification(channel);
      if (res.ok) {
        setNotice(`${channel}: ${res.message}`);
      } else {
        setError(`${channel}: ${res.message}`);
      }
      if (canOperate) {
        const logsRes = await api.getNotificationLogs(25);
        setNotifLogs(logsRes.logs);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Test notification failed');
    } finally {
      setTestingChannel(null);
    }
  };

  const handleRegisterFace = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!biometricsEnabled || !faceFile || !isAdmin) return;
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
    if (!isAdmin) return;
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
    if (!deleteFaceTarget || !isAdmin) return;
    setDeletingFace(true);
    setModalError(null);
    try {
      await api.deleteFace(deleteFaceTarget.id);
      setDeleteFaceTarget(null);
      await loadSettingsData();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Failed to delete face record');
    } finally {
      setDeletingFace(false);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Settings and governance</h1>
          <p className="page-header__subtitle">
            Interface theme, notification channels, retention posture, biometric governance, and security audit trail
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
                <dd>{config?.auth_required ? 'Server-side RBAC session + CSRF' : 'Disabled'}</dd>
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

            {isAdmin ? (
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
            ) : null}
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
                  <ShieldAlert
                    className="notice-banner__icon"
                    size={18}
                    strokeWidth={1.6}
                    aria-hidden="true"
                  />
                  <p>
                    Biometric enrollment and face recognition are disabled by default (
                    <code className="inline-code">BIOMETRICS_ENABLED=false</code>). Enrollment
                    remains locked until consent, retention, and access-control policies are
                    explicitly approved in server configuration.
                  </p>
                </div>
              </div>
            ) : isAdmin ? (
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
            ) : null}

            {canOperate && faces.length > 0 ? (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Access tier</th>
                      <th scope="col">Added</th>
                      {isAdmin ? <th scope="col" className="num">Action</th> : null}
                    </tr>
                  </thead>
                  <tbody>
                    {faces.map((face) => (
                      <tr key={face.id}>
                        <td>{face.name}</td>
                        <td>
                          {isAdmin ? (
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
                          ) : (
                            <span>{face.access_level}</span>
                          )}
                        </td>
                        <td className="mono">{face.added_on}</td>
                        {isAdmin ? (
                          <td>
                            <div className="table-actions">
                              <button
                                type="button"
                                className="btn btn--sm btn--danger"
                                onClick={() => {
                                  setModalError(null);
                                  setDeleteFaceTarget(face);
                                }}
                                aria-label={`Remove ${face.name}`}
                              >
                                <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                                Remove
                              </button>
                            </div>
                          </td>
                        ) : null}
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

      <section className="panel" aria-labelledby="notifications-heading">
        <div className="panel__header">
          <h2 id="notifications-heading" className="panel__title">
            Notification channels and alert routing
          </h2>
          <StatusChip
            tone={
              notifSettings?.email_enabled ||
              notifSettings?.telegram_enabled ||
              notifSettings?.ntfy_enabled
                ? 'info'
                : 'neutral'
            }
            label={
              notifSettings?.email_enabled ||
              notifSettings?.telegram_enabled ||
              notifSettings?.ntfy_enabled
                ? 'External alerts configured'
                : 'In-app only (external disabled)'
            }
          />
        </div>
        <div className="panel__body meter-list">
          {!isAdmin ? (
            <p className="panel__meta">
              Read-only view. Notification destination addresses and routing controls require Administrator access.
            </p>
          ) : null}
          {notifSettings ? (
            <form className="meter-list" onSubmit={(e) => void handleSaveNotifications(e)}>
              <div className="form-grid form-grid--2">
                <div className="field">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={notifSettings.in_app_enabled}
                      disabled={!isAdmin}
                      onChange={(e) =>
                        setNotifSettings((prev) =>
                          prev ? { ...prev, in_app_enabled: e.target.checked } : prev,
                        )
                      }
                    />
                    <span>In-application real-time notifications (SSE)</span>
                  </label>
                </div>

                <div className="field">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={notifSettings.email_enabled}
                      disabled={!isAdmin}
                      onChange={(e) =>
                        setNotifSettings((prev) =>
                          prev ? { ...prev, email_enabled: e.target.checked } : prev,
                        )
                      }
                    />
                    <span>
                      SMTP email ({notifSettings.email_configured ? 'env credentials ready' : 'env SMTP credentials not set'})
                    </span>
                  </label>
                  <label htmlFor="notif-email-receiver" className="field__label">
                    Email receiver
                  </label>
                  <input
                    id="notif-email-receiver"
                    type="email"
                    className="input"
                    placeholder={isAdmin ? 'security-team@example.local' : 'Hidden for non-admin role'}
                    disabled={!isAdmin}
                    value={notifSettings.email_receiver}
                    onChange={(e) =>
                      setNotifSettings((prev) =>
                        prev ? { ...prev, email_receiver: e.target.value } : prev,
                      )
                    }
                  />
                </div>

                <div className="field">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={notifSettings.telegram_enabled}
                      disabled={!isAdmin}
                      onChange={(e) =>
                        setNotifSettings((prev) =>
                          prev ? { ...prev, telegram_enabled: e.target.checked } : prev,
                        )
                      }
                    />
                    <span>
                      Telegram bot ({notifSettings.telegram_configured ? 'env token ready' : 'TELEGRAM_BOT_TOKEN not set'})
                    </span>
                  </label>
                  <label htmlFor="notif-tg-chat" className="field__label">
                    Telegram chat ID
                  </label>
                  <input
                    id="notif-tg-chat"
                    type="text"
                    className="input"
                    placeholder={isAdmin ? 'Chat ID (e.g. -100123456789)' : 'Hidden for non-admin role'}
                    disabled={!isAdmin}
                    value={notifSettings.telegram_chat_id}
                    onChange={(e) =>
                      setNotifSettings((prev) =>
                        prev ? { ...prev, telegram_chat_id: e.target.value } : prev,
                      )
                    }
                  />
                </div>

                <div className="field">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={notifSettings.ntfy_enabled}
                      disabled={!isAdmin}
                      onChange={(e) =>
                        setNotifSettings((prev) =>
                          prev ? { ...prev, ntfy_enabled: e.target.checked } : prev,
                        )
                      }
                    />
                    <span>ntfy push notifications (HTTPS)</span>
                  </label>
                  <div className="form-grid form-grid--2">
                    <div className="field">
                      <label htmlFor="notif-ntfy-url" className="field__label">ntfy base URL</label>
                      <input
                        id="notif-ntfy-url"
                        type="url"
                        className="input"
                        placeholder="https://ntfy.sh"
                        disabled={!isAdmin}
                        value={notifSettings.ntfy_url}
                        onChange={(e) =>
                          setNotifSettings((prev) =>
                            prev ? { ...prev, ntfy_url: e.target.value } : prev,
                          )
                        }
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="notif-ntfy-topic" className="field__label">ntfy topic</label>
                      <input
                        id="notif-ntfy-topic"
                        type="text"
                        className="input"
                        placeholder={isAdmin ? 'sentinel-ops-topic' : 'Hidden'}
                        disabled={!isAdmin}
                        value={notifSettings.ntfy_topic}
                        onChange={(e) =>
                          setNotifSettings((prev) =>
                            prev ? { ...prev, ntfy_topic: e.target.value } : prev,
                          )
                        }
                      />
                    </div>
                  </div>
                </div>
              </div>

              <div className="form-grid form-grid--2">
                <div className="field">
                  <label htmlFor="notif-min-sev" className="field__label">
                    Minimum severity threshold
                  </label>
                  <select
                    id="notif-min-sev"
                    className="select"
                    disabled={!isAdmin}
                    value={notifSettings.min_severity}
                    onChange={(e) =>
                      setNotifSettings((prev) =>
                        prev ? { ...prev, min_severity: e.target.value } : prev,
                      )
                    }
                  >
                    <option value="CRITICAL">Critical only</option>
                    <option value="HIGH">High and above</option>
                    <option value="MEDIUM">Medium and above</option>
                    <option value="LOW">All severities (Low+)</option>
                  </select>
                </div>

                <div className="field">
                  <label htmlFor="notif-cooldown" className="field__label">
                    Deduplication cooldown (seconds)
                  </label>
                  <input
                    id="notif-cooldown"
                    type="number"
                    min="5"
                    max="3600"
                    className="input"
                    disabled={!isAdmin}
                    value={notifSettings.cooldown_sec}
                    onChange={(e) =>
                      setNotifSettings((prev) =>
                        prev
                          ? { ...prev, cooldown_sec: Number.parseInt(e.target.value, 10) || 30 }
                          : prev,
                      )
                    }
                  />
                </div>
              </div>

              <fieldset className="fieldset-clean">
                <legend className="field__label">Event categories routed externally</legend>
                <div className="checkbox-grid">
                  {EVENT_TYPES.map((evt) => (
                    <label key={evt} className="checkbox-row">
                      <input
                        type="checkbox"
                        disabled={!isAdmin}
                        checked={notifSettings.event_types.includes(evt)}
                        onChange={() => toggleNotifEventType(evt)}
                      />
                      <span>{evt}</span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <label className="checkbox-row">
                <input
                  type="checkbox"
                  disabled={!isAdmin}
                  checked={notifSettings.include_snapshot}
                  onChange={(e) =>
                    setNotifSettings((prev) =>
                      prev ? { ...prev, include_snapshot: e.target.checked } : prev,
                    )
                  }
                />
                <span>Attach alert frame snapshot to SMTP email (off by default to protect camera privacy)</span>
              </label>

              {isAdmin ? (
                <div className="toolbar-inline">
                  <button type="submit" className="btn btn--primary" disabled={savingNotif}>
                    <Bell size={15} strokeWidth={1.6} aria-hidden="true" />
                    {savingNotif ? 'Saving' : 'Save notification preferences'}
                  </button>
                  {(['in_app', 'email', 'telegram', 'ntfy'] as NotificationChannel[]).map((ch) => {
                    const label = ch === 'in_app' ? 'in-app' : ch;
                    return (
                      <button
                        key={ch}
                        type="button"
                        className="btn btn--sm"
                        disabled={testingChannel !== null}
                        onClick={() => void handleTestNotification(ch)}
                      >
                        <Send size={13} strokeWidth={1.6} aria-hidden="true" />
                        {testingChannel === ch ? `Testing ${label}` : `Test ${label}`}
                      </button>
                    );
                  })}
                </div>
              ) : null}
            </form>
          ) : loading ? (
            <div className="skeleton" role="status" aria-busy="true">
              <span className="visually-hidden">Loading notification settings</span>
            </div>
          ) : (
            <p className="panel__meta">Notification settings are currently unavailable.</p>
          )}

          {canOperate && notifLogs.length > 0 ? (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">Time</th>
                    <th scope="col">Channel</th>
                    <th scope="col">Subject</th>
                    <th scope="col">Status</th>
                    <th scope="col">Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {notifLogs.slice(0, 10).map((log) => (
                    <tr key={log.id}>
                      <td className="mono">{log.timestamp}</td>
                      <td className="mono">{log.channel}</td>
                      <td>{log.subject}</td>
                      <td>
                        <StatusChip
                          tone={
                            log.status === 'sent' || log.status === 'test_ok'
                              ? 'success'
                              : log.status === 'failed' || log.status === 'test_failed'
                                ? 'danger'
                                : 'neutral'
                          }
                          label={log.status}
                        />
                      </td>
                      <td className="panel__meta">{log.detail || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      </section>

      {isAdmin ? (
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
                Authentication, user management, camera state changes, zone updates, and blocked access attempts are logged here.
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
      ) : null}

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
              disabled={deletingFace}
              onClick={() => void handleDeleteFace()}
            >
              {deletingFace ? 'Removing' : 'Remove profile'}
            </button>
          </>
        }
      >
        <div className="meter-list">
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}
          <p>
            Remove <strong>{deleteFaceTarget?.name}</strong> and delete its reference image from disk?
          </p>
        </div>
      </Modal>
    </>
  );
}
