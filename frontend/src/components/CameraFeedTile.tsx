import { useEffect, useRef, useState } from 'react';
import { Maximize2, Power, RefreshCw, VideoOff } from 'lucide-react';
import { cameraStreamUrl } from '../api/client';
import type { CameraItem } from '../types/api';
import { HairlineMark } from './HairlineMark';
import { StatusChip, cameraStatusLabel, cameraStatusTone } from './StatusChip';

interface CameraFeedTileProps {
  camera: CameraItem;
  busy?: boolean;
  paused?: boolean;
  embedded?: boolean;
  onToggleEnabled?: (camera: CameraItem) => void;
  onExpand?: (camera: CameraItem) => void;
  hideExpand?: boolean;
}

export function CameraFeedTile({
  camera,
  busy = false,
  paused = false,
  embedded = false,
  onToggleEnabled,
  onExpand,
  hideExpand = false,
}: CameraFeedTileProps) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [streamError, setStreamError] = useState(false);
  const [frameLoaded, setFrameLoaded] = useState(false);
  const [retryKey, setRetryKey] = useState(0);

  const isLiveOnline = camera.enabled && camera.status === 'online';
  const isDeactivated = !camera.enabled || camera.status === 'deactivated';
  const streamSrc =
    isLiveOnline && !paused && !streamError ? cameraStreamUrl(camera.name, retryKey) : '';

  useEffect(() => {
    setStreamError(false);
    setFrameLoaded(false);
  }, [camera.enabled, camera.status, camera.name, paused]);

  // Explicitly abort open MJPEG image requests when unmounting, pausing, or deactivating
  useEffect(() => {
    const img = imgRef.current;
    return () => {
      if (img) {
        img.removeAttribute('src');
      }
    };
  }, [streamSrc]);

  const statusText = cameraStatusLabel(camera.status, camera.enabled);
  const tone = cameraStatusTone(camera.status, camera.enabled);

  return (
    <article
      className={embedded ? 'camera-card camera-card--embedded' : 'camera-card'}
      aria-label={`Camera ${camera.name}`}
    >
      <div className="camera-card__head">
        <span className="camera-card__name" title={camera.name}>
          {camera.name}
        </span>
        <div className="table-actions">
          <StatusChip tone={tone} label={statusText} liveDot={camera.status === 'online'} />
          {!hideExpand && onExpand ? (
            <button
              type="button"
              className="btn btn--ghost btn--icon"
              onClick={() => onExpand(camera)}
              aria-label={`Inspect ${camera.name} in fullscreen`}
            >
              <Maximize2 size={16} strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      <div className="camera-stage">
        {isDeactivated ? (
          <div className="camera-stage__empty">
            <HairlineMark />
            <p className="state-box__title">Camera deactivated</p>
            <p className="state-box__desc">
              Capture and inference are paused in the backend for this feed.
            </p>
          </div>
        ) : !isLiveOnline ? (
          <div className="camera-stage__empty">
            <HairlineMark />
            <p className="state-box__title">
              {camera.status === 'connecting' || camera.status === 'reconnecting'
                ? 'Awaiting camera frames'
                : 'Camera offline'}
            </p>
            <p className="state-box__desc">
              {camera.last_error ||
                'No active capture frames from the AI engine. Attach a camera source or launch Sentinel AI with capture enabled.'}
            </p>
          </div>
        ) : paused ? (
          <div className="camera-stage__empty">
            <p className="state-box__title">Open in expanded view</p>
            <p className="state-box__desc">
              Background grid stream paused to preserve connection budget.
            </p>
          </div>
        ) : streamError ? (
          <div className="camera-stage__empty">
            <VideoOff size={24} strokeWidth={1.6} aria-hidden="true" />
            <p className="state-box__title">Live stream unavailable</p>
            <p className="state-box__desc">
              {camera.last_error ||
                'Stream connection interrupted. Retry to reconnect to the authenticated feed.'}
            </p>
            <button
              type="button"
              className="btn btn--sm"
              onClick={() => {
                setStreamError(false);
                setFrameLoaded(false);
                setRetryKey((k) => k + 1);
              }}
            >
              <RefreshCw size={14} strokeWidth={1.6} aria-hidden="true" />
              Retry feed
            </button>
          </div>
        ) : (
          <>
            {!frameLoaded ? (
              <div className="camera-stage__empty">
                <p className="state-box__title">Connecting to live stream</p>
              </div>
            ) : null}
            <img
              ref={imgRef}
              className={
                frameLoaded
                  ? 'camera-stage__img'
                  : 'camera-stage__img camera-stage__img--loading'
              }
              src={streamSrc}
              alt={`Live surveillance feed from ${camera.name}`}
              onLoad={() => setFrameLoaded(true)}
              onError={() => setStreamError(true)}
            />
          </>
        )}
      </div>

      <div className="camera-telemetry">
        <div className="camera-telemetry__metrics">
          <span>
            Capture
            <span className="camera-telemetry__value">{Number(camera.fps || 0).toFixed(1)} fps</span>
          </span>
          <span>
            AI inference
            <span className="camera-telemetry__value">
              {Number(camera.ai_fps || 0).toFixed(2)} fps
            </span>
          </span>
          {camera.recording ? <StatusChip tone="danger" label="Recording" liveDot /> : null}
        </div>

        {onToggleEnabled ? (
          <button
            type="button"
            className={camera.enabled ? 'btn btn--sm' : 'btn btn--sm btn--primary'}
            disabled={busy}
            aria-label={`${camera.enabled ? 'Deactivate' : 'Activate'} ${camera.name}`}
            onClick={() => onToggleEnabled(camera)}
          >
            <Power size={14} strokeWidth={1.6} aria-hidden="true" />
            {busy ? 'Updating' : camera.enabled ? 'Deactivate' : 'Activate'}
          </button>
        ) : null}
      </div>
    </article>
  );
}
