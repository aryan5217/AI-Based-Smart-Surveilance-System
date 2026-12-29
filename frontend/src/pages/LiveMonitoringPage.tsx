import { useCallback, useEffect, useState } from 'react';
import { Grid2x2, RefreshCw, Square } from 'lucide-react';
import { api } from '../api/client';
import { CameraFeedTile } from '../components/CameraFeedTile';
import { Modal } from '../components/Modal';
import { useAuth } from '../context/AuthContext';
import { useEvents } from '../context/EventsContext';
import type { CameraItem } from '../types/api';

export function LiveMonitoringPage() {
  const { canOperate } = useAuth();
  const { cameraOverrides, clearCameraOverrides } = useEvents();
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [layout, setLayout] = useState<'grid' | 'single'>('grid');
  const [busyCamera, setBusyCamera] = useState<string | null>(null);
  const [expandedCameraName, setExpandedCameraName] = useState<string | null>(null);

  const loadCameras = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const res = await api.getCameras(signal);
      setCameras(res.cameras);
      clearCameraOverrides();
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Unable to fetch cameras');
    } finally {
      setLoading(false);
    }
  }, [clearCameraOverrides]);

  useEffect(() => {
    const controller = new AbortController();
    void loadCameras(controller.signal);
    return () => controller.abort();
  }, [loadCameras]);

  const mergedCameras = cameras.map((cam) => {
    const override = cameraOverrides[cam.name];
    return override ? { ...cam, ...override } : cam;
  });

  const expandedCamera =
    expandedCameraName ? mergedCameras.find((c) => c.name === expandedCameraName) ?? null : null;

  const handleToggleEnabled = async (camera: CameraItem) => {
    setBusyCamera(camera.name);
    setError(null);
    try {
      await api.setCameraEnabled(camera.name, !camera.enabled);
      await loadCameras();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update camera activation');
    } finally {
      setBusyCamera(null);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Live camera monitoring</h1>
          <p className="page-header__subtitle">
            Authenticated MJPEG streams with backend activation and separate capture vs AI rates
          </p>
        </div>

        <div className="page-header__actions">
          <button
            type="button"
            className={layout === 'single' ? 'btn btn--primary' : 'btn'}
            onClick={() => setLayout('single')}
            aria-pressed={layout === 'single'}
          >
            <Square size={15} strokeWidth={1.6} aria-hidden="true" />
            1x1
          </button>
          <button
            type="button"
            className={layout === 'grid' ? 'btn btn--primary' : 'btn'}
            onClick={() => setLayout('grid')}
            aria-pressed={layout === 'grid'}
          >
            <Grid2x2 size={15} strokeWidth={1.6} aria-hidden="true" />
            2x2
          </button>
          <button type="button" className="btn" onClick={() => void loadCameras()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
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

      {loading ? (
        <div className="camera-grid">
          <div className="panel skeleton-stack">
            <div className="skeleton skeleton--tall" />
            <div className="skeleton" />
          </div>
        </div>
      ) : mergedCameras.length === 0 ? (
        <section className="panel">
          <div className="state-box">
            <p className="state-box__title">No cameras available</p>
            <p className="state-box__desc">
              Configure camera sources in the backend environment and restart Sentinel AI.
            </p>
          </div>
        </section>
      ) : (
        <div
          className={
            layout === 'single' || mergedCameras.length === 1
              ? 'camera-grid camera-grid--single'
              : 'camera-grid'
          }
        >
          {mergedCameras.map((camera) => (
            <CameraFeedTile
              key={camera.name}
              camera={camera}
              busy={busyCamera === camera.name}
              paused={expandedCameraName === camera.name}
              onToggleEnabled={canOperate ? (cam) => void handleToggleEnabled(cam) : undefined}
              onExpand={(cam) => setExpandedCameraName(cam.name)}
            />
          ))}
        </div>
      )}

      <Modal
        isOpen={Boolean(expandedCamera)}
        title={expandedCamera ? `${expandedCamera.name} live view` : 'Camera view'}
        size="wide"
        onClose={() => setExpandedCameraName(null)}
      >
        {expandedCamera ? (
          <CameraFeedTile
            camera={expandedCamera}
            busy={busyCamera === expandedCamera.name}
            embedded
            onToggleEnabled={canOperate ? (cam) => void handleToggleEnabled(cam) : undefined}
            hideExpand
          />
        ) : null}
      </Modal>
    </>
  );
}
