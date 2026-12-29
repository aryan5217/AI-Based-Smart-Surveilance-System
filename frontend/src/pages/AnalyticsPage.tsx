import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Download, Printer, RefreshCw } from 'lucide-react';
import { api } from '../api/client';
import { TrendChart, UptimeBarChart } from '../components/Charts';
import type { AnalyticsResponse } from '../types/api';

const DAY_WINDOWS = [7, 14, 30, 60] as const;

function sanitizeCsvCell(value: string | number): string {
  const str = String(value);
  const trimmed = str.replace(/^[\s\ufeff]+/, '');
  const isFormula =
    (trimmed.length > 0 && '=+-@|'.includes(trimmed[0])) ||
    str.startsWith('\t') ||
    str.startsWith('\r') ||
    str.startsWith('\ufeff');
  const safe = isFormula ? `'${str}` : str;
  return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

export function AnalyticsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const parsedDays = Number.parseInt(searchParams.get('days') ?? '14', 10);
  const days = DAY_WINDOWS.includes(parsedDays as (typeof DAY_WINDOWS)[number]) ? parsedDays : 14;

  const [data, setData] = useState<AnalyticsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadAnalytics = useCallback(
    async (signal?: AbortSignal) => {
      setError(null);
      try {
        const res = await api.getAnalytics(days, signal);
        setData(res);
      } catch (err) {
        if ((err as Error).name === 'AbortError') return;
        setError(err instanceof Error ? err.message : 'Unable to load analytics');
      } finally {
        setLoading(false);
      }
    },
    [days],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadAnalytics(controller.signal);
    return () => controller.abort();
  }, [loadAnalytics]);

  const handleExportCsv = () => {
    if (!data) return;
    const header = [
      'date',
      'detections',
      'harmful_alerts',
      'unknown_faces',
      'watchlist_alerts',
      'camera_uptime_pct',
    ];
    const rows = data.labels.map((day, idx) =>
      [
        day,
        data.detections_per_day[idx] ?? 0,
        data.harmful_alerts[idx] ?? 0,
        data.unknown_faces[idx] ?? 0,
        data.watchlist_alerts[idx] ?? 0,
        data.camera_uptime[idx] ?? 0,
      ]
        .map(sanitizeCsvCell)
        .join(','),
    );
    const csv = [header.join(','), ...rows].join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `sentinel-analytics-${days}d.csv`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-header__title">Analytics and reporting</h1>
          <p className="page-header__subtitle">
            Historical alert activity and recorded camera coverage across the selected window
          </p>
        </div>

        <div className="page-header__actions">
          <label htmlFor="analytics-days" className="visually-hidden">
            Date range
          </label>
          <select
            id="analytics-days"
            className="select"
            value={days}
            onChange={(e) => setSearchParams({ days: e.target.value }, { replace: true })}
          >
            {DAY_WINDOWS.map((win) => (
              <option key={win} value={win}>
                Last {win} days
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn"
            disabled={!data}
            onClick={handleExportCsv}
          >
            <Download size={15} strokeWidth={1.6} aria-hidden="true" />
            Export CSV
          </button>
          <button
            type="button"
            className="btn"
            disabled={!data}
            onClick={() => window.print()}
          >
            <Printer size={15} strokeWidth={1.6} aria-hidden="true" />
            Print report
          </button>
          <button type="button" className="btn" onClick={() => void loadAnalytics()}>
            <RefreshCw size={15} strokeWidth={1.6} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div className="notice-banner notice-banner--danger" role="alert">
          <span>{error}</span>
          <button type="button" className="btn btn--sm" onClick={() => void loadAnalytics()}>
            Retry
          </button>
        </div>
      ) : null}

      {loading ? (
        <div className="panel skeleton-stack" role="status" aria-busy="true">
          <span className="visually-hidden">Loading analytics report</span>
          <div className="skeleton skeleton--tall" />
        </div>
      ) : !data ? (
        <section className="panel">
          <div className="state-box">
            <p className="state-box__title">Analytics data unavailable</p>
            <p className="state-box__desc">
              Unable to load analytics metrics from the backend. Retry once connectivity is restored.
            </p>
            <button type="button" className="btn btn--sm" onClick={() => void loadAnalytics()}>
              Retry
            </button>
          </div>
        </section>
      ) : (
        <>
          <section className="kpi-grid" aria-label="Analytics totals">
            <div className="kpi-tile">
              <span className="kpi-tile__label">Total detections ({days}d)</span>
              <span className="kpi-tile__value">{data.totals.detections}</span>
              <span className="kpi-tile__sub">All logged events in window</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">Harmful alerts</span>
              <span className="kpi-tile__value">{data.totals.harmful}</span>
              <span className="kpi-tile__sub">Critical and high severity</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">Watchlist hits</span>
              <span className="kpi-tile__value">{data.totals.watchlist}</span>
              <span className="kpi-tile__sub">{data.totals.unknown_faces} unknown face events</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">Average recording uptime</span>
              <span className="kpi-tile__value">{data.totals.avg_camera_uptime.toFixed(1)}%</span>
              <span className="kpi-tile__sub">Derived from indexed footage intervals</span>
            </div>
          </section>

          <div className="overview-grid">
            <section className="panel" aria-labelledby="trend-heading">
              <div className="panel__header">
                <h2 id="trend-heading" className="panel__title">
                  Detection and harmful alert trend
                </h2>
                <div className="chart-legend">
                  <span className="chart-legend__item">
                    <span className="chart-legend__swatch chart-legend__swatch--primary" aria-hidden="true" />
                    Detections
                  </span>
                  <span className="chart-legend__item">
                    <span className="chart-legend__swatch chart-legend__swatch--danger" aria-hidden="true" />
                    Harmful
                  </span>
                </div>
              </div>
              <div className="panel__body chart-scroll">
                <TrendChart
                  labels={data.labels}
                  detections={data.detections_per_day}
                  harmful={data.harmful_alerts}
                />
              </div>
            </section>

            <section className="panel" aria-labelledby="uptime-heading">
              <div className="panel__header">
                <h2 id="uptime-heading" className="panel__title">
                  Camera recording coverage
                </h2>
                <span className="panel__meta mono">% of 24h</span>
              </div>
              <div className="panel__body chart-scroll">
                <UptimeBarChart labels={data.labels} values={data.camera_uptime} />
              </div>
            </section>
          </div>

          <section className="panel" aria-labelledby="daily-breakdown-heading">
            <div className="panel__header">
              <h2 id="daily-breakdown-heading" className="panel__title">
                Daily breakdown
              </h2>
              <span className="panel__meta mono">{data.labels.length} days</span>
            </div>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">Date</th>
                    <th scope="col" className="num">Detections</th>
                    <th scope="col" className="num">Harmful alerts</th>
                    <th scope="col" className="num">Unknown faces</th>
                    <th scope="col" className="num">Watchlist</th>
                    <th scope="col" className="num">Recording uptime</th>
                  </tr>
                </thead>
                <tbody>
                  {data.labels.map((day, idx) => (
                    <tr key={day}>
                      <td className="mono">{day}</td>
                      <td className="num">{data.detections_per_day[idx] ?? 0}</td>
                      <td className="num">{data.harmful_alerts[idx] ?? 0}</td>
                      <td className="num">{data.unknown_faces[idx] ?? 0}</td>
                      <td className="num">{data.watchlist_alerts[idx] ?? 0}</td>
                      <td className="num">{(data.camera_uptime[idx] ?? 0).toFixed(1)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </>
  );
}
