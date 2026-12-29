interface MeterBarProps {
  label: string;
  valueLabel: string;
  percent: number;
  tone?: 'accent' | 'success' | 'warning' | 'danger';
}

export function MeterBar({ label, valueLabel, percent, tone }: MeterBarProps) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(percent) ? percent : 0));
  const resolvedTone =
    tone ?? (clamped >= 90 ? 'danger' : clamped >= 75 ? 'warning' : 'accent');
  const fillClass =
    resolvedTone === 'danger'
      ? 'meter-fill meter-fill--danger'
      : resolvedTone === 'warning'
        ? 'meter-fill meter-fill--warning'
        : resolvedTone === 'success'
          ? 'meter-fill meter-fill--success'
          : 'meter-fill';

  return (
    <div className="meter-row">
      <div className="meter-row__head">
        <span>{label}</span>
        <span className="mono panel__meta">{valueLabel}</span>
      </div>
      <div
        className="meter-track"
        role="progressbar"
        aria-label={label}
        aria-valuenow={Math.round(clamped)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <svg viewBox="0 0 100 8" preserveAspectRatio="none" width="100%" height="8" aria-hidden="true">
          <rect className={fillClass} x="0" y="0" width={clamped} height="8" rx="4" />
        </svg>
      </div>
    </div>
  );
}
