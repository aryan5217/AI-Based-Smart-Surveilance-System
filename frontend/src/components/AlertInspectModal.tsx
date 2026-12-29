import { Link } from 'react-router-dom';
import { Check, Film, MessageSquarePlus } from 'lucide-react';
import { alertSnapshotUrl, footageVideoUrl } from '../api/client';
import { Modal } from './Modal';
import { StatusChip, severityLabel, severityTone } from './StatusChip';
import type { AlertHistoryItem, AlertItem, AlertStatus } from '../types/api';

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

interface AlertInspectModalProps {
  alert: AlertItem | null;
  canOperate: boolean;
  ackBusyId: number | null;
  modalError: string | null;
  history: AlertHistoryItem[];
  historyError: string | null;
  noteInput: string;
  noteBusy: boolean;
  snapshotFailed: boolean;
  onSnapshotError: () => void;
  onNoteInputChange: (val: string) => void;
  onAddNote: (event: React.FormEvent<HTMLFormElement>) => void;
  onStatusChange: (alertId: number, status: AlertStatus) => void;
  onClose: () => void;
}

export function AlertInspectModal({
  alert,
  canOperate,
  ackBusyId,
  modalError,
  history,
  historyError,
  noteInput,
  noteBusy,
  snapshotFailed,
  onSnapshotError,
  onNoteInputChange,
  onAddNote,
  onStatusChange,
  onClose,
}: AlertInspectModalProps) {
  return (
    <Modal
      isOpen={Boolean(alert)}
      title={alert ? `Incident #${alert.id}: ${alert.label}` : 'Incident detail'}
      size="md"
      onClose={onClose}
      footer={
        alert ? (
          <>
            {canOperate && resolvedStatus(alert) !== 'acknowledged' ? (
              <button
                type="button"
                className="btn"
                disabled={ackBusyId === alert.id}
                onClick={() => onStatusChange(alert.id, 'acknowledged')}
              >
                Mark acknowledged
              </button>
            ) : null}
            {canOperate && resolvedStatus(alert) !== 'resolved' ? (
              <button
                type="button"
                className="btn btn--primary"
                disabled={ackBusyId === alert.id}
                onClick={() => onStatusChange(alert.id, 'resolved')}
              >
                <Check size={15} strokeWidth={1.6} aria-hidden="true" />
                Mark resolved
              </button>
            ) : null}
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </>
        ) : null
      }
    >
      {alert ? (
        <div className="meter-list">
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}
          <dl className="kv-list">
            <div className="kv-item">
              <dt>Camera</dt>
              <dd>{alert.camera_name}</dd>
            </div>
            <div className="kv-item">
              <dt>Timestamp</dt>
              <dd className="mono">{alert.timestamp}</dd>
            </div>
            <div className="kv-item">
              <dt>Origin</dt>
              <dd>
                {alert.source_kind === 'human_reviewed' || alert.reviewed_by
                  ? `Human reviewed (${alert.reviewed_by || 'operator'})`
                  : 'AI detection (unreviewed)'}
              </dd>
            </div>
            <div className="kv-item">
              <dt>Status &amp; Severity</dt>
              <dd className="toolbar-inline">
                <StatusChip
                  tone={statusChipTone(resolvedStatus(alert))}
                  label={statusChipLabel(resolvedStatus(alert))}
                />
                <StatusChip
                  tone={severityTone(alert.severity)}
                  label={severityLabel(alert.severity)}
                />
              </dd>
            </div>
          </dl>

          {alert.snapshot_path && !snapshotFailed ? (
            <div className="media-frame">
              <img
                src={alertSnapshotUrl(alert.id)}
                alt={`Captured frame for alert ${alert.id}`}
                onError={onSnapshotError}
              />
            </div>
          ) : (
            <div className="notice-banner">
              <span>
                {alert.snapshot_path
                  ? 'Snapshot file is no longer available on disk (may have been pruned by retention).'
                  : 'No snapshot was captured for this alert.'}
              </span>
            </div>
          )}

          {alert.footage_id ? (
            <div className="field">
              <span className="field__label">Linked recording</span>
              <div className="media-frame">
                <video
                  controls
                  muted
                  preload="metadata"
                  poster={
                    alert.snapshot_path && !snapshotFailed ? alertSnapshotUrl(alert.id) : undefined
                  }
                  src={footageVideoUrl(alert.footage_id)}
                />
              </div>
            </div>
          ) : alert.footage_path ? (
            <div className="notice-banner">
              <span>Recording file: {alert.footage_path}</span>
              <Link
                to={`/recordings?camera=${encodeURIComponent(alert.camera_name)}`}
                className="btn btn--sm"
                onClick={onClose}
              >
                <Film size={14} strokeWidth={1.6} aria-hidden="true" />
                Open library
              </Link>
            </div>
          ) : null}

          {canOperate ? (
            <form className="meter-list" onSubmit={onAddNote}>
              <div className="field">
                <label htmlFor="incident-note-input" className="field__label">
                  Add operator note
                </label>
                <div className="toolbar-inline">
                  <input
                    id="incident-note-input"
                    type="text"
                    className="input"
                    maxLength={500}
                    placeholder="Record triage findings or resolution summary"
                    value={noteInput}
                    onChange={(e) => onNoteInputChange(e.target.value)}
                  />
                  <button
                    type="submit"
                    className="btn btn--primary"
                    disabled={noteBusy || !noteInput.trim()}
                  >
                    <MessageSquarePlus size={15} strokeWidth={1.6} aria-hidden="true" />
                    Save note
                  </button>
                </div>
              </div>
            </form>
          ) : null}

          <div className="field">
            <span className="field__label">Resolution history</span>
            {historyError ? (
              <p className="panel__meta" role="alert">
                {historyError}
              </p>
            ) : history.length === 0 ? (
              <p className="panel__meta">No operator triage actions recorded yet.</p>
            ) : (
              <div className="history-list" role="region" aria-label="Incident resolution history">
                {history.map((item) => (
                  <div key={item.id} className="history-item">
                    <div className="history-item__meta">
                      <span className="history-item__actor mono">
                        <span>{item.actor}</span>
                        <span>{item.action}</span>
                      </span>
                      <span className="mono">{item.timestamp}</span>
                    </div>
                    {item.note ? <span>{item.note}</span> : null}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      ) : null}
    </Modal>
  );
}
