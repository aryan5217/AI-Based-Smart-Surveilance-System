import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Plus, Power, RefreshCw, Scan, SlidersHorizontal, Trash2, Video, Wifi } from 'lucide-react';
import { api } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip, cameraStatusLabel, cameraStatusTone } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import { useEvents } from '../context/EventsContext';
import type { CameraItem, CameraSettings, CameraTestResult } from '../types/api';

const DETECTION_CATEGORIES = ['person', 'vehicle', 'animal', 'object', 'motion'];

const DEFAULT_SETTINGS: CameraSettings = {
  person_conf: 0.25,
  general_conf: 0.35,
  motion_sensitivity: 0.5,
  detection_categories: ['person', 'vehicle', 'object', 'motion'],
  reconnect_delay: 1.5,
  monitoring_schedule: { enabled: false, start: '00:00', end: '23:59', days: [0, 1, 2, 3, 4, 5, 6] },
  recording_schedule: { enabled: false, start: '00:00', end: '23:59', days: [0, 1, 2, 3, 4, 5, 6] },
};

export function CamerasPage() {
  const { isAdmin, canOperate } = useAuth();
  const { cameraOverrides, clearCameraOverrides } = useEvents();
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);

  // Add / Edit modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editingCamera, setEditingCamera] = useState<CameraItem | null>(null);
  const [camName, setCamName] = useState('');
  const [camType, setCamType] = useState<'webcam' | 'rtsp'>('webcam');
  const [camSource, setCamSource] = useState('0');
  const [camEnabled, setCamEnabled] = useState(true);
  const [settings, setSettings] = useState<CameraSettings>(DEFAULT_SETTINGS);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<CameraTestResult | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CameraItem | null>(null);

  const loadCameras = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const res = await api.getCameras(signal);
        setCameras(res.cameras);
        clearCameraOverrides();
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load camera inventory');
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [clearCameraOverrides],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadCameras(controller.signal);
    return () => controller.abort();
  }, [loadCameras]);

  const merged = cameras.map((cam) => {
    const override = cameraOverrides[cam.name];
    return override ? { ...cam, ...override } : cam;
  });

  const openAddModal = () => {
    setEditingCamera(null);
    setCamName('');
    setCamType('webcam');
    setCamSource('0');
    setCamEnabled(true);
    setSettings(DEFAULT_SETTINGS);
    setTestResult(null);
    setModalError(null);
    setModalOpen(true);
  };

  const openEditModal = (cam: CameraItem) => {
    setEditingCamera(cam);
    setCamName(cam.name);
    const kind = (cam.type || cam.camera_type || 'webcam').toLowerCase() === 'rtsp' ? 'rtsp' : 'webcam';
    setCamType(kind);
    setCamSource(cam.source);
    setCamEnabled(cam.enabled);
    setSettings({
      ...DEFAULT_SETTINGS,
      ...(cam.settings || {}),
      monitoring_schedule: {
        ...DEFAULT_SETTINGS.monitoring_schedule,
        ...(cam.settings?.monitoring_schedule || {}),
      },
      recording_schedule: {
        ...DEFAULT_SETTINGS.recording_schedule,
        ...(cam.settings?.recording_schedule || {}),
      },
    });
    setTestResult(null);
    setModalError(null);
    setModalOpen(true);
  };

  const handleToggle = async (cam: CameraItem) => {
    setBusyName(cam.name);
    setError(null);
    try {
      await api.setCameraEnabled(cam.name, !cam.enabled);
      await loadCameras();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to toggle camera');
    } finally {
      setBusyName(null);
    }
  };

  const handleTestConnection = async () => {
    setTesting(true);
    setTestResult(null);
    setModalError(null);
    try {
      const res = await api.testCameraConnection(camSource.trim(), camType);
      setTestResult(res);
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Connection test failed');
    } finally {
      setTesting(false);
    }
  };

  const toggleCategory = (cat: string) => {
    setSettings((prev) => {
      const exists = prev.detection_categories.includes(cat);
      return {
        ...prev,
        detection_categories: exists
          ? prev.detection_categories.filter((c) => c !== cat)
          : [...prev.detection_categories, cat],
      };
    });
  };

  const handleSaveCamera = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSaving(true);
    setModalError(null);
    setNotice(null);
    try {
      if (editingCamera) {
        await api.updateCamera(editingCamera.name, {
          name: camName.trim(),
          source: camSource.trim(),
          type: camType,
          enabled: camEnabled,
          settings,
        });
        setNotice(`Updated configuration for "${camName.trim()}".`);
      } else {
        await api.createCamera({
          name: camName.trim(),
          source: camSource.trim(),
          type: camType,
          enabled: camEnabled,
          settings,
        });
        setNotice(`Added camera "${camName.trim()}".`);
      }
      setModalOpen(false);
      await loadCameras();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Failed to save camera configuration');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteCamera = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setModalError(null);
    try {
      await api.deleteCamera(deleteTarget.name);
      setNotice(`Removed camera "${deleteTarget.name}" and its associated zones.`);
      setDeleteTarget(null);
      await loadCameras();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Failed to remove camera');
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Camera management</h1>
          <p className="page-header__subtitle">
            Camera inventory, RTSP/USB source configuration, detection thresholds, schedules, and activation controls
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadCameras()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          <Link to="/zones" className="btn">
            <Scan size={15} strokeWidth={1.6} aria-hidden="true" />
            Zones &amp; masks
          </Link>
          {isAdmin ? (
            <button type="button" className="btn btn--primary" onClick={openAddModal}>
              <Plus size={15} strokeWidth={1.6} aria-hidden="true" />
              Add camera
            </button>
          ) : (
            <Link to="/live" className="btn btn--primary">
              <Video size={15} strokeWidth={1.6} aria-hidden="true" />
              Live grid
            </Link>
          )}
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadCameras()}>
            Retry
          </button>
        </div>
      ) : null}

      {notice ? (
        <div className="notice-banner" role="status">
          <span>{notice}</span>
        </div>
      ) : null}

      <section className="panel" aria-labelledby="camera-table-heading">
        <div className="panel__header">
          <h2 id="camera-table-heading" className="panel__title">
            Configured cameras
          </h2>
          <span className="panel__meta mono">{merged.length} registered</span>
        </div>

        {loading ? (
          <div className="skeleton-stack">
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : merged.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No cameras available</p>
            <p className="state-box__desc">
              {isAdmin
                ? 'Add a USB webcam index or an authorized local RTSP source to begin monitoring.'
                : 'No cameras are currently assigned to your account.'}
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Camera</th>
                  <th scope="col">Source</th>
                  <th scope="col">Type</th>
                  <th scope="col">Status</th>
                  <th scope="col" className="num">Capture FPS</th>
                  <th scope="col" className="num">AI FPS</th>
                  <th scope="col">Schedule</th>
                  <th scope="col" className="num">Control</th>
                </tr>
              </thead>
              <tbody>
                {merged.map((cam) => {
                  const monSched = cam.settings?.monitoring_schedule;
                  return (
                    <tr key={cam.name}>
                      <td>{cam.name}</td>
                      <td className="mono">{cam.source}</td>
                      <td>{cam.type || cam.camera_type || 'webcam'}</td>
                      <td>
                        <StatusChip
                          tone={cameraStatusTone(cam.status, cam.enabled)}
                          label={cameraStatusLabel(cam.status, cam.enabled)}
                          liveDot={cam.status === 'online'}
                        />
                      </td>
                      <td className="num">{Number(cam.fps || 0).toFixed(1)}</td>
                      <td className="num">{Number(cam.ai_fps || 0).toFixed(2)}</td>
                      <td className="panel__meta mono">
                        {monSched?.enabled ? `${monSched.start}-${monSched.end}` : '24/7'}
                      </td>
                      <td>
                        <div className="table-actions">
                          {canOperate ? (
                            <button
                              type="button"
                              className={cam.enabled ? 'btn btn--sm' : 'btn btn--sm btn--primary'}
                              disabled={busyName === cam.name}
                              aria-label={`${cam.enabled ? 'Deactivate' : 'Activate'} ${cam.name}`}
                              onClick={() => void handleToggle(cam)}
                            >
                              <Power size={14} strokeWidth={1.6} aria-hidden="true" />
                              {busyName === cam.name
                                ? 'Saving'
                                : cam.enabled
                                  ? 'Deactivate'
                                  : 'Activate'}
                            </button>
                          ) : null}
                          {isAdmin ? (
                            <>
                              <button
                                type="button"
                                className="btn btn--sm"
                                aria-label={`Configure ${cam.name}`}
                                onClick={() => openEditModal(cam)}
                              >
                                <SlidersHorizontal size={14} strokeWidth={1.6} aria-hidden="true" />
                                Configure
                              </button>
                              <button
                                type="button"
                                className="btn btn--sm btn--danger"
                                aria-label={`Remove ${cam.name}`}
                                onClick={() => {
                                  setModalError(null);
                                  setDeleteTarget(cam);
                                }}
                              >
                                <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                              </button>
                            </>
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
      </section>

      <div className="notice-banner" role="note">
        <span>
          RTSP credentials are redacted before API responses or logs and unsafe destinations (loopback, metadata, non-RTSP schemes) are blocked server-side. Configure polygon regions and privacy masks on the{' '}
          <Link to="/zones">Zones &amp; masks</Link> page.
        </span>
      </div>

      <Modal
        isOpen={modalOpen}
        title={editingCamera ? `Configure camera: ${editingCamera.name}` : 'Add camera'}
        size="md"
        onClose={() => setModalOpen(false)}
      >
        <form className="meter-list" onSubmit={(e) => void handleSaveCamera(e)}>
          {modalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{modalError}</span>
            </div>
          ) : null}

          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="cam-name" className="field__label">
                Camera name
              </label>
              <input
                id="cam-name"
                type="text"
                className="input"
                required
                maxLength={80}
                placeholder="e.g. CAM-02 Rear Loading"
                value={camName}
                onChange={(e) => setCamName(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="cam-type" className="field__label">
                Source type
              </label>
              <select
                id="cam-type"
                className="select"
                value={camType}
                onChange={(e) => {
                  setCamType(e.target.value as 'webcam' | 'rtsp');
                  setTestResult(null);
                }}
              >
                <option value="webcam">USB Webcam (index 0-15)</option>
                <option value="rtsp">Network RTSP / RTSPS</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor="cam-source" className="field__label">
              {camType === 'webcam' ? 'Device index (0-15)' : 'RTSP / RTSPS URL'}
            </label>
            <div className="toolbar-inline">
              <input
                id="cam-source"
                type="text"
                className="input"
                required
                placeholder={
                  camType === 'webcam' ? '0' : 'rtsp://user:pass@192.168.1.50:554/stream1'
                }
                value={camSource}
                onChange={(e) => {
                  setCamSource(e.target.value);
                  setTestResult(null);
                }}
              />
              <button
                type="button"
                className="btn"
                disabled={testing || !camSource.trim()}
                onClick={() => void handleTestConnection()}
              >
                <Wifi size={15} strokeWidth={1.6} aria-hidden="true" />
                {testing ? 'Testing' : 'Test connection'}
              </button>
            </div>
          </div>

          {testResult ? (
            <div
              className={
                testResult.reachable
                  ? 'notice-banner'
                  : 'notice-banner notice-banner--warning'
              }
              role="status"
            >
              <span>
                {testResult.message} ({testResult.latency_ms} ms)
              </span>
            </div>
          ) : null}

          <fieldset className="fieldset-clean">
            <legend className="field__label">Detection categories</legend>
            <div className="checkbox-grid">
              {DETECTION_CATEGORIES.map((cat) => (
                <label key={cat} className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={settings.detection_categories.includes(cat)}
                    onChange={() => toggleCategory(cat)}
                  />
                  <span>{cat}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <div className="form-grid form-grid--2">
            <div className="field">
              <label htmlFor="cam-person-conf" className="field__label">
                Person confidence (0.10-0.95)
              </label>
              <input
                id="cam-person-conf"
                type="number"
                step="0.05"
                min="0.10"
                max="0.95"
                className="input"
                value={settings.person_conf}
                onChange={(e) =>
                  setSettings((prev) => ({
                    ...prev,
                    person_conf: Number.parseFloat(e.target.value) || 0.25,
                  }))
                }
              />
            </div>

            <div className="field">
              <label htmlFor="cam-general-conf" className="field__label">
                General confidence (0.10-0.95)
              </label>
              <input
                id="cam-general-conf"
                type="number"
                step="0.05"
                min="0.10"
                max="0.95"
                className="input"
                value={settings.general_conf}
                onChange={(e) =>
                  setSettings((prev) => ({
                    ...prev,
                    general_conf: Number.parseFloat(e.target.value) || 0.35,
                  }))
                }
              />
            </div>

            <div className="field">
              <label htmlFor="cam-motion-sens" className="field__label">
                Motion sensitivity (0.10-1.00)
              </label>
              <input
                id="cam-motion-sens"
                type="number"
                step="0.05"
                min="0.10"
                max="1.00"
                className="input"
                value={settings.motion_sensitivity}
                onChange={(e) =>
                  setSettings((prev) => ({
                    ...prev,
                    motion_sensitivity: Number.parseFloat(e.target.value) || 0.5,
                  }))
                }
              />
            </div>

            <div className="field">
              <label htmlFor="cam-reconnect" className="field__label">
                Reconnect delay (seconds)
              </label>
              <input
                id="cam-reconnect"
                type="number"
                step="0.5"
                min="0.5"
                max="30"
                className="input"
                value={settings.reconnect_delay}
                onChange={(e) =>
                  setSettings((prev) => ({
                    ...prev,
                    reconnect_delay: Number.parseFloat(e.target.value) || 1.5,
                  }))
                }
              />
            </div>
          </div>

          <div className="form-grid form-grid--2">
            <div className="field">
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={settings.monitoring_schedule.enabled}
                  onChange={(e) =>
                    setSettings((prev) => ({
                      ...prev,
                      monitoring_schedule: {
                        ...prev.monitoring_schedule,
                        enabled: e.target.checked,
                      },
                    }))
                  }
                />
                <span>Enable monitoring schedule</span>
              </label>
              {settings.monitoring_schedule.enabled ? (
                <div className="form-grid form-grid--2">
                  <div className="field">
                    <label htmlFor="mon-start" className="field__label">Start</label>
                    <input
                      id="mon-start"
                      type="time"
                      className="input"
                      value={settings.monitoring_schedule.start}
                      onChange={(e) =>
                        setSettings((prev) => ({
                          ...prev,
                          monitoring_schedule: {
                            ...prev.monitoring_schedule,
                            start: e.target.value,
                          },
                        }))
                      }
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="mon-end" className="field__label">End</label>
                    <input
                      id="mon-end"
                      type="time"
                      className="input"
                      value={settings.monitoring_schedule.end}
                      onChange={(e) =>
                        setSettings((prev) => ({
                          ...prev,
                          monitoring_schedule: {
                            ...prev.monitoring_schedule,
                            end: e.target.value,
                          },
                        }))
                      }
                    />
                  </div>
                </div>
              ) : null}
            </div>

            <div className="field">
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={settings.recording_schedule.enabled}
                  onChange={(e) =>
                    setSettings((prev) => ({
                      ...prev,
                      recording_schedule: {
                        ...prev.recording_schedule,
                        enabled: e.target.checked,
                      },
                    }))
                  }
                />
                <span>Enable recording schedule</span>
              </label>
              {settings.recording_schedule.enabled ? (
                <div className="form-grid form-grid--2">
                  <div className="field">
                    <label htmlFor="rec-start" className="field__label">Start</label>
                    <input
                      id="rec-start"
                      type="time"
                      className="input"
                      value={settings.recording_schedule.start}
                      onChange={(e) =>
                        setSettings((prev) => ({
                          ...prev,
                          recording_schedule: {
                            ...prev.recording_schedule,
                            start: e.target.value,
                          },
                        }))
                      }
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="rec-end" className="field__label">End</label>
                    <input
                      id="rec-end"
                      type="time"
                      className="input"
                      value={settings.recording_schedule.end}
                      onChange={(e) =>
                        setSettings((prev) => ({
                          ...prev,
                          recording_schedule: {
                            ...prev.recording_schedule,
                            end: e.target.value,
                          },
                        }))
                      }
                    />
                  </div>
                </div>
              ) : null}
            </div>
          </div>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={camEnabled}
              onChange={(e) => setCamEnabled(e.target.checked)}
            />
            <span>Activate camera immediately after saving</span>
          </label>

          <div className="table-actions">
            <button type="button" className="btn" onClick={() => setModalOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn--primary" disabled={saving}>
              {saving ? 'Saving' : editingCamera ? 'Save configuration' : 'Add camera'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(deleteTarget)}
        title="Remove camera"
        size="sm"
        onClose={() => setDeleteTarget(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setDeleteTarget(null)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={deleting}
              onClick={() => void handleDeleteCamera()}
            >
              {deleting ? 'Removing' : 'Remove camera'}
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
            Remove <strong>{deleteTarget?.name}</strong> and its configured detection/privacy zones?
          </p>
        </div>
      </Modal>
    </>
  );
}
