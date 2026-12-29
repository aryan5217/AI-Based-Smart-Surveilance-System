import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Power, RefreshCw, Video } from 'lucide-react';
import { api } from '../api/client';
import { StatusChip, cameraStatusLabel, cameraStatusTone } from '../components/StatusChip';
import { useEvents } from '../context/EventsContext';
import type { CameraItem } from '../types/api';

export function CamerasPage() {
  const { cameraOverrides, clearCameraOverrides } = useEvents();
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);

  const loadCameras = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const res = await api.getCameras(signal);
      setCameras(res.cameras);
      clearCameraOverrides();
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Unable to load camera inventory');
    } finally {
      setLoading(false);
    }
  }, [clearCameraOverrides]);

  useEffect(() => {
    const controller = new AbortController();
    void loadCameras(controller.signal);
    return () => controller.abort();
  }, [loadCameras]);

  const merged = cameras.map((cam) => {
    const override = cameraOverrides[cam.name];
    return override ? { ...cam, ...override } : cam;
  });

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

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Camera management</h1>
          <p className="page-header__subtitle">
            Backend-persisted camera inventory, connection telemetry, and activation controls
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadCameras()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
          <Link to="/live" className="btn btn--primary">
            <Video size={15} strokeWidth={1.6} aria-hidden="true" />
            Live grid
          </Link>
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
            <p className="state-box__title">No cameras found</p>
            <p className="state-box__desc">
              Camera definitions are loaded from{' '}
              <code className="inline-code">CAMERA_SOURCES</code> in the server environment.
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
                  <th scope="col">Last error</th>
                  <th scope="col" className="num">Control</th>
                </tr>
              </thead>
              <tbody>
                {merged.map((cam) => (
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
                    <td className="panel__meta">{cam.last_error || 'None'}</td>
                    <td>
                      <div className="table-actions">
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
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <div className="notice-banner" role="note">
        <span>
          RTSP credentials are automatically redacted before persistence. Per-camera ROI zones, privacy masks, and detection schedules are scheduled for Phase 4.
        </span>
      </div>
    </>
  );
}
