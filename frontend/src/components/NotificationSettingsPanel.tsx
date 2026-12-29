import { Bell, Send } from 'lucide-react';
import { StatusChip } from './StatusChip';
import type {
  NotificationChannel,
  NotificationLogItem,
  NotificationSettings,
} from '../types/api';

const EVENT_TYPES = ['weapon', 'detection', 'face', 'motion', 'system'];

interface NotificationSettingsPanelProps {
  isAdmin: boolean;
  canOperate: boolean;
  loading: boolean;
  notifSettings: NotificationSettings | null;
  notifLogs: NotificationLogItem[];
  savingNotif: boolean;
  testingChannel: NotificationChannel | null;
  onChangeSettings: (
    updater: (prev: NotificationSettings | null) => NotificationSettings | null,
  ) => void;
  onToggleEventType: (evt: string) => void;
  onSave: (event: React.FormEvent<HTMLFormElement>) => void;
  onTestChannel: (channel: NotificationChannel) => void;
}

export function NotificationSettingsPanel({
  isAdmin,
  canOperate,
  loading,
  notifSettings,
  notifLogs,
  savingNotif,
  testingChannel,
  onChangeSettings,
  onToggleEventType,
  onSave,
  onTestChannel,
}: NotificationSettingsPanelProps) {
  const anyExternal = Boolean(
    notifSettings?.email_enabled ||
      notifSettings?.telegram_enabled ||
      notifSettings?.ntfy_enabled,
  );

  return (
    <section className="panel" aria-labelledby="notifications-heading">
      <div className="panel__header">
        <h2 id="notifications-heading" className="panel__title">
          Notification channels and alert routing
        </h2>
        <StatusChip
          tone={anyExternal ? 'info' : 'neutral'}
          label={anyExternal ? 'External alerts configured' : 'In-app only (external disabled)'}
        />
      </div>
      <div className="panel__body meter-list">
        {!isAdmin ? (
          <p className="panel__meta">
            Read-only view. Notification destination addresses and routing controls require Administrator access.
          </p>
        ) : null}
        {notifSettings ? (
          <form className="meter-list" onSubmit={onSave}>
            <div className="form-grid form-grid--2">
              <div className="field">
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={notifSettings.in_app_enabled}
                    disabled={!isAdmin}
                    onChange={(e) =>
                      onChangeSettings((prev) =>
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
                      onChangeSettings((prev) =>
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
                    onChangeSettings((prev) =>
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
                      onChangeSettings((prev) =>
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
                    onChangeSettings((prev) =>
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
                      onChangeSettings((prev) =>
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
                        onChangeSettings((prev) =>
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
                        onChangeSettings((prev) =>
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
                    onChangeSettings((prev) =>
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
                    onChangeSettings((prev) =>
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
                      onChange={() => onToggleEventType(evt)}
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
                  onChangeSettings((prev) =>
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
                      onClick={() => onTestChannel(ch)}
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
            <table className="data-table" aria-label="Recent notification delivery logs">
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
  );
}
