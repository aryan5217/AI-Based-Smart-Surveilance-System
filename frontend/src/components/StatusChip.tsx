interface StatusChipProps {
  tone: 'neutral' | 'success' | 'warning' | 'danger' | 'info';
  label: string;
  liveDot?: boolean;
}

export function StatusChip({ tone, label, liveDot = false }: StatusChipProps) {
  return (
    <span className={`chip chip--${tone}`}>
      {liveDot ? <span className="live-dot" aria-hidden="true" /> : null}
      {label}
    </span>
  );
}

export function severityTone(severity: string): StatusChipProps['tone'] {
  const norm = (severity || '').toUpperCase();
  if (norm === 'CRITICAL') return 'danger';
  if (norm === 'HIGH') return 'warning';
  if (norm === 'MEDIUM') return 'info';
  return 'neutral';
}

export function severityLabel(severity: string): string {
  const norm = (severity || '').toUpperCase();
  if (norm === 'CRITICAL') return 'Critical';
  if (norm === 'HIGH') return 'High';
  if (norm === 'MEDIUM') return 'Medium';
  return 'Low';
}

export function cameraStatusTone(status: string, enabled: boolean): StatusChipProps['tone'] {
  if (!enabled || status === 'deactivated') return 'neutral';
  if (status === 'online') return 'success';
  if (status === 'connecting' || status === 'reconnecting') return 'warning';
  return 'danger';
}

export function cameraStatusLabel(status: string, enabled: boolean): string {
  if (!enabled || status === 'deactivated') return 'Deactivated';
  if (status === 'online') return 'Online';
  if (status === 'connecting') return 'Connecting';
  if (status === 'reconnecting') return 'Reconnecting';
  return 'Offline';
}
