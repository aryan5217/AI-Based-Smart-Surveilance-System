import { useCallback, useEffect, useRef, useState } from 'react';
import { Eye, EyeOff, Plus, RefreshCw, RotateCcw, Trash2 } from 'lucide-react';
import { api, cameraStreamUrl } from '../api/client';
import { Modal } from '../components/Modal';
import { StatusChip } from '../components/StatusChip';
import { useAuth } from '../context/AuthContext';
import type { CameraItem, ZoneItem, ZoneType } from '../types/api';

const VIEW_W = 1600;
const VIEW_H = 900;

const ZONE_PRESETS: Record<string, { label: string; type: ZoneType; points: [number, number][] }> = {
  center_roi: {
    label: 'Center ROI',
    type: 'roi',
    points: [
      [0.2, 0.2],
      [0.8, 0.2],
      [0.8, 0.85],
      [0.2, 0.85],
    ],
  },
  restricted_entry: {
    label: 'Restricted entry',
    type: 'restricted',
    points: [
      [0.55, 0.18],
      [0.92, 0.18],
      [0.92, 0.9],
      [0.55, 0.9],
    ],
  },
  top_privacy: {
    label: 'Upper privacy mask',
    type: 'privacy_mask',
    points: [
      [0.05, 0.05],
      [0.45, 0.05],
      [0.45, 0.35],
      [0.05, 0.35],
    ],
  },
};

function zoneTypeLabel(type: ZoneType): string {
  if (type === 'privacy_mask') return 'Privacy mask';
  if (type === 'restricted') return 'Restricted zone';
  return 'Region of interest';
}

function zoneTypePrefix(type: ZoneType): string {
  if (type === 'privacy_mask') return '[Mask]';
  if (type === 'restricted') return '[Restricted]';
  return '[ROI]';
}

function zoneTypeTone(type: ZoneType): 'info' | 'danger' | 'warning' {
  if (type === 'privacy_mask') return 'warning';
  if (type === 'restricted') return 'danger';
  return 'info';
}

function pointsToSvgCoords(points: [number, number][]): string {
  return points.map(([x, y]) => `${Math.round(x * VIEW_W)},${Math.round(y * VIEW_H)}`).join(' ');
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

export function ZonesPage() {
  const { isAdmin } = useAuth();
  const [cameras, setCameras] = useState<CameraItem[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<string>('');
  const [zones, setZones] = useState<ZoneItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [liveAnnouncement, setLiveAnnouncement] = useState('');
  const [showLiveBackdrop, setShowLiveBackdrop] = useState(false);

  const [zoneName, setZoneName] = useState('');
  const [zoneType, setZoneType] = useState<ZoneType>('roi');
  const [draftPoints, setDraftPoints] = useState<[number, number][]>([]);
  const [coordX, setCoordX] = useState('50');
  const [coordY, setCoordY] = useState('50');
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ZoneItem | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const selectedCameraRef = useRef(selectedCamera);
  selectedCameraRef.current = selectedCamera;

  const loadCameras = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const camRes = await api.getCameras(signal);
      setCameras(camRes.cameras);
      setSelectedCamera((prev) => {
        if (prev && camRes.cameras.some((c) => c.name === prev)) return prev;
        return camRes.cameras[0]?.name || '';
      });
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err instanceof Error ? err.message : 'Unable to load cameras');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  const loadZonesForCamera = useCallback(async (camName: string, signal?: AbortSignal) => {
    if (!camName) {
      setZones([]);
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const zRes = await api.getZones(camName, signal);
      if (!signal?.aborted) {
        setZones(zRes.zones);
      }
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err instanceof Error ? err.message : 'Unable to load zones');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadCameras(controller.signal);
    return () => controller.abort();
  }, [loadCameras]);

  useEffect(() => {
    if (!selectedCamera) return;
    const controller = new AbortController();
    void loadZonesForCamera(selectedCamera, controller.signal);
    return () => controller.abort();
  }, [selectedCamera, loadZonesForCamera]);

  const handleCameraSelect = (nextCam: string) => {
    setSelectedCamera(nextCam);
    setDraftPoints([]);
    setNotice(null);
    setError(null);
  };

  const addNormalizedPoint = (nx: number, ny: number) => {
    if (!isAdmin || draftPoints.length >= 24) return;
    const cx = Number(Math.max(0, Math.min(1, nx)).toFixed(4));
    const cy = Number(Math.max(0, Math.min(1, ny)).toFixed(4));
    setDraftPoints((prev) => {
      const next = [...prev, [cx, cy] as [number, number]];
      setLiveAnnouncement(
        `Added vertex ${next.length} at ${Math.round(cx * 100)}%, ${Math.round(cy * 100)}%.`,
      );
      return next;
    });
  };

  const handleCanvasClick = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!isAdmin || draftPoints.length >= 24) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    addNormalizedPoint(
      (event.clientX - rect.left) / rect.width,
      (event.clientY - rect.top) / rect.height,
    );
  };

  const handleAddKeyboardPoint = () => {
    const xPct = Number.parseFloat(coordX);
    const yPct = Number.parseFloat(coordY);
    if (!Number.isFinite(xPct) || !Number.isFinite(yPct)) return;
    addNormalizedPoint(xPct / 100, yPct / 100);
  };

  const applyPreset = (key: string) => {
    const preset = ZONE_PRESETS[key];
    if (!preset) return;
    setZoneType(preset.type);
    if (!zoneName.trim()) {
      setZoneName(preset.label);
    }
    setDraftPoints(preset.points);
    setLiveAnnouncement(`Applied ${preset.label} preset with ${preset.points.length} vertices.`);
  };

  const handleSaveZone = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const targetCam = selectedCamera;
    if (!isAdmin || !targetCam || draftPoints.length < 3) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      await api.createZone({
        camera_name: targetCam,
        name: zoneName.trim(),
        zone_type: zoneType,
        points: draftPoints,
        enabled: true,
      });
      setZoneName('');
      setDraftPoints([]);
      setNotice('Zone saved and applied to camera pipeline.');
      if (selectedCameraRef.current === targetCam) {
        await loadZonesForCamera(targetCam);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save zone');
    } finally {
      setSaving(false);
    }
  };

  const handleToggleZone = async (zone: ZoneItem) => {
    setBusyId(zone.id);
    setError(null);
    try {
      const res = await api.updateZone(zone.id, { enabled: !zone.enabled });
      setZones((prev) => prev.map((z) => (z.id === zone.id ? res.zone : z)));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to toggle zone');
    } finally {
      setBusyId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setBusyId(deleteTarget.id);
    setModalError(null);
    try {
      await api.deleteZone(deleteTarget.id);
      setZones((prev) => prev.filter((z) => z.id !== deleteTarget.id));
      setNotice(`Removed zone "${deleteTarget.name}".`);
      setDeleteTarget(null);
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Unable to delete zone');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Detection zones and privacy masks</h1>
          <p className="page-header__subtitle">
            Normalized polygon regions for ROI filtering, restricted-zone escalation, and pre-stream privacy masking
          </p>
        </div>
        <div className="page-header__actions">
          <button
            type="button"
            className="btn"
            aria-pressed={showLiveBackdrop}
            onClick={() => setShowLiveBackdrop((prev) => !prev)}
            disabled={!selectedCamera}
          >
            {showLiveBackdrop ? (
              <EyeOff size={15} strokeWidth={1.6} aria-hidden="true" />
            ) : (
              <Eye size={15} strokeWidth={1.6} aria-hidden="true" />
            )}
            {showLiveBackdrop ? 'Hide live backdrop' : 'Show live backdrop'}
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => void loadZonesForCamera(selectedCamera)}
          >
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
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

      <span className="visually-hidden" role="status" aria-live="polite">
        {liveAnnouncement}
      </span>

      <div className="two-col-grid">
        <section className="panel" aria-labelledby="zone-canvas-heading">
          <div className="panel__header">
            <h2 id="zone-canvas-heading" className="panel__title">
              Visual zone editor
            </h2>
            <div className="field">
              <label htmlFor="zone-camera-select" className="visually-hidden">
                Select camera
              </label>
              <select
                id="zone-camera-select"
                className="select"
                value={selectedCamera}
                onChange={(e) => handleCameraSelect(e.target.value)}
                disabled={cameras.length === 0}
              >
                {cameras.length === 0 ? (
                  <option value="">No cameras available</option>
                ) : (
                  cameras.map((cam) => (
                    <option key={cam.name} value={cam.name}>
                      {cam.name}
                    </option>
                  ))
                )}
              </select>
            </div>
          </div>

          <div className="panel__body meter-list">
            <div className="zone-stage">
              {showLiveBackdrop && selectedCamera ? (
                <img
                  src={cameraStreamUrl(selectedCamera)}
                  alt={`${selectedCamera} live feed backdrop`}
                  className="zone-stage__img"
                  onError={() => setShowLiveBackdrop(false)}
                />
              ) : null}
              <svg
                viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
                className={`zone-stage__svg${isAdmin ? '' : ' zone-stage__svg--readonly'}`}
                role="img"
                aria-label={
                  isAdmin
                    ? 'Normalized 16 by 9 polygon canvas. Click to place vertices, or use the keyboard coordinate inputs and presets below.'
                    : 'Read-only preview of configured camera detection zones and privacy masks.'
                }
                onClick={isAdmin ? handleCanvasClick : undefined}
              >
                {[0.25, 0.5, 0.75].map((pos) => (
                  <g key={pos}>
                    <line
                      x1={pos * VIEW_W}
                      y1={0}
                      x2={pos * VIEW_W}
                      y2={VIEW_H}
                      className="zone-stage__grid"
                    />
                    <line
                      x1={0}
                      y1={pos * VIEW_H}
                      x2={VIEW_W}
                      y2={pos * VIEW_H}
                      className="zone-stage__grid"
                    />
                  </g>
                ))}

                {zones.map((zone) => {
                  const typeCls =
                    zone.zone_type === 'privacy_mask'
                      ? 'zone-poly--privacy'
                      : zone.zone_type === 'restricted'
                        ? 'zone-poly--restricted'
                        : 'zone-poly--roi';
                  const disabledCls = zone.enabled ? '' : ' zone-poly--disabled';
                  return (
                    <g key={zone.id}>
                      <polygon
                        points={pointsToSvgCoords(zone.points)}
                        className={`zone-poly ${typeCls}${disabledCls}`}
                      />
                      {zone.points[0] ? (
                        <text
                          x={Math.min(VIEW_W - 260, Math.round(zone.points[0][0] * VIEW_W) + 12)}
                          y={Math.max(36, Math.round(zone.points[0][1] * VIEW_H) + 32)}
                          className="zone-label-text"
                        >
                          {zoneTypePrefix(zone.zone_type)} {zone.name}
                        </text>
                      ) : null}
                    </g>
                  );
                })}

                {draftPoints.length > 0 ? (
                  <g>
                    {draftPoints.length >= 3 ? (
                      <polygon points={pointsToSvgCoords(draftPoints)} className="zone-draft" />
                    ) : (
                      <polyline points={pointsToSvgCoords(draftPoints)} className="zone-draft" />
                    )}
                    {draftPoints.map(([px, py], idx) => (
                      <circle
                        key={`${px}-${py}-${idx}`}
                        cx={Math.round(px * VIEW_W)}
                        cy={Math.round(py * VIEW_H)}
                        r={10}
                        className="zone-vertex"
                      />
                    ))}
                  </g>
                ) : null}
              </svg>
            </div>

            {isAdmin ? (
              <form className="meter-list" onSubmit={(e) => void handleSaveZone(e)}>
                <div className="form-grid form-grid--2">
                  <div className="field">
                    <label htmlFor="zone-name-input" className="field__label">
                      Zone name
                    </label>
                    <input
                      id="zone-name-input"
                      type="text"
                      className="input"
                      required
                      maxLength={64}
                      placeholder="e.g. Server Rack Door"
                      value={zoneName}
                      onChange={(e) => setZoneName(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="zone-type-select" className="field__label">
                      Zone type
                    </label>
                    <select
                      id="zone-type-select"
                      className="select"
                      value={zoneType}
                      onChange={(e) => setZoneType(e.target.value as ZoneType)}
                    >
                      <option value="roi">Region of interest (ROI)</option>
                      <option value="restricted">Restricted zone (escalates to HIGH)</option>
                      <option value="privacy_mask">Privacy mask (obscured before output)</option>
                    </select>
                  </div>
                </div>

                {zoneType === 'privacy_mask' ? (
                  <div className="notice-banner" role="note">
                    <span>
                      New privacy masks apply immediately to new frames, recordings, and snapshots
                      going forward; they do not retroactively redact previously recorded footage or
                      stored snapshots.
                    </span>
                  </div>
                ) : null}

                <div className="toolbar-inline">
                  <label htmlFor="vertex-x" className="field__label">
                    X (%)
                  </label>
                  <input
                    id="vertex-x"
                    type="number"
                    min="0"
                    max="100"
                    className="input"
                    value={coordX}
                    onChange={(e) => setCoordX(e.target.value)}
                  />
                  <label htmlFor="vertex-y" className="field__label">
                    Y (%)
                  </label>
                  <input
                    id="vertex-y"
                    type="number"
                    min="0"
                    max="100"
                    className="input"
                    value={coordY}
                    onChange={(e) => setCoordY(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn btn--sm"
                    disabled={draftPoints.length >= 24}
                    onClick={handleAddKeyboardPoint}
                  >
                    Add vertex
                  </button>
                </div>

                <div className="toolbar-inline">
                  <span className="panel__meta mono">{draftPoints.length} vertices placed</span>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => applyPreset('center_roi')}
                  >
                    Preset: Center ROI
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => applyPreset('restricted_entry')}
                  >
                    Preset: Restricted
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => applyPreset('top_privacy')}
                  >
                    Preset: Privacy mask
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    disabled={draftPoints.length === 0}
                    onClick={() => {
                      setDraftPoints((prev) => prev.slice(0, -1));
                      setLiveAnnouncement('Removed last draft vertex.');
                    }}
                  >
                    <RotateCcw size={14} strokeWidth={1.6} aria-hidden="true" />
                    Undo point
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    disabled={draftPoints.length === 0}
                    onClick={() => {
                      setDraftPoints([]);
                      setLiveAnnouncement('Cleared draft polygon.');
                    }}
                  >
                    Clear draft
                  </button>
                  <button
                    type="submit"
                    className="btn btn--sm btn--primary"
                    disabled={saving || !selectedCamera || draftPoints.length < 3 || !zoneName.trim()}
                  >
                    <Plus size={14} strokeWidth={1.6} aria-hidden="true" />
                    {saving ? 'Saving' : 'Save zone'}
                  </button>
                </div>
              </form>
            ) : (
              <div className="notice-banner" role="note">
                <span>
                  Read-only zone view. Administrator permissions are required to create, modify, or delete camera zones.
                </span>
              </div>
            )}
          </div>
        </section>

        <section className="panel" aria-labelledby="zone-list-heading">
          <div className="panel__header">
            <h2 id="zone-list-heading" className="panel__title">
              Configured zones
            </h2>
            <span className="panel__meta mono">{zones.length} active or saved</span>
          </div>

          {loading ? (
            <div className="skeleton-stack" role="status" aria-busy="true">
              <span className="visually-hidden">Loading configured zones</span>
              <div className="skeleton" />
              <div className="skeleton" />
            </div>
          ) : zones.length === 0 ? (
            <div className="state-box">
              <p className="state-box__title">No zones configured for this camera</p>
              <p className="state-box__desc">
                Click at least 3 points on the canvas, enter coordinates, or choose a preset to define an ROI, restricted area, or privacy mask.
              </p>
            </div>
          ) : (
            <div className="table-wrap">
              <table className="data-table" aria-labelledby="zone-list-heading">
                <thead>
                  <tr>
                    <th scope="col">Zone</th>
                    <th scope="col">Type</th>
                    <th scope="col">State</th>
                    {isAdmin ? <th scope="col" className="align-right">Actions</th> : null}
                  </tr>
                </thead>
                <tbody>
                  {zones.map((zone) => (
                    <tr key={zone.id}>
                      <td>
                        <div>{zone.name}</div>
                        <div className="panel__meta mono">{zone.points.length} vertices</div>
                      </td>
                      <td>
                        <StatusChip
                          tone={zoneTypeTone(zone.zone_type)}
                          label={zoneTypeLabel(zone.zone_type)}
                        />
                      </td>
                      <td>
                        <StatusChip
                          tone={zone.enabled ? 'success' : 'neutral'}
                          label={zone.enabled ? 'Enabled' : 'Disabled'}
                        />
                      </td>
                      {isAdmin ? (
                        <td>
                          <div className="table-actions">
                            <button
                              type="button"
                              className="btn btn--sm"
                              disabled={busyId === zone.id}
                              aria-label={`${zone.enabled ? 'Disable' : 'Enable'} zone ${zone.name}`}
                              onClick={() => void handleToggleZone(zone)}
                            >
                              {zone.enabled ? 'Disable' : 'Enable'}
                            </button>
                            <button
                              type="button"
                              className="btn btn--sm btn--danger"
                              disabled={busyId === zone.id}
                              aria-label={`Delete zone ${zone.name}`}
                              onClick={() => {
                                setModalError(null);
                                setDeleteTarget(zone);
                              }}
                            >
                              <Trash2 size={14} strokeWidth={1.6} aria-hidden="true" />
                            </button>
                          </div>
                        </td>
                      ) : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="panel__body">
            <p className="panel__meta">
              Privacy masks are applied immediately after frame capture, before live MJPEG streams,
              alert snapshots, video recordings, AI inference, or external notifications receive
              image pixels. Newly configured privacy masks apply prospectively and do not
              retroactively redact previously recorded footage or previously captured snapshots.
            </p>
          </div>
        </section>
      </div>

      <Modal
        isOpen={Boolean(deleteTarget)}
        title="Delete camera zone"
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
              disabled={deleteTarget !== null && busyId === deleteTarget.id}
              onClick={() => void handleConfirmDelete()}
            >
              Delete zone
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
            Remove <strong>{deleteTarget?.name}</strong> from {deleteTarget?.camera_name}?
            {deleteTarget?.zone_type === 'privacy_mask'
              ? ' Removing an active privacy mask will immediately expose that area in future streams and recordings.'
              : ''}
          </p>
        </div>
      </Modal>
    </>
  );
}
