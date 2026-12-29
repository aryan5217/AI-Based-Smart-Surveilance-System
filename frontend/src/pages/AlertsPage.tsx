import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  Check,
  CheckCheck,
  Download,
  Eye,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { alertsExportUrl, api } from '../api/client';
import { AlertInspectModal } from '../components/AlertInspectModal';
import { Modal } from '../components/Modal';
import { StatusChip, severityLabel, severityTone } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import { useEvents } from '../context/EventsContext';
import type { AlertHistoryItem, AlertItem, AlertStatus, CameraItem } from '../types/api';

const PAGE_SIZE = 20;

function resolvedStatus(alert: AlertItem): AlertStatus {
  if (alert.status === 'resolved') return 'resolved';
  if (alert.status === 'acknowledged' || Boolean(alert.acknowledged)) return 'acknowledged';
  return 'new';
}

function statusChipTone(status: AlertStatus): 'warning' | 'neutral' | 'success' {
  if (status === 'resolved') return 'success';
  if (status === 'acknowledged') return 'neutral';
  return 'warning';
}

function statusChipLabel(status: AlertStatus): string {
  if (status === 'resolved') return 'Resolved';
  if (status === 'acknowledged') return 'Acknowledged';
  return 'New';
}

export function AlertsPage() {
  const { isAdmin, canOperate } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const { lastAlertEvent, lastAcknowledgedId, markAlertAcknowledged, refreshUnreadAlerts } =
    useEvents();
  const initialLastAlertIdRef = useRef<number | null>(lastAlertEvent?.id ?? null);

  const search = searchParams.get('search') ?? '';
  const severity = searchParams.get('severity') ?? '';
  const camera = searchParams.get('camera') ?? '';
  const alertType = searchParams.get('type') ?? '';
  const statusFilter = searchParams.get('status') ?? '';
  const unackedOnly = searchParams.get('unacknowledged') === 'true';
  const offset = Math.max(0, Number.parseInt(searchParams.get('offset') ?? '0', 10) || 0);

  const [searchDraft, setSearchDraft] = useState(search);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [ackBusyId, setAckBusyId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [bulkBusy, setBulkBusy] = useState(false);

  const [selectedAlert, setSelectedAlert] = useState<AlertItem | null>(null);
  const [history, setHistory] = useState<AlertHistoryItem[]>([]);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const [noteInput, setNoteInput] = useState('');
  const [noteBusy, setNoteBusy] = useState(false);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const activeAlertIdRef = useRef<number | null>(null);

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

  useEffect(() => {
    setSearchDraft(search);
  }, [search]);

  useEffect(() => {
    if (searchDraft === search) return;
    const timer = window.setTimeout(() => {
      const next = new URLSearchParams(searchParams);
      if (!searchDraft) {
        next.delete('search');
      } else {
        next.set('search', searchDraft);
      }
      next.delete('offset');
      setSearchParams(next, { replace: true });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchDraft, search, searchParams, setSearchParams]);

  const loadAlerts = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const res = await api.getAlerts(
          {
            limit: PAGE_SIZE,
            offset,
            severity: severity || undefined,
            status: statusFilter || undefined,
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
        setSelectedIds([]);
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load alerts');
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [offset, severity, statusFilter, camera, alertType, search, unackedOnly],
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
    if (offset === 0 && !search && !severity && !camera && !alertType && !statusFilter) {
      void loadAlerts();
    }
  }, [lastAlertEvent, offset, search, severity, camera, alertType, statusFilter, loadAlerts]);

  useEffect(() => {
    if (lastAcknowledgedId === null) return;
    setAlerts((prev) =>
      prev.map((item) =>
        item.id === lastAcknowledgedId
          ? { ...item, acknowledged: 1, status: item.status === 'resolved' ? 'resolved' : 'acknowledged' }
          : item,
      ),
    );
    setSelectedAlert((prev) =>
      prev && prev.id === lastAcknowledgedId
        ? { ...prev, acknowledged: 1, status: prev.status === 'resolved' ? 'resolved' : 'acknowledged' }
        : prev,
    );
  }, [lastAcknowledgedId]);

  const openInspect = async (alert: AlertItem) => {
    activeAlertIdRef.current = alert.id;
    setSnapshotFailed(false);
    setSelectedAlert(alert);
    setNoteInput('');
    setModalError(null);
    setHistoryError(null);
    setHistory([]);
    try {
      const res = await api.getAlertHistory(alert.id);
      if (activeAlertIdRef.current === alert.id) {
        setHistory(Array.isArray(res.history) ? res.history : []);
      }
    } catch {
      if (activeAlertIdRef.current === alert.id) {
        setHistory([]);
        setHistoryError('Unable to load resolution history.');
      }
    }
  };

  const handleStatusChange = async (alertId: number, status: AlertStatus, note?: string) => {
    const existing =
      alerts.find((a) => a.id === alertId) ??
      (selectedAlert?.id === alertId ? selectedAlert : null);
    const wasNew = existing ? resolvedStatus(existing) === 'new' : false;
    setAckBusyId(alertId);
    setError(null);
    setModalError(null);
    try {
      const res = await api.updateAlertStatus(alertId, status, note);
      setAlerts((prev) => prev.map((item) => (item.id === alertId ? res.alert : item)));
      setSelectedAlert((prev) => (prev?.id === alertId ? res.alert : prev));
      if (activeAlertIdRef.current === alertId) {
        const hRes = await api.getAlertHistory(alertId);
        if (activeAlertIdRef.current === alertId) {
          setHistory(Array.isArray(hRes.history) ? hRes.history : []);
        }
      }
      if (wasNew && status !== 'new') {
        markAlertAcknowledged(alertId);
      } else if (!wasNew && status === 'new') {
        void refreshUnreadAlerts();
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to update incident status';
      if (activeAlertIdRef.current === alertId) {
        setModalError(msg);
      } else {
        setError(msg);
      }
    } finally {
      setAckBusyId(null);
    }
  };

  const handleAddNote = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const targetId = selectedAlert?.id;
    const trimmed = noteInput.trim();
    if (!targetId || !trimmed) return;
    setNoteBusy(true);
    setModalError(null);
    try {
      const res = await api.addAlertNote(targetId, trimmed);
      if (activeAlertIdRef.current === targetId) {
        setHistory((prev) => [res.entry, ...prev]);
        setSelectedAlert((prev) =>
          prev?.id === targetId
            ? { ...prev, resolution_note: trimmed, source_kind: 'human_reviewed' }
            : prev,
        );
      }
      setAlerts((prev) =>
        prev.map((a) =>
          a.id === targetId ? { ...a, resolution_note: trimmed, source_kind: 'human_reviewed' } : a,
        ),
      );
      setNoteInput('');
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Unable to save note');
    } finally {
      setNoteBusy(false);
    }
  };

  const toggleSelectRow = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleBulkAcknowledge = async () => {
    if (selectedIds.length === 0) return;
    setBulkBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.bulkAcknowledgeAlerts(selectedIds);
      setNotice(`Acknowledged ${res.updated} selected incidents.`);
      await Promise.all([loadAlerts(), refreshUnreadAlerts()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Bulk acknowledgement failed');
    } finally {
      setBulkBusy(false);
    }
  };

  const handleClearAll = async () => {
    setClearing(true);
    setModalError(null);
    try {
      await api.clearAlerts();
      setClearModalOpen(false);
      await Promise.all([loadAlerts(), refreshUnreadAlerts()]);
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Failed to clear alerts');
    } finally {
      setClearing(false);
    }
  };

  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = offset + alerts.length;
  const exportHref = alertsExportUrl({
    severity: severity || undefined,
    status: statusFilter || undefined,
    unacknowledged: unackedOnly || undefined,
    camera: camera || undefined,
    type: alertType || undefined,
    search: search || undefined,
  });

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Alerts and incidents</h1>
          <p className="page-header__subtitle">
            Incident triage ledger with snapshots, linked recordings, operator notes, resolution history, and CSV export
          </p>
        </div>
        <div className="page-header__actions">
          {canOperate && selectedIds.length > 0 ? (
            <button
              type="button"
              className="btn btn--primary"
              disabled={bulkBusy}
              onClick={() => void handleBulkAcknowledge()}
            >
              <CheckCheck size={15} strokeWidth={1.6} aria-hidden="true" />
              Acknowledge selected ({selectedIds.length})
            </button>
          ) : null}
          <a href={exportHref} className="btn" download="sentinel-alerts-export.csv">
            <Download size={15} strokeWidth={1.6} aria-hidden="true" />
            Export CSV
          </a>
          <button type="button" className="btn" onClick={() => void loadAlerts()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          {isAdmin ? (
            <button
              type="button"
              className="btn btn--danger"
              disabled={total === 0}
              onClick={() => {
                setModalError(null);
                setClearModalOpen(true);
              }}
            >
              <Trash2 size={15} strokeWidth={1.6} aria-hidden="true" />
              Clear all
            </button>
          ) : null}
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

      {notice ? (
        <div className="notice-banner" role="status">
          <span>{notice}</span>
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
              value={searchDraft}
              onChange={(e) => setSearchDraft(e.target.value)}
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
              Category
            </label>
            <select
              id="alerts-type"
              className="select"
              value={alertType}
              onChange={(e) => updateParam('type', e.target.value)}
            >
              <option value="">All categories</option>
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

          <div className="field filter-bar__item">
            <label htmlFor="alerts-status" className="field__label">
              Incident state
            </label>
            <select
              id="alerts-status"
              className="select"
              value={statusFilter}
              onChange={(e) => updateParam('status', e.target.value)}
            >
              <option value="">All states</option>
              <option value="new">New</option>
              <option value="acknowledged">Acknowledged</option>
              <option value="resolved">Resolved</option>
            </select>
          </div>

          <div className="field filter-bar__item">
            <label htmlFor="alerts-unacked" className="checkbox-row">
              <input
                id="alerts-unacked"
                type="checkbox"
                checked={unackedOnly}
                onChange={(e) => updateParam('unacknowledged', e.target.checked ? 'true' : '')}
              />
              <span>Unacknowledged only</span>
            </label>
          </div>

          {search || severity || alertType || camera || statusFilter || unackedOnly ? (
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => setSearchParams({}, { replace: true })}
            >
              Reset filters
            </button>
          ) : null}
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
                  {canOperate ? (
                    <th scope="col" className="table-select-col">
                      <span className="sr-only">Select</span>
                    </th>
                  ) : null}
                  <th scope="col">ID</th>
                  <th scope="col">Timestamp</th>
                  <th scope="col">Camera</th>
                  <th scope="col">Event</th>
                  <th scope="col">Origin</th>
                  <th scope="col">Severity</th>
                  <th scope="col" className="num">Confidence</th>
                  <th scope="col">Status</th>
                  <th scope="col" className="num">Actions</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((alert) => {
                  const st = resolvedStatus(alert);
                  const reviewed = alert.source_kind === 'human_reviewed' || Boolean(alert.reviewed_by);
                  return (
                    <tr key={alert.id}>
                      {canOperate ? (
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Select alert #${alert.id}`}
                            checked={selectedIds.includes(alert.id)}
                            onChange={() => toggleSelectRow(alert.id)}
                          />
                        </td>
                      ) : null}
                      <td className="mono">#{alert.id}</td>
                      <td className="mono">{alert.timestamp}</td>
                      <td>
                        {alert.camera_name}
                        {alert.zone_name ? (
                          <div className="panel__meta">Zone: {alert.zone_name}</div>
                        ) : null}
                      </td>
                      <td>
                        {alert.label}
                        {alert.person_name ? ` (${alert.person_name})` : ''}
                      </td>
                      <td>
                        <StatusChip
                          tone={reviewed ? 'info' : 'neutral'}
                          label={reviewed ? 'Human reviewed' : 'AI detection'}
                        />
                      </td>
                      <td>
                        <StatusChip
                          tone={severityTone(alert.severity)}
                          label={severityLabel(alert.severity)}
                        />
                      </td>
                      <td className="num">{Number(alert.confidence || 0).toFixed(1)}%</td>
                      <td>
                        <StatusChip tone={statusChipTone(st)} label={statusChipLabel(st)} />
                      </td>
                      <td>
                        <div className="table-actions">
                          <button
                            type="button"
                            className="btn btn--sm"
                            aria-label={`Inspect alert #${alert.id} (${alert.label})`}
                            onClick={() => void openInspect(alert)}
                          >
                            <Eye size={14} strokeWidth={1.6} aria-hidden="true" />
                            Inspect
                          </button>
                          {canOperate && st === 'new' ? (
                            <button
                              type="button"
                              className="btn btn--sm btn--primary"
                              disabled={ackBusyId === alert.id}
                              aria-label={`Acknowledge alert #${alert.id} (${alert.label})`}
                              onClick={() => void handleStatusChange(alert.id, 'acknowledged')}
                            >
                              <Check size={14} strokeWidth={1.6} aria-hidden="true" />
                              Ack
                            </button>
                          ) : null}
                          {canOperate && st === 'acknowledged' ? (
                            <button
                              type="button"
                              className="btn btn--sm"
                              disabled={ackBusyId === alert.id}
                              aria-label={`Resolve alert #${alert.id} (${alert.label})`}
                              onClick={() => void handleStatusChange(alert.id, 'resolved')}
                            >
                              Resolve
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

      <AlertInspectModal
        alert={selectedAlert}
        canOperate={canOperate}
        ackBusyId={ackBusyId}
        modalError={modalError}
        history={history}
        historyError={historyError}
        noteInput={noteInput}
        noteBusy={noteBusy}
        snapshotFailed={snapshotFailed}
        onSnapshotError={() => setSnapshotFailed(true)}
        onNoteInputChange={setNoteInput}
        onAddNote={(e) => void handleAddNote(e)}
        onStatusChange={(id, nextStatus) => void handleStatusChange(id, nextStatus)}
        onClose={() => {
          activeAlertIdRef.current = null;
          setSelectedAlert(null);
        }}
      />

      <Modal
        isOpen={clearModalOpen}
        title="Clear all alerts"
        size="sm"
        onClose={() => {
          setModalError(null);
          setClearModalOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setModalError(null);
                setClearModalOpen(false);
              }}
            >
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
        <div className="meter-list">
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}
          <p>
            This permanently deletes all {total} alert records from SQLite. Recorded video clips and audit log entries remain intact.
          </p>
        </div>
      </Modal>
    </>
  );
}
