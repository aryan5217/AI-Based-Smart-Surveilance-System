export type Severity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
export type AlertType = 'detection' | 'weapon' | 'face' | 'motion';
export type AccessLevel = 'authorized' | 'watchlist' | 'suspicious' | 'banned' | 'criminal';

export interface ClientConfig {
  app_name: string;
  auth_required: boolean;
  authenticated: boolean;
  biometrics_enabled: boolean;
  camera_name?: string;
  stream_url?: string;
  csrf_token?: string;
}

export interface AuthStatusResponse {
  authenticated: boolean;
  auth_required: boolean;
  csrf_token?: string;
}

export interface LoginResponse {
  status: string;
  authenticated: boolean;
  csrf_token: string;
}

export interface CameraItem {
  id?: number;
  name: string;
  source: string;
  type?: string;
  camera_type?: string;
  enabled: boolean;
  status: 'online' | 'connecting' | 'reconnecting' | 'deactivated' | 'offline' | string;
  fps: number;
  ai_fps: number;
  recording?: boolean;
  reconnect_attempts?: number;
  last_frame_at?: string | null;
  last_error?: string | null;
  updated_at?: string;
}

export interface CamerasResponse {
  cameras: CameraItem[];
  count: number;
}

export interface AlertItem {
  id: number;
  camera_name: string;
  label: string;
  confidence: number;
  alert_type: AlertType | string;
  severity: Severity | string;
  person_name?: string | null;
  plate_text?: string | null;
  footage_path?: string | null;
  snapshot_path?: string | null;
  footage_id?: number | null;
  timestamp: string;
  acknowledged: number | boolean;
}

export interface AlertsResponse {
  alerts: AlertItem[];
  count: number;
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface StorageUsage {
  disk_total_gb: number;
  disk_used_gb: number;
  disk_free_gb: number;
  disk_used_pct: number;
  footage_bytes: number;
  footage_mb: number;
  footage_files: number;
  snapshot_bytes: number;
  snapshot_mb: number;
  snapshot_files: number;
  quota_gb: number;
  quota_used_pct: number;
  retention_days: number;
}

export interface FootageItem {
  id: number;
  camera_name: string | null;
  filename: string;
  trigger: string | null;
  started_at: string | null;
  ended_at: string | null;
  size_kb: number;
}

export interface FootageResponse {
  footage: FootageItem[];
  count: number;
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  storage: StorageUsage;
}

export interface RetentionSweepResponse {
  status: string;
  deleted_footage: number;
  deleted_snapshots: number;
  freed_bytes: number;
  storage: StorageUsage;
}

export interface ModelCapabilities {
  status?: string;
  last_error?: string | null;
  primary_model?: string;
  primary_loaded?: boolean;
  weapons_model_loaded?: boolean;
  total_classes?: number;
  supports_person?: boolean;
  supports_vehicles?: boolean;
  supported_vehicles?: string[];
  supported_threats?: string[];
  supports_firearms?: boolean;
  supports_fire?: boolean;
  biometrics_enabled?: boolean;
  avg_inference_ms?: number;
  measured_ai_fps?: number;
}

export interface SystemHealth {
  status: string;
  app_name: string;
  timestamp: string;
  cpu_percent: number;
  ram_total_gb: number;
  ram_used_gb: number;
  ram_used_pct: number;
  storage: StorageUsage;
  engine: {
    status: 'online' | 'disabled' | 'stale' | 'offline' | string;
    last_heartbeat: string | null;
    fps: number;
    ai_fps: number;
  };
  cameras: {
    total: number;
    enabled: number;
    online: number;
    items: CameraItem[];
  };
  models: ModelCapabilities;
  notifications: {
    queued?: number;
    sent?: number;
    dropped?: number;
  };
  database_ready: boolean;
  biometrics_enabled: boolean;
}

export interface StatsResponse {
  total: number;
  critical: number;
  high: number;
  persons_detected: number;
  motion_events: number;
  unacknowledged: number;
  last_alert: string;
  cameras_configured: number;
  cameras_enabled?: number;
  cameras_active: number;
  server_time: string;
  system_uptime: string;
  recording: boolean;
  email_alerts: boolean;
}

export interface AnalyticsResponse {
  labels: string[];
  detections_per_day: number[];
  harmful_alerts: number[];
  unknown_faces: number[];
  watchlist_alerts: number[];
  camera_uptime: number[];
  totals: {
    detections: number;
    harmful: number;
    unknown_faces: number;
    watchlist: number;
    avg_camera_uptime: number;
  };
}

export interface FaceItem {
  id: number;
  name: string;
  added_on: string;
  access_level: AccessLevel | string;
}

export interface FacesResponse {
  faces: FaceItem[];
  count: number;
  biometrics_enabled: boolean;
}

export interface AuditLogItem {
  id: number;
  timestamp: string;
  actor: string | null;
  ip_address: string | null;
  action: string;
  resource: string | null;
  outcome: string;
  detail: string | null;
}

export interface AuditLogsResponse {
  logs: AuditLogItem[];
  count: number;
}

export interface LiveCameraStatusEvent {
  camera_name: string;
  enabled: boolean;
  status: string;
  fps?: number;
  ai_fps?: number;
  last_error?: string | null;
}

export interface LiveHealthEvent {
  engine_status: string;
  fps: number;
  ai_fps: number;
  cameras_online: number;
}
