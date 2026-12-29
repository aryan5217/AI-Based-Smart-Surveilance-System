import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, RefreshCw } from 'lucide-react';
import { api } from '../api/client';
import { CameraFeedTile } from '../components/CameraFeedTile';
import { MeterBar } from '../components/MeterBar';
import { StatusChip, severityLabel, severityTone } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import { useEvents } from '../context/EventsContext';
import type { AlertItem, CameraItem, StatsResponse, SystemHealth } from '../types/api';

export function DashboardPage() {
  const { canOperate } = useAuth();
  const {
    cameraOverrides,
    lastAlertEvent,
    lastAcknowledgedId,
    markAlertAcknowledged,
    clearCameraOverrides,
  } = useEvents();
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [togglingCam, setTogglingCam] = useState<string | null>(null);
  const [ackBusy, setAckBusy] = useState<number | null>(null);
  const seenAlertIdsRef = useRef<Set<number>>(new Set());

  const loadOverview = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const [statsRes, healthRes, alertsRes] = await Promise.all([
        api.getStats(signal),
        api.getSystemHealth(signal),
        api.getAlerts({ limit: 8 }, signal),
      ]);
      setStats(statsRes);
      setHealth(healthRes);
      setAlerts(alertsRes.alerts);
      clearCameraOverrides();
      seenAlertIdsRef.current = new Set(alertsRes.alerts.map((a) => a.id));
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Unable to load dashboard telemetry');
    } finally {
      setLoading(false);
    }
  }, [clearCameraOverrides]);

  useEffect(() => {
    const controller = new AbortController();
    void loadOverview(controller.signal);
    return () => controller.abort();
  }, [loadOverview]);

  useEffect(() => {
    if (!lastAlertEvent) return;
    if (seenAlertIdsRef.current.has(lastAlertEvent.id)) return;
    seenAlertIdsRef.current.add(lastAlertEvent.id);
    setAlerts((prev) => [lastAlertEvent, ...prev].slice(0, 8));
    setStats((prev) =>
      prev
        ? {
            ...prev,
            total: prev.total + 1,
            unacknowledged: prev.unacknowledged + 1,
            critical:
              prev.critical + (String(lastAlertEvent.severity).toUpperCase() === 'CRITICAL' ? 1 : 0),
            high: prev.high + (String(lastAlertEvent.severity).toUpperCase() === 'HIGH' ? 1 : 0),
            last_alert: lastAlertEvent.timestamp,
          }
        : prev,
    );
  }, [lastAlertEvent]);

  useEffect(() => {
    if (lastAcknowledgedId === null) return;
    setAlerts((prev) =>
      prev.map((a) => (a.id === lastAcknowledgedId ? { ...a, acknowledged: 1 } : a)),
    );
  }, [lastAcknowledgedId]);

  const cameras: CameraItem[] = (health?.cameras.items ?? []).map((cam) => {
    const override = cameraOverrides[cam.name];
    return override ? { ...cam, ...override } : cam;
  });

  const primaryCamera = cameras[0] ?? null;

  const handleToggleCamera = async (camera: CameraItem) => {
    setTogglingCam(camera.name);
    try {
      await api.setCameraEnabled(camera.name, !camera.enabled);
      await loadOverview();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update camera state');
    } finally {
      setTogglingCam(null);
    }
  };

  const handleAcknowledge = async (alertId: number) => {
    setAckBusy(alertId);
    try {
      await api.acknowledgeAlert(alertId);
      setAlerts((prev) =>
        prev.map((a) => (a.id === alertId ? { ...a, acknowledged: 1 } : a)),
      );
      setStats((prev) =>
        prev ? { ...prev, unacknowledged: Math.max(0, prev.unacknowledged - 1) } : prev,
      );
      markAlertAcknowledged(alertId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to acknowledge alert');
    } finally {
      setAckBusy(null);
    }
  };

  if (loading) {
    return (
      <section aria-label="Loading dashboard">
        <div className="kpi-grid">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="kpi-tile">
              <div className="skeleton" />
              <div className="skeleton" />
            </div>
          ))}
        </div>
      </section>
    );
  }

  const storage = health?.storage;
  const engine = health?.engine;
  const models = health?.models;

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Operations overview</h1>
          <p className="page-header__subtitle">
            Live backend telemetry, primary camera feed, and unacknowledged incidents
          </p>
        </div>
        <div className="page-header__actions">
          <button
            type="button"
            className="btn"
            onClick={() => void loadOverview()}
          >
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          <Link to="/live" className="btn btn--primary">
            Open live grid
          </Link>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadOverview()}>
            Retry
          </button>
        </div>
      ) : null}

      <section className="kpi-grid" aria-label="Key operational metrics">
        <div className="kpi-tile">
          <span className="kpi-tile__label">Cameras online</span>
          <span className="kpi-tile__value">
            {cameras.filter((c) => c.status === 'online').length} / {cameras.length}
          </span>
          <span className="kpi-tile__sub">
            {cameras.filter((c) => c.enabled).length} enabled in backend
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">Unacknowledged alerts</span>
          <span className="kpi-tile__value">{stats?.unacknowledged ?? 0}</span>
          <span className="kpi-tile__sub">{stats?.total ?? 0} total recorded</span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">Critical and high</span>
          <span className="kpi-tile__value">
            {(stats?.critical ?? 0) + (stats?.high ?? 0)}
          </span>
          <span className="kpi-tile__sub">
            {stats?.critical ?? 0} critical, {stats?.high ?? 0} high
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">Footage quota used</span>
          <span className="kpi-tile__value">
            {(storage?.quota_used_pct ?? 0).toFixed(1)}%
          </span>
          <span className="kpi-tile__sub">
            {(storage?.footage_mb ?? 0).toFixed(1)} MB of {storage?.quota_gb ?? 0} GB
          </span>
        </div>
      </section>

      <div className="overview-grid">
        {primaryCamera ? (
          <CameraFeedTile
            camera={primaryCamera}
            busy={togglingCam === primaryCamera.name}
            onToggleEnabled={canOperate ? (cam) => void handleToggleCamera(cam) : undefined}
          />
        ) : (
          <section className="panel panel--padded">
            <div className="state-box">
              <p className="state-box__title">No cameras configured</p>
              <p className="state-box__desc">
                Add a USB webcam or RTSP source under Camera management, or preview synthetic feeds in Demo mode.
              </p>
            </div>
          </section>
        )}

        <section className="panel" aria-labelledby="health-summary-heading">
          <div className="panel__header">
            <h2 id="health-summary-heading" className="panel__title">
              System health
            </h2>
            <Link to="/health" className="btn btn--ghost btn--sm">
              Full diagnostics
            </Link>
          </div>
          <div className="panel__body meter-list">
            <dl className="kv-list">
              <div className="kv-item">
                <dt>AI engine</dt>
                <dd>
                  <StatusChip
                    tone={
                      engine?.status === 'online'
                        ? 'success'
                        : engine?.status === 'disabled'
                          ? 'neutral'
                          : 'warning'
                    }
                    label={engine?.status || 'offline'}
                    liveDot={engine?.status === 'online'}
                  />
                </dd>
              </div>
              <div className="kv-item">
                <dt>Capture vs AI rate</dt>
                <dd className="mono">
                  {(engine?.fps ?? 0).toFixed(1)} fps / {(models?.measured_ai_fps ?? engine?.ai_fps ?? 0).toFixed(2)} ai fps
                </dd>
              </div>
            </dl>

            <MeterBar
              label="CPU utilization"
              valueLabel={`${(health?.cpu_percent ?? 0).toFixed(1)}%`}
              percent={health?.cpu_percent ?? 0}
            />
            <MeterBar
              label="Memory"
              valueLabel={`${(health?.ram_used_gb ?? 0).toFixed(1)} / ${(health?.ram_total_gb ?? 0).toFixed(1)} GB`}
              percent={health?.ram_used_pct ?? 0}
            />
            <MeterBar
              label="Disk volume"
              valueLabel={`${(storage?.disk_free_gb ?? 0).toFixed(1)} GB free`}
              percent={storage?.disk_used_pct ?? 0}
            />
          </div>
        </section>
      </div>

      <section className="panel" aria-labelledby="recent-alerts-heading">
        <div className="panel__header">
          <h2 id="recent-alerts-heading" className="panel__title">
            Recent alerts
          </h2>
          <Link to="/alerts" className="btn btn--ghost btn--sm">
            View all alerts
          </Link>
        </div>

        {alerts.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No alerts recorded yet</p>
            <p className="state-box__desc">
              Detection, motion, and security events logged by the backend will stream here in real time.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Camera</th>
                  <th scope="col">Event</th>
                  <th scope="col">Severity</th>
                  <th scope="col" className="num">Confidence</th>
                  <th scope="col" className="num">Action</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((alert) => {
                  const isAcked = Boolean(alert.acknowledged);
                  return (
                    <tr key={alert.id}>
                      <td className="mono">{alert.timestamp}</td>
                      <td>{alert.camera_name}</td>
                      <td>{alert.label}</td>
                      <td>
                        <StatusChip
                          tone={severityTone(alert.severity)}
                          label={severityLabel(alert.severity)}
                        />
                      </td>
                      <td className="num">{Number(alert.confidence || 0).toFixed(1)}%</td>
                      <td>
                        <div className="table-actions">
                          {isAcked ? (
                            <span className="panel__meta">Acknowledged</span>
                          ) : canOperate ? (
                            <button
                              type="button"
                              className="btn btn--sm"
                              disabled={ackBusy === alert.id}
                              aria-label={`Acknowledge alert #${alert.id} (${alert.label})`}
                              onClick={() => void handleAcknowledge(alert.id)}
                            >
                              <Check size={14} strokeWidth={1.6} aria-hidden="true" />
                              Acknowledge
                            </button>
                          ) : (
                            <span className="panel__meta">Open</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
