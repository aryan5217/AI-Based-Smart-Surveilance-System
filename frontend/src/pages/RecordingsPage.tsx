import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { HardDrive, Play, RefreshCw, Trash2 } from 'lucide-react';
import { api, footageMjpegUrl, footageVideoUrl } from '../api/client';
import { MeterBar } from '../components/MeterBar';
import { Modal } from '../components/Modal';
import { useAuth } from '../context/AuthContext';
import type { CameraItem, FootageItem, StorageUsage } from '../types/api';

const PAGE_SIZE = 20;
const CLIP_POSTER =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 9'%3E%3Crect width='16' height='9' fill='%2316191e'/%3E%3C/svg%3E";

export function RecordingsPage() {
  const { isAdmin } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const search = searchParams.get('search') ?? '';
  const camera = searchParams.get('camera') ?? '';
  const trigger = searchParams.get('trigger') ?? '';
  const offset = Math.max(0, Number.parseInt(searchParams.get('offset') ?? '0', 10) || 0);

  const [searchDraft, setSearchDraft] = useState(search);
  const [clips, setClips] = useState<FootageItem[]>([]);
  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [storage, setStorage] = useState<StorageUsage | null>(null);
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sweeping, setSweeping] = useState(false);

  const [playingClip, setPlayingClip] = useState<FootageItem | null>(null);
  const [playbackMode, setPlaybackMode] = useState<'video' | 'mjpeg'>('video');
  const mjpegImgRef = useRef<HTMLImageElement | null>(null);

  const [deleteTarget, setDeleteTarget] = useState<FootageItem | null>(null);
  const [deleteModalError, setDeleteModalError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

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

  const loadFootage = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const res = await api.getFootage(
          {
            limit: PAGE_SIZE,
            offset,
            camera: camera || undefined,
            trigger: trigger || undefined,
            search: search || undefined,
          },
          signal,
        );
        setClips(res.footage);
        setTotal(res.total);
        setHasMore(res.has_more);
        setStorage(res.storage);
      } catch (err) {
        if ((err as Error).name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load recordings');
      } finally {
        setLoading(false);
      }
    },
    [offset, camera, trigger, search],
  );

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

  useEffect(() => {
    const controller = new AbortController();
    void loadFootage(controller.signal);
    return () => controller.abort();
  }, [loadFootage]);

  useEffect(() => {
    const controller = new AbortController();
    void api
      .getCameras(controller.signal)
      .then((res) => setCameras(res.cameras))
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // Ensure MJPEG fallback stream closes immediately when player closes or switches mode
  useEffect(() => {
    const img = mjpegImgRef.current;
    return () => {
      if (img) {
        img.removeAttribute('src');
      }
    };
  }, [playingClip, playbackMode]);

  const handleRetentionSweep = async () => {
    setSweeping(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.runRetentionSweep();
      setStorage(res.storage);
      setNotice(
        `Retention sweep completed: removed ${res.deleted_footage} clips and ${res.deleted_snapshots} snapshots (${(res.freed_bytes / (1024 * 1024)).toFixed(2)} MB freed).`,
      );
      await loadFootage();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Retention sweep failed');
    } finally {
      setSweeping(false);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setDeleteModalError(null);
    try {
      await api.deleteFootage(deleteTarget.id);
      setDeleteTarget(null);
      await loadFootage();
    } catch (err) {
      setDeleteModalError(err instanceof Error ? err.message : 'Failed to delete recording');
    } finally {
      setDeleting(false);
    }
  };

  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = offset + clips.length;

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Recording library</h1>
          <p className="page-header__subtitle">
            Range-streamed MP4 clips, MJPEG fallback playback, and disk retention quota controls
          </p>
        </div>
        <div className="page-header__actions">
          {isAdmin ? (
            <button
              type="button"
              className="btn"
              disabled={sweeping}
              onClick={() => void handleRetentionSweep()}
            >
              <HardDrive size={15} strokeWidth={1.6} aria-hidden="true" />
              {sweeping ? 'Running sweep' : 'Run retention sweep'}
            </button>
          ) : null}
          <button type="button" className="btn" onClick={() => void loadFootage()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadFootage()}>
            Retry
          </button>
        </div>
      ) : null}

      {notice ? (
        <div className="notice-banner" role="status">
          <span>{notice}</span>
        </div>
      ) : null}

      {storage ? (
        <section className="panel panel--padded" aria-label="Storage quota status">
          <div className="two-col-grid">
            <MeterBar
              label={`Footage quota (${storage.retention_days} day retention)`}
              valueLabel={`${storage.footage_mb.toFixed(1)} MB / ${storage.quota_gb} GB (${storage.footage_files} clips)`}
              percent={storage.quota_used_pct}
            />
            <MeterBar
              label="Host disk volume"
              valueLabel={`${storage.disk_used_gb.toFixed(1)} / ${storage.disk_total_gb.toFixed(1)} GB (${storage.disk_free_gb.toFixed(1)} GB free)`}
              percent={storage.disk_used_pct}
            />
          </div>
        </section>
      ) : null}

      <section className="panel" aria-label="Recordings filter and table">
        <div className="filter-bar">
          <div className="field filter-bar__search">
            <label htmlFor="rec-search" className="field__label">
              Search
            </label>
            <input
              id="rec-search"
              type="search"
              className="input"
              placeholder="Camera or trigger"
              value={searchDraft}
              onChange={(e) => setSearchDraft(e.target.value)}
            />
          </div>

          <div className="field filter-bar__item">
            <label htmlFor="rec-camera" className="field__label">
              Camera
            </label>
            <select
              id="rec-camera"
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
            <label htmlFor="rec-trigger" className="field__label">
              Trigger
            </label>
            <input
              id="rec-trigger"
              type="text"
              className="input"
              placeholder="continuous, knife"
              value={trigger}
              onChange={(e) => updateParam('trigger', e.target.value)}
            />
          </div>
        </div>

        {loading ? (
          <div className="skeleton-stack">
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : clips.length === 0 ? (
          <div className="state-box">
            <p className="state-box__title">No recordings indexed</p>
            <p className="state-box__desc">
              Event-triggered and continuous video segments written by the recorder appear here once finalized.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Clip</th>
                  <th scope="col">Camera</th>
                  <th scope="col">Trigger</th>
                  <th scope="col">Started</th>
                  <th scope="col">Ended</th>
                  <th scope="col" className="num">Size</th>
                  <th scope="col" className="num">Actions</th>
                </tr>
              </thead>
              <tbody>
                {clips.map((clip) => (
                  <tr key={clip.id}>
                    <td className="mono">{clip.filename}</td>
                    <td>{clip.camera_name || 'Unknown'}</td>
                    <td>{clip.trigger || 'auto'}</td>
                    <td className="mono">{clip.started_at || '-'}</td>
                    <td className="mono">{clip.ended_at || '-'}</td>
                    <td className="num">{clip.size_kb} KB</td>
                    <td>
                      <div className="table-actions">
                        <button
                          type="button"
                          className="btn btn--sm btn--primary"
                          aria-label={`Play recording ${clip.filename}`}
                          onClick={() => {
                            setPlaybackMode('video');
                            setPlayingClip(clip);
                          }}
                        >
                          <Play size={14} strokeWidth={1.6} aria-hidden="true" />
                          Play
                        </button>
                        {isAdmin ? (
                          <button
                            type="button"
                            className="btn btn--sm btn--danger"
                            onClick={() => {
                              setDeleteModalError(null);
                              setDeleteTarget(clip);
                            }}
                            aria-label={`Delete recording ${clip.filename}`}
                          >
                            <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                            Delete
                          </button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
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
        isOpen={Boolean(playingClip)}
        title={playingClip ? `Playback: ${playingClip.filename}` : 'Video playback'}
        size="wide"
        onClose={() => setPlayingClip(null)}
        footer={
          playingClip ? (
            <>
              <button
                type="button"
                className="btn"
                onClick={() =>
                  setPlaybackMode((prev) => (prev === 'video' ? 'mjpeg' : 'video'))
                }
              >
                {playbackMode === 'video' ? 'Use MJPEG fallback' : 'Use native video'}
              </button>
              <button type="button" className="btn btn--primary" onClick={() => setPlayingClip(null)}>
                Close
              </button>
            </>
          ) : null
        }
      >
        {playingClip ? (
          <>
            <div className="media-frame">
              {playbackMode === 'video' ? (
                <video
                  controls
                  preload="metadata"
                  poster={CLIP_POSTER}
                  src={footageVideoUrl(playingClip.id)}
                  onError={() => setPlaybackMode('mjpeg')}
                >
                  <track kind="captions" />
                </video>
              ) : (
                <img
                  ref={mjpegImgRef}
                  src={footageMjpegUrl(playingClip.id)}
                  alt={`MJPEG playback for ${playingClip.filename}`}
                />
              )}
            </div>
            <dl className="kv-list">
              <div className="kv-item">
                <dt>Camera</dt>
                <dd>{playingClip.camera_name || 'Unknown'}</dd>
              </div>
              <div className="kv-item">
                <dt>Trigger</dt>
                <dd>{playingClip.trigger || 'auto'}</dd>
              </div>
              <div className="kv-item">
                <dt>Started</dt>
                <dd className="mono">{playingClip.started_at || '-'}</dd>
              </div>
              <div className="kv-item">
                <dt>File size</dt>
                <dd className="mono">{playingClip.size_kb} KB</dd>
              </div>
            </dl>
          </>
        ) : null}
      </Modal>

      <Modal
        isOpen={Boolean(deleteTarget)}
        title="Delete recording"
        size="sm"
        onClose={() => {
          setDeleteModalError(null);
          setDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setDeleteModalError(null);
                setDeleteTarget(null);
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={deleting}
              onClick={() => void handleDelete()}
            >
              {deleting ? 'Deleting' : 'Delete clip'}
            </button>
          </>
        }
      >
        <div className="meter-list">
          {deleteModalError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{deleteModalError}</span>
            </div>
          ) : null}
          <p>
            Permanently remove <strong className="mono">{deleteTarget?.filename}</strong> from disk and the footage index?
          </p>
        </div>
      </Modal>
    </>
  );
}
