import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../api/client';
import { MeterBar } from '../components/MeterBar';
import { StatusChip } from '../components/StatusChip';
import { useEvents } from '../context/EventsContext';
import type { SystemHealth } from '../types/api';

export function SystemHealthPage() {
  const { latestHealth, clearHealthOverride } = useEvents();
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadHealth = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const res = await api.getSystemHealth(signal);
      setHealth(res);
      clearHealthOverride();
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Unable to load system diagnostics');
    } finally {
      setLoading(false);
    }
  }, [clearHealthOverride]);

  useEffect(() => {
    const controller = new AbortController();
    void loadHealth(controller.signal);
    return () => controller.abort();
  }, [loadHealth]);

  const models = health?.models ?? {};
  const engineStatus = latestHealth?.engine_status ?? health?.engine.status ?? 'offline';
  const captureFps = latestHealth?.fps ?? health?.engine.fps ?? 0;
  const aiFps = latestHealth?.ai_fps ?? health?.engine.ai_fps ?? models.measured_ai_fps ?? 0;

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">System health and AI capabilities</h1>
          <p className="page-header__subtitle">
            Host resources, engine heartbeat, separated capture vs inference rates, and verified model classes
          </p>
        </div>
        <div className="page-header__actions">
          <button type="button" className="btn" onClick={() => void loadHealth()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadHealth()}>
            Retry
          </button>
        </div>
      ) : null}

      {loading ? (
        <div className="panel skeleton-stack" role="status" aria-busy="true">
          <span className="visually-hidden">Loading system health telemetry</span>
          <div className="skeleton skeleton--tall" />
        </div>
      ) : !health ? (
        <section className="panel">
          <div className="state-box">
            <p className="state-box__title">System telemetry unavailable</p>
            <p className="state-box__desc">
              Unable to fetch host and engine health diagnostics from the backend.
            </p>
            <button type="button" className="btn btn--sm" onClick={() => void loadHealth()}>
              Retry
            </button>
          </div>
        </section>
      ) : (
        <>
          <section className="kpi-grid" aria-label="Engine and host summary">
            <div className="kpi-tile">
              <span className="kpi-tile__label">Engine status</span>
              <span className="kpi-tile__value">{engineStatus}</span>
              <span className="kpi-tile__sub mono">
                Heartbeat: {health.engine.last_heartbeat || 'None'}
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">Camera capture rate</span>
              <span className="kpi-tile__value">{captureFps.toFixed(1)} fps</span>
              <span className="kpi-tile__sub">Aggregate live stream acquisition</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">AI inference rate</span>
              <span className="kpi-tile__value">{aiFps.toFixed(2)} fps</span>
              <span className="kpi-tile__sub mono">
                Avg latency: {(models.avg_inference_ms ?? 0).toFixed(1)} ms
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">Notifications delivered</span>
              <span className="kpi-tile__value">{health.notifications?.sent ?? 0}</span>
              <span className="kpi-tile__sub">
                {health.notifications?.queued ?? 0} queued, {health.notifications?.dropped ?? 0} dropped
              </span>
            </div>
          </section>

          <div className="two-col-grid">
            <section className="panel" aria-labelledby="resources-heading">
              <div className="panel__header">
                <h2 id="resources-heading" className="panel__title">
                  Host resources and storage
                </h2>
                <span className="panel__meta mono">{health.timestamp}</span>
              </div>
              <div className="panel__body meter-list">
                <MeterBar
                  label="CPU usage"
                  valueLabel={`${health.cpu_percent.toFixed(1)}%`}
                  percent={health.cpu_percent}
                />
                <MeterBar
                  label="RAM usage"
                  valueLabel={`${health.ram_used_gb.toFixed(2)} / ${health.ram_total_gb.toFixed(2)} GB (${health.ram_used_pct.toFixed(1)}%)`}
                  percent={health.ram_used_pct}
                />
                <MeterBar
                  label="Disk volume"
                  valueLabel={`${health.storage.disk_used_gb.toFixed(1)} / ${health.storage.disk_total_gb.toFixed(1)} GB (${health.storage.disk_free_gb.toFixed(1)} GB free)`}
                  percent={health.storage.disk_used_pct}
                />
                <MeterBar
                  label={`Footage quota (${health.storage.retention_days} days)`}
                  valueLabel={`${health.storage.footage_mb.toFixed(2)} MB / ${health.storage.quota_gb} GB`}
                  percent={health.storage.quota_used_pct}
                />

                <dl className="kv-list">
                  <div className="kv-item">
                    <dt>Footage files</dt>
                    <dd className="mono">{health.storage.footage_files}</dd>
                  </div>
                  <div className="kv-item">
                    <dt>Alert snapshots</dt>
                    <dd className="mono">
                      {health.storage.snapshot_files} ({health.storage.snapshot_mb.toFixed(2)} MB)
                    </dd>
                  </div>
                </dl>
              </div>
            </section>

            <section className="panel" aria-labelledby="models-heading">
              <div className="panel__header">
                <h2 id="models-heading" className="panel__title">
                  Verified AI model capabilities
                </h2>
                <StatusChip
                  tone={models.primary_loaded ? 'success' : 'warning'}
                  label={models.status || 'unloaded'}
                />
              </div>
              <div className="panel__body">
                <dl className="kv-list">
                  <div className="kv-item">
                    <dt>Primary weights</dt>
                    <dd className="mono">{models.primary_model || 'Not loaded'}</dd>
                  </div>
                  <div className="kv-item">
                    <dt>Loaded classes</dt>
                    <dd className="mono">{models.total_classes ?? 0}</dd>
                  </div>
                  <div className="kv-item">
                    <dt>Person detection</dt>
                    <dd>
                      <StatusChip
                        tone={models.supports_person ? 'success' : 'neutral'}
                        label={models.supports_person ? 'Supported' : 'Unavailable'}
                      />
                    </dd>
                  </div>
                  <div className="kv-item">
                    <dt>Vehicle detection</dt>
                    <dd>
                      {models.supports_vehicles
                        ? (models.supported_vehicles ?? []).join(', ')
                        : 'Unavailable'}
                    </dd>
                  </div>
                  <div className="kv-item">
                    <dt>Supported threat objects</dt>
                    <dd>
                      {(models.supported_threats ?? []).length > 0
                        ? (models.supported_threats ?? []).join(', ')
                        : 'None loaded'}
                    </dd>
                  </div>
                  <div className="kv-item">
                    <dt>Dedicated weapons model</dt>
                    <dd>{models.weapons_model_loaded ? 'Loaded' : 'Not installed'}</dd>
                  </div>
                  <div className="kv-item">
                    <dt>Firearms (gun, pistol, rifle)</dt>
                    <dd>
                      <StatusChip
                        tone={models.supports_firearms ? 'success' : 'neutral'}
                        label={
                          models.supports_firearms
                            ? 'Supported'
                            : 'Not supported by installed model'
                        }
                      />
                    </dd>
                  </div>
                  <div className="kv-item">
                    <dt>Fire and smoke</dt>
                    <dd>
                      <StatusChip
                        tone={models.supports_fire ? 'success' : 'neutral'}
                        label={
                          models.supports_fire ? 'Supported' : 'Not supported by installed model'
                        }
                      />
                    </dd>
                  </div>
                </dl>

                {models.last_error ? (
                  <div className="notice-banner notice-banner--warning" role="status">
                    <span>Model note: {models.last_error}</span>
                  </div>
                ) : null}
              </div>
            </section>
          </div>
        </>
      )}
    </>
  );
}
