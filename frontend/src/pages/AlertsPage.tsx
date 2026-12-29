import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Check, Eye, Film, RefreshCw, Trash2 } from 'lucide-react';
import { alertSnapshotUrl, api, footageVideoUrl } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip, severityLabel, severityTone } from '../components/StatusChip';
import { useEvents } from '../context/EventsContext';
import type { AlertItem, CameraItem } from '../types/api';

const PAGE_SIZE = 20;

export function AlertsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { lastAlertEvent, lastAcknowledgedId, markAlertAcknowledged, refreshUnreadAlerts } =
    useEvents();
  const initialLastAlertIdRef = useRef<number | null>(lastAlertEvent?.id ?? null);

  const search = searchParams.get('search') ?? '';
  const severity = searchParams.get('severity') ?? '';
  const camera = searchParams.get('camera') ?? '';
  const alertType = searchParams.get('type') ?? '';
  const unackedOnly = searchParams.get('unacknowledged') === 'true';
  const offset = Math.max(0, Number.parseInt(searchParams.get('offset') ?? '0', 10) || 0);

  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [ackBusyId, setAckBusyId] = useState<number | null>(null);
  const [selectedAlert, setSelectedAlert] = useState<AlertItem | null>(null);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [clearing, setClearing] = useState(false);

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (!value) {
      next.delete(key);
    } else {
      next.set(key, value);
    }
    if (key !== 'offset') {
      next.delete('offset');
    }
    setSearchParams(next, { replace: true });
  };

  const loadAlerts = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const res = await api.getAlerts(
          {
            limit: PAGE_SIZE,
            offset,
            severity: severity || undefined,
            camera: camera || undefined,
            type: alertType || undefined,
            search: search || undefined,
            unacknowledged: unackedOnly || undefined,
          },
          signal,
        );
        setAlerts(res.alerts);
        setTotal(res.total);
        setHasMore(res.has_more);
      } catch (err) {
        if ((err as Error).name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load alerts');
      } finally {
        setLoading(false);
      }
    },
    [offset, severity, camera, alertType, search, unackedOnly],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadAlerts(controller.signal);
    return () => controller.abort();
  }, [loadAlerts]);

  useEffect(() => {
    const controller = new AbortController();
    void api
      .getCameras(controller.signal)
      .then((res) => setCameras(res.cameras))
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!lastAlertEvent || lastAlertEvent.id === initialLastAlertIdRef.current) return;
    initialLastAlertIdRef.current = lastAlertEvent.id;
    if (offset === 0 && !search && !severity && !camera && !alertType) {
      void loadAlerts();
    }
  }, [lastAlertEvent, offset, search, severity, camera, alertType, loadAlerts]);

  useEffect(() => {
    if (lastAcknowledgedId === null) return;
    setAlerts((prev) =>
      prev.map((item) => (item.id === lastAcknowledgedId ? { ...item, acknowledged: 1 } : item)),
    );
  }, [lastAcknowledgedId]);

  const handleAcknowledge = async (alertId: number) => {
    setAckBusyId(alertId);
    try {
      await api.acknowledgeAlert(alertId);
      setAlerts((prev) =>
        prev.map((item) => (item.id === alertId ? { ...item, acknowledged: 1 } : item)),
      );
      if (selectedAlert?.id === alertId) {
        setSelectedAlert({ ...selectedAlert, acknowledged: 1 });
      }
      markAlertAcknowledged(alertId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to acknowledge alert');
    } finally {
      setAckBusyId(null);
    }
  };

  const handleClearAll = async () => {
    setClearing(true);
    try {
      await api.clearAlerts();
      setClearModalOpen(false);
      await Promise.all([loadAlerts(), refreshUnreadAlerts()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to clear alerts');
    } finally {
      setClearing(false);
    }
  };

  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = offset + alerts.length;

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Alerts and incidents</h1>
          <p className="page-header__subtitle">
            Searchable detection ledger with snapshots, recording links, and acknowledgement tracking
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadAlerts()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          <button
            type="button"
            className="btn btn--danger"
            disabled={total === 0}
            onClick={() => setClearModalOpen(true)}
          >
            <Trash2 size={15} strokeWidth={1.6} aria-hidden="true" />
            Clear all
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadAlerts()}>
            Retry
          </button>
        </div>
      ) : null}

      <section className="panel" aria-label="Alert filters and results">
        <div className="filter-bar">
          <div className="field filter-bar__search">
            <label htmlFor="alerts-search" className="field__label">
              Search
            </label>
            <input
              id="alerts-search"
              type="search"
              className="input"
              placeholder="Label, camera, or person"
              value={search}
              onChange={(e) => updateParam('search', e.target.value)}
            />
          </div>

          <div className="field filter-bar__item">
            <label htmlFor="alerts-severity" className="field__label">
              Severity
            </label>
            <select
              id="alerts-severity"
              className="select"
              value={severity}
              onChange={(e) => updateParam('severity', e.target.value)}
            >
              <option value="">All severities</option>
              <option value="CRITICAL">Critical</option>
              <option value="HIGH">High</option>
              <option value="MEDIUM">Medium</option>
              <option value="LOW">Low</option>
            </select>
          </div>

          <div className="field filter-bar__item">
            <label htmlFor="alerts-type" className="field__label">
              Type
            </label>
            <select
              id="alerts-type"
              className="select"
              value={alertType}
              onChange={(e) => updateParam('type', e.target.value)}
            >
              <option value="">All types</option>
              <option value="detection">Detection</option>
              <option value="weapon">Threat object</option>
              <option value="motion">Motion</option>
              <option value="face">Face</option>
            </select>
          </div>

          <div className="field filter-bar__item">
            <label htmlFor="alerts-camera" className="field__label">
              Camera
            </label>
            <select
              id="alerts-camera"
              className="select"
              value={camera}
              onChange={(e) => updateParam('camera', e.target.value)}
            >
              <option value="">All cameras</option>
              {cameras.map((cam) => (
                <option key={cam.name} value={cam.name}>
                  {cam.name}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="alerts-status" className="field__label">
              State
            </label>
            <select
              id="alerts-status"
              className="select"
              value={unackedOnly ? 'true' : ''}
              onChange={(e) => updateParam('unacknowledged', e.target.value)}
            >
              <option value="">All states</option>
              <option value="true">Unacknowledged only</option>
            </select>
          </div>
        </div>

        {loading ? (
          <div className="skeleton-stack">
            <div className="skeleton" />
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : alerts.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No matching alerts</p>
            <p className="state-box__desc">
              Adjust your search filters or wait for new events from active cameras.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">ID</th>
                  <th scope="col">Timestamp</th>
                  <th scope="col">Camera</th>
                  <th scope="col">Event</th>
                  <th scope="col">Type</th>
                  <th scope="col">Severity</th>
                  <th scope="col" className="num">Confidence</th>
                  <th scope="col">Status</th>
                  <th scope="col" className="num">Actions</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((alert) => {
                  const acked = Boolean(alert.acknowledged);
                  return (
                    <tr key={alert.id}>
                      <td className="mono">#{alert.id}</td>
                      <td className="mono">{alert.timestamp}</td>
                      <td>{alert.camera_name}</td>
                      <td>
                        {alert.label}
                        {alert.person_name ? ` (${alert.person_name})` : ''}
                      </td>
                      <td>{alert.alert_type}</td>
                      <td>
                        <StatusChip
                          tone={severityTone(alert.severity)}
                          label={severityLabel(alert.severity)}
                        />
                      </td>
                      <td className="num">{Number(alert.confidence || 0).toFixed(1)}%</td>
                      <td>
                        <StatusChip
                          tone={acked ? 'neutral' : 'warning'}
                          label={acked ? 'Acknowledged' : 'Open'}
                        />
                      </td>
                      <td>
                        <div className="table-actions">
                          <button
                            type="button"
                            className="btn btn--sm"
                            aria-label={`Inspect alert #${alert.id} (${alert.label})`}
                            onClick={() => {
                              setSnapshotFailed(false);
                              setSelectedAlert(alert);
                            }}
                          >
                            <Eye size={14} strokeWidth={1.6} aria-hidden="true" />
                            Inspect
                          </button>
                          {!acked ? (
                            <button
                              type="button"
                              className="btn btn--sm btn--primary"
                              disabled={ackBusyId === alert.id}
                              aria-label={`Acknowledge alert #${alert.id} (${alert.label})`}
                              onClick={() => void handleAcknowledge(alert.id)}
                            >
                              <Check size={14} strokeWidth={1.6} aria-hidden="true" />
                              Ack
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <div className="pagination-bar">
          <span className="mono">
            Showing {rangeStart} to {rangeEnd} of {total}
          </span>
          <div className="table-actions">
            <button
              type="button"
              className="btn btn--sm"
              disabled={offset === 0}
              onClick={() => updateParam('offset', String(Math.max(0, offset - PAGE_SIZE)))}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn btn--sm"
              disabled={!hasMore}
              onClick={() => updateParam('offset', String(offset + PAGE_SIZE))}
            >
              Next
            </button>
          </div>
        </div>
      </section>

      <Modal
        isOpen={Boolean(selectedAlert)}
        title={selectedAlert ? `Alert #${selectedAlert.id}: ${selectedAlert.label}` : 'Alert detail'}
        size="md"
        onClose={() => setSelectedAlert(null)}
        footer={
          selectedAlert ? (
            <>
              {!selectedAlert.acknowledged ? (
                <button
                  type="button"
                  className="btn btn--primary"
                  disabled={ackBusyId === selectedAlert.id}
                  onClick={() => void handleAcknowledge(selectedAlert.id)}
                >
                  <Check size={15} strokeWidth={1.6} aria-hidden="true" />
                  Acknowledge alert
                </button>
              ) : null}
              <button type="button" className="btn" onClick={() => setSelectedAlert(null)}>
                Close
              </button>
            </>
          ) : null
        }
      >
        {selectedAlert ? (
          <>
            <dl className="kv-list">
              <div className="kv-item">
                <dt>Camera</dt>
                <dd>{selectedAlert.camera_name}</dd>
              </div>
              <div className="kv-item">
                <dt>Timestamp</dt>
                <dd className="mono">{selectedAlert.timestamp}</dd>
              </div>
              <div className="kv-item">
                <dt>Severity</dt>
                <dd>
                  <StatusChip
                    tone={severityTone(selectedAlert.severity)}
                    label={severityLabel(selectedAlert.severity)}
                  />
                </dd>
              </div>
              <div className="kv-item">
                <dt>Confidence</dt>
                <dd className="mono">{Number(selectedAlert.confidence || 0).toFixed(1)}%</dd>
              </div>
            </dl>

            {selectedAlert.snapshot_path && !snapshotFailed ? (
              <div className="media-frame">
                <img
                  src={alertSnapshotUrl(selectedAlert.id)}
                  alt={`Captured frame for alert ${selectedAlert.id}`}
                  onError={() => setSnapshotFailed(true)}
                />
              </div>
            ) : (
              <div className="notice-banner">
                <span>
                  {selectedAlert.snapshot_path
                    ? 'Snapshot file is no longer available on disk (may have been pruned by retention).'
                    : 'No snapshot was captured for this alert.'}
                </span>
              </div>
            )}

            {selectedAlert.footage_id ? (
              <div className="field">
                <span className="field__label">Linked recording</span>
                <div className="media-frame">
                  <video
                    controls
                    preload="metadata"
                    poster={
                      selectedAlert.snapshot_path && !snapshotFailed
                        ? alertSnapshotUrl(selectedAlert.id)
                        : undefined
                    }
                    src={footageVideoUrl(selectedAlert.footage_id)}
                  >
                    <track kind="captions" />
                  </video>
                </div>
              </div>
            ) : selectedAlert.footage_path ? (
              <div className="notice-banner">
                <span>Recording file: {selectedAlert.footage_path}</span>
                <Link
                  to={`/recordings?camera=${encodeURIComponent(selectedAlert.camera_name)}`}
                  className="btn btn--sm"
                  onClick={() => setSelectedAlert(null)}
                >
                  <Film size={14} strokeWidth={1.6} aria-hidden="true" />
                  Open library
                </Link>
              </div>
            ) : null}
          </>
        ) : null}
      </Modal>

      <Modal
        isOpen={clearModalOpen}
        title="Clear all alerts"
        size="sm"
        onClose={() => setClearModalOpen(false)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setClearModalOpen(false)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={clearing}
              onClick={() => void handleClearAll()}
            >
              {clearing ? 'Clearing' : 'Confirm clear'}
            </button>
          </>
        }
      >
        <p>
          This permanently deletes all {total} alert records from SQLite. Recorded video clips and audit log entries remain intact.
        </p>
      </Modal>
    </>
  );
}
