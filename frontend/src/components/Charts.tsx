interface TrendChartProps {
  labels: string[];
  detections: number[];
  harmful: number[];
}

export function TrendChart({ labels, detections, harmful }: TrendChartProps) {
  const width = 640;
  const height = 220;
  const padLeft = 38;
  const padRight = 14;
  const padTop = 16;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const maxVal = Math.max(1, ...detections, ...harmful);
  const count = Math.max(1, labels.length);
  const xFor = (idx: number) =>
    count === 1 ? padLeft + plotW / 2 : padLeft + (idx / (count - 1)) * plotW;
  const yFor = (val: number) => padTop + plotH - (val / maxVal) * plotH;

  const detPoints = detections.map((v, i) => `${xFor(i).toFixed(1)},${yFor(v).toFixed(1)}`).join(' ');
  const harmPoints = harmful.map((v, i) => `${xFor(i).toFixed(1)},${yFor(v).toFixed(1)}`).join(' ');
  const gridTicks = [0, 0.25, 0.5, 0.75, 1];
  const labelStep = Math.max(1, Math.ceil(labels.length / 6));

  return (
    <svg
      className="chart-svg"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Daily detections and harmful alerts trend chart"
    >
      {gridTicks.map((ratio) => {
        const y = padTop + plotH - ratio * plotH;
        const tickVal = Math.round(ratio * maxVal);
        return (
          <g key={ratio}>
            <line
              className="chart-grid-line"
              x1={padLeft}
              y1={y}
              x2={width - padRight}
              y2={y}
            />
            <text className="chart-axis-text" x={padLeft - 6} y={y + 4} textAnchor="end">
              {tickVal}
            </text>
          </g>
        );
      })}

      {labels.map((day, idx) => {
        const isLast = idx === labels.length - 1;
        const nearLast = labels.length - 1 - idx < labelStep && !isLast;
        if ((idx % labelStep !== 0 && !isLast) || nearLast) return null;
        return (
          <text
            key={day}
            className="chart-axis-text"
            x={xFor(idx)}
            y={height - 8}
            textAnchor="middle"
          >
            {day.slice(5)}
          </text>
        );
      })}

      {detections.length > 1 ? (
        <polyline className="chart-line-primary" points={detPoints} />
      ) : null}
      {harmful.length > 1 ? (
        <polyline className="chart-line-danger" points={harmPoints} />
      ) : null}

      {detections.map((v, i) => (
        <circle
          key={`d-${labels[i] ?? i}`}
          cx={xFor(i)}
          cy={yFor(v)}
          r="3"
          className="chart-bar"
        >
          <title>{`${labels[i]}: ${v} detections`}</title>
        </circle>
      ))}
    </svg>
  );
}

interface UptimeBarChartProps {
  labels: string[];
  values: number[];
}

export function UptimeBarChart({ labels, values }: UptimeBarChartProps) {
  const width = 480;
  const height = 220;
  const padLeft = 38;
  const padRight = 12;
  const padTop = 16;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const count = Math.max(1, values.length);
  const slotW = plotW / count;
  const barW = Math.max(4, Math.min(22, slotW * 0.62));
  const labelStep = Math.max(1, Math.ceil(labels.length / 5));

  return (
    <svg
      className="chart-svg"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Daily camera recording uptime percentage chart"
    >
      {[0, 25, 50, 75, 100].map((pct) => {
        const y = padTop + plotH - (pct / 100) * plotH;
        return (
          <g key={pct}>
            <line
              className="chart-grid-line"
              x1={padLeft}
              y1={y}
              x2={width - padRight}
              y2={y}
            />
            <text className="chart-axis-text" x={padLeft - 6} y={y + 4} textAnchor="end">
              {pct}%
            </text>
          </g>
        );
      })}

      {values.map((val, idx) => {
        const clamped = Math.max(0, Math.min(100, val));
        const h = (clamped / 100) * plotH;
        const x = padLeft + idx * slotW + (slotW - barW) / 2;
        const y = padTop + plotH - h;
        return (
          <g key={labels[idx] ?? idx}>
            <rect className="chart-bar" x={x} y={y} width={barW} height={Math.max(1, h)} rx="2">
              <title>{`${labels[idx]}: ${clamped.toFixed(1)}% uptime`}</title>
            </rect>
            {(idx % labelStep === 0 && labels.length - 1 - idx >= labelStep) ||
            idx === labels.length - 1 ? (
              <text
                className="chart-axis-text"
                x={x + barW / 2}
                y={height - 8}
                textAnchor="middle"
              >
                {(labels[idx] || '').slice(5)}
              </text>
            ) : null}
          </g>
        );
      })}
    </svg>
  );
}
