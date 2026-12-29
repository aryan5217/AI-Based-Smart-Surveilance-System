import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, FlaskConical, Pause, Play, RefreshCw, RotateCcw, Sparkles } from 'lucide-react';
import { api } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip, severityLabel, severityTone } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import type {
  AlertStatus,
  DemoOverviewResponse,
  DemoRecording,
  UserRole,
} from '../types/api';

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function formatDemoStatus(status: string): string {
  if (status === 'resolved') return 'Resolved';
  if (status === 'acknowledged') return 'Acknowledged';
  return 'New';
}

export function DemoModePage() {
  const { canOperate } = useAuth();
  const [roleView, setRoleView] = useState<UserRole>('admin');
  const [data, setData] = useState<DemoOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [busyAlertId, setBusyAlertId] = useState<number | null>(null);
  const [feedsPaused, setFeedsPaused] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [activeClip, setActiveClip] = useState<DemoRecording | null>(null);
  const seqRef = useRef(0);

  const loadDemo = useCallback(async (role: UserRole, signal?: AbortSignal) => {
    const reqId = ++seqRef.current;
    setError(null);
    try {
      const res = await api.getDemoOverview(role, signal);
      if (reqId !== seqRef.current) return;
      setData(res);
    } catch (err) {
      if (isAbortError(err) || reqId !== seqRef.current) return;
      setError(err instanceof Error ? err.message : 'Unable to load demonstration mode');
    } finally {
      if (reqId === seqRef.current && !signal?.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadDemo(roleView, controller.signal);
    return () => controller.abort();
  }, [roleView, loadDemo]);

  const handleSimulate = async () => {
    if (!canOperate) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.simulateDemoEvent({
        camera_name: data?.cameras[0]?.name,
      });
      setNotice(
        `Simulated detection "${res.alert.label}" added to isolated demo database (ID #${res.alert.id}).`,
      );
      await loadDemo(roleView);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to simulate event');
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async () => {
    if (!canOperate) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.resetDemo();
      setNotice('Isolated demonstration database reset to baseline sample dataset.');
      await loadDemo(roleView);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to reset demo data');
    } finally {
      setBusy(false);
    }
  };

  const handleDemoStatus = async (alertId: number, status: AlertStatus) => {
    if (!canOperate) return;
    setBusyAlertId(alertId);
    setError(null);
    try {
      await api.updateDemoAlertStatus(alertId, status);
      setNotice(`Simulated incident #${alertId} marked ${formatDemoStatus(status).toLowerCase()}.`);
      await loadDemo(roleView);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to update demo alert');
    } finally {
      setBusyAlertId(null);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Isolated demonstration mode</h1>
          <p className="page-header__subtitle">
            Hardware-free classroom and project showcase with synthetic feeds, simulated events, and role previews
          </p>
        </div>
        <div className="page-header__actions">
          <button
            type="button"
            className="btn"
            aria-pressed={feedsPaused}
            onClick={() => setFeedsPaused((prev) => !prev)}
          >
            {feedsPaused ? (
              <Play size={15} strokeWidth={1.6} aria-hidden="true" />
            ) : (
              <Pause size={15} strokeWidth={1.6} aria-hidden="true" />
            )}
            {feedsPaused ? 'Resume simulated feeds' : 'Pause simulated feeds'}
          </button>
          {canOperate && roleView !== 'viewer' ? (
            <>
              <button
                type="button"
                className="btn btn--primary"
                disabled={busy}
                onClick={() => void handleSimulate()}
              >
                <Sparkles size={15} strokeWidth={1.6} aria-hidden="true" />
                Simulate detection
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void handleReset()}
              >
                <RotateCcw size={15} strokeWidth={1.6} aria-hidden="true" />
                Reset demo data
              </button>
            </>
          ) : null}
          <button type="button" className="btn" onClick={() => void loadDemo(roleView)}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      <div className="notice-banner notice-banner--warning demo-banner" role="note">
        <div className="notice-banner__content">
          <FlaskConical
            className="notice-banner__icon"
            size={18}
            strokeWidth={1.6}
            aria-hidden="true"
          />
          <p>
            <strong>Simulated Demonstration Environment: Not Real AI Detection.</strong>{' '}
            {data?.notice ||
              'All feeds, alerts, recordings, and analytics below are synthetic and stored in an isolated database. Demo actions never touch real cameras, production SQLite records, biometric registries, or external notification channels.'}
          </p>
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

      <section className="panel" aria-labelledby="demo-roles-heading">
        <div className="panel__header">
          <h2 id="demo-roles-heading" className="panel__title">
            Demonstration role perspective
          </h2>
          <div className="toolbar-inline" role="group" aria-label="Switch demo role preview">
            {(['admin', 'operator', 'viewer'] as UserRole[]).map((r) => (
              <button
                key={r}
                type="button"
                className={roleView === r ? 'btn btn--sm btn--primary' : 'btn btn--sm'}
                aria-pressed={roleView === r}
                onClick={() => setRoleView(r)}
              >
                {r === 'admin' ? 'Administrator' : r === 'operator' ? 'Operator' : 'Viewer'}
              </button>
            ))}
          </div>
        </div>
        {data ? (
          <div className="panel__body meter-list">
            <div className="notice-banner" role="note">
              <span>
                Read-only perspective preview: switching roles here only previews demo visibility
                and does not modify or grant real account privileges.
              </span>
            </div>
            <dl className="kv-list">
              <div className="kv-item">
                <dt>Demo account</dt>
                <dd className="mono">{data.active_role.username}</dd>
              </div>
              <div className="kv-item">
                <dt>Role</dt>
                <dd>{data.active_role.label}</dd>
              </div>
              <div className="kv-item">
                <dt>Scope</dt>
                <dd>{data.active_role.permissions}</dd>
              </div>
              <div className="kv-item">
                <dt>Visible synthetic feeds</dt>
                <dd className="mono">{data.cameras.length}</dd>
              </div>
            </dl>
          </div>
        ) : null}
      </section>

      {loading ? (
        <div className="skeleton-stack" role="status" aria-busy="true">
          <span className="visually-hidden">Loading demonstration environment</span>
          <div className="skeleton" />
          <div className="skeleton" />
        </div>
      ) : data ? (
        <>
          <section className="camera-grid" aria-label="Simulated camera feeds">
            {data.cameras.map((cam) => (
              <article key={cam.name} className="camera-card">
                <div className="camera-card__head">
                  <h3 className="camera-card__name">{cam.name}</h3>
                  <StatusChip tone="warning" label="Simulated feed" />
                </div>
                <div className="camera-stage">
                  {feedsPaused ? (
                    <div className="camera-stage__empty">
                      <p className="state-box__title">Simulated feed paused</p>
                      <p className="state-box__desc">
                        Resume simulated feeds to display synthetic OpenCV motion frames.
                      </p>
                    </div>
                  ) : (
                    <img
                      src={cam.stream_url}
                      alt={`Simulated demonstration feed for ${cam.name}`}
                      className="camera-stage__img"
                    />
                  )}
                </div>
                <div className="camera-telemetry">
                  <div className="camera-telemetry__metrics">
                    <span>
                      Synthetic source<span className="camera-telemetry__value">{cam.source}</span>
                    </span>
                    <span>
                      Simulated FPS<span className="camera-telemetry__value">{cam.fps}</span>
                    </span>
                  </div>
                  <StatusChip tone="info" label="Isolated demo" />
                </div>
              </article>
            ))}
          </section>

          <section className="panel" aria-labelledby="demo-alerts-heading">
            <div className="panel__header">
              <h2 id="demo-alerts-heading" className="panel__title">
                Simulated alert queue
              </h2>
              <span className="panel__meta mono">
                {data.analytics.totals.open_alerts} open / {data.analytics.totals.total_alerts} total
              </span>
            </div>
            <div className="table-wrap">
              <table className="data-table" aria-labelledby="demo-alerts-heading">
                <thead>
                  <tr>
                    <th scope="col">Camera</th>
                    <th scope="col">Simulated event</th>
                    <th scope="col">Severity</th>
                    <th scope="col">Status</th>
                    {canOperate && roleView !== 'viewer' ? (
                      <th scope="col" className="align-right">Action</th>
                    ) : null}
                  </tr>
                </thead>
                <tbody>
                  {data.alerts.map((alert) => (
                    <tr key={alert.id}>
                      <td>{alert.camera_name}</td>
                      <td>{alert.label}</td>
                      <td>
                        <StatusChip
                          tone={severityTone(alert.severity)}
                          label={severityLabel(alert.severity)}
                        />
                      </td>
                      <td>
                        <StatusChip
                          tone={
                            alert.status === 'resolved'
                              ? 'success'
                              : alert.status === 'acknowledged'
                                ? 'neutral'
                                : 'warning'
                          }
                          label={formatDemoStatus(String(alert.status))}
                        />
                      </td>
                      {canOperate && roleView !== 'viewer' ? (
                        <td>
                          <div className="table-actions">
                            {alert.status !== 'resolved' ? (
                              <button
                                type="button"
                                className="btn btn--sm"
                                disabled={busyAlertId === alert.id}
                                aria-label={`${
                                  alert.status === 'new' ? 'Acknowledge' : 'Resolve'
                                } simulated alert #${alert.id} (${alert.label})`}
                                onClick={() =>
                                  void handleDemoStatus(
                                    alert.id,
                                    alert.status === 'new' ? 'acknowledged' : 'resolved',
                                  )
                                }
                              >
                                <Check size={14} strokeWidth={1.6} aria-hidden="true" />
                                {alert.status === 'new' ? 'Ack' : 'Resolve'}
                              </button>
                            ) : null}
                          </div>
                        </td>
                      ) : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <div className="two-col-grid">
            <section className="panel" aria-labelledby="demo-recordings-heading">
              <div className="panel__header">
                <h2 id="demo-recordings-heading" className="panel__title">
                  Simulated sample recordings
                </h2>
                <span className="panel__meta mono">{data.recordings.length} clips</span>
              </div>
              <div className="table-wrap">
                <table className="data-table" aria-labelledby="demo-recordings-heading">
                  <thead>
                    <tr>
                      <th scope="col">Camera</th>
                      <th scope="col">Trigger</th>
                      <th scope="col" className="num">Size</th>
                      <th scope="col" className="align-right">Playback</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recordings.map((rec) => (
                      <tr key={rec.id}>
                        <td>{rec.camera_name}</td>
                        <td>{rec.trigger}</td>
                        <td className="num">{rec.size_kb} KB</td>
                        <td>
                          <div className="table-actions">
                            <button
                              type="button"
                              className="btn btn--sm btn--primary"
                              aria-label={`Play simulated recording from ${rec.camera_name} (${rec.trigger})`}
                              onClick={() => setActiveClip(rec)}
                            >
                              <Play size={14} strokeWidth={1.6} aria-hidden="true" />
                              Play
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="panel" aria-labelledby="demo-analytics-heading">
              <div className="panel__header">
                <h2 id="demo-analytics-heading" className="panel__title">
                  Simulated 7-day activity summary
                </h2>
                <span className="panel__meta mono">Synthetic dataset</span>
              </div>
              <div className="table-wrap">
                <table className="data-table" aria-labelledby="demo-analytics-heading">
                  <thead>
                    <tr>
                      <th scope="col">Date (simulated)</th>
                      <th scope="col" className="num">Events</th>
                      <th scope="col" className="num">High severity</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.analytics.labels.map((day, i) => (
                      <tr key={day}>
                        <td className="mono">{day}</td>
                        <td className="num">{data.analytics.detections_per_day[i]}</td>
                        <td className="num">{data.analytics.high_severity_per_day[i]}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </>
      ) : null}

      <Modal
        isOpen={Boolean(activeClip)}
        title={activeClip ? `Simulated recording: ${activeClip.camera_name}` : 'Simulated clip'}
        size="md"
        onClose={() => setActiveClip(null)}
        footer={
          <button type="button" className="btn" onClick={() => setActiveClip(null)}>
            Close
          </button>
        }
      >
        {activeClip ? (
          <div className="meter-list">
            <div className="media-frame">
              <video
                controls
                muted
                preload="metadata"
                poster="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 640 360'%3E%3Crect width='640' height='360' fill='%2316181d'/%3E%3Ctext x='50%25' y='50%25' fill='%239aa3b2' font-family='monospace' font-size='16' text-anchor='middle' dominant-baseline='middle'%3ESIMULATED DEMO RECORDING%3C/text%3E%3C/svg%3E"
                src={activeClip.video_url}
              />
            </div>
            <p className="panel__meta">
              Silent synthetic demonstration video clip (no audio track).
            </p>
          </div>
        ) : null}
      </Modal>
    </>
  );
}
