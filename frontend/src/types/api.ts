export type Severity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
export type AlertType = 'detection' | 'weapon' | 'face' | 'motion' | 'system';
export type AccessLevel = 'authorized' | 'watchlist' | 'suspicious' | 'banned' | 'criminal';
export type UserRole = 'admin' | 'operator' | 'viewer';
export type AlertStatus = 'new' | 'acknowledged' | 'resolved';
export type ZoneType = 'roi' | 'restricted' | 'privacy_mask';
export type NotificationChannel = 'in_app' | 'email' | 'ntfy' | 'telegram';

export interface SessionUser {
  id: number | null;
  username: string;
  role: UserRole;
  allowed_cameras: string[];
}

export interface ClientConfig {
  app_name: string;
  auth_required: boolean;
  authenticated: boolean;
  biometrics_enabled: boolean;
  camera_name?: string;
  stream_url?: string;
  csrf_token?: string;
  user?: SessionUser;
}

export interface AuthStatusResponse {
  authenticated: boolean;
  auth_required: boolean;
  csrf_token?: string;
  user?: SessionUser;
}

export interface LoginResponse {
  status: string;
  authenticated: boolean;
  csrf_token: string;
  user?: SessionUser;
}

export interface CameraSchedule {
  enabled: boolean;
  start: string;
  end: string;
  days: number[];
}

export interface CameraSettings {
  person_conf: number;
  general_conf: number;
  motion_sensitivity: number;
  detection_categories: string[];
  reconnect_delay: number;
  monitoring_schedule: CameraSchedule;
  recording_schedule: CameraSchedule;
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
  settings?: CameraSettings;
  zone_count?: number;
}

export interface CamerasResponse {
  cameras: CameraItem[];
  count: number;
}

export interface CameraTestResult {
  reachable: boolean;
  source: string;
  type: string;
  width: number;
  height: number;
  latency_ms: number;
  message: string;
}

export interface ZoneItem {
  id: number;
  camera_name: string;
  name: string;
  zone_type: ZoneType;
  points: [number, number][];
  enabled: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface ZonesResponse {
  zones: ZoneItem[];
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
  status?: AlertStatus | string;
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  resolution_note?: string | null;
  zone_name?: string | null;
  source_kind?: string | null;
}

export interface AlertsResponse {
  alerts: AlertItem[];
  count: number;
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface AlertHistoryItem {
  id: number;
  alert_id: number;
  actor: string;
  action: string;
  note?: string | null;
  timestamp: string;
}

export interface AlertHistoryResponse {
  history: AlertHistoryItem[];
  count: number;
}

export interface UserAccount {
  id: number;
  username: string;
  role: UserRole;
  is_active: boolean;
  allowed_cameras: string[];
  created_at?: string;
  updated_at?: string;
}

export interface UsersResponse {
  users: UserAccount[];
  count: number;
  primary_admin: string;
  roles: UserRole[];
}

export interface NotificationSettings {
  in_app_enabled: boolean;
  email_enabled: boolean;
  email_receiver: string;
  email_configured: boolean;
  telegram_enabled: boolean;
  telegram_chat_id: string;
  telegram_configured: boolean;
  ntfy_enabled: boolean;
  ntfy_url: string;
  ntfy_topic: string;
  min_severity: Severity | string;
  event_types: string[];
  cooldown_sec: number;
  include_snapshot: boolean;
  updated_at?: string;
}

export interface NotificationSettingsResponse {
  settings: NotificationSettings;
  can_edit: boolean;
}

export interface NotificationLogItem {
  id: number;
  channel: string;
  subject: string;
  severity: string;
  status: string;
  detail?: string | null;
  timestamp: string;
}

export interface NotificationLogsResponse {
  logs: NotificationLogItem[];
  count: number;
}

export interface NotificationTestResult {
  ok: boolean;
  channel: string;
  message: string;
}

export interface DemoCamera {
  name: string;
  label: string;
  source: string;
  status: string;
  enabled: boolean;
  fps: number;
  ai_fps: number;
  simulated: boolean;
  stream_url: string;
}

export interface DemoAlert {
  id: number;
  camera_name: string;
  label: string;
  confidence: number;
  alert_type: string;
  severity: Severity | string;
  status: AlertStatus | string;
  note?: string | null;
  timestamp: string;
  simulated: boolean;
}

export interface DemoRecording {
  id: number;
  camera_name: string;
  filename: string;
  trigger: string;
  started_at: string;
  ended_at: string;
  size_kb: number;
  simulated: boolean;
  video_url: string;
}

export interface DemoRoleProfile {
  key: UserRole;
  username: string;
  role: UserRole;
  label: string;
  permissions: string;
  allowed_cameras: string[];
}

export interface DemoOverviewResponse {
  mode: string;
  isolated: boolean;
  simulated: boolean;
  notice: string;
  active_role: DemoRoleProfile;
  role_profiles: DemoRoleProfile[];
  cameras: DemoCamera[];
  alerts: DemoAlert[];
  recordings: DemoRecording[];
  analytics: {
    labels: string[];
    detections_per_day: number[];
    high_severity_per_day: number[];
    totals: {
      total_alerts: number;
      open_alerts: number;
      cameras_online: number;
    };
  };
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
  notifications?: {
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
  fps?: number;
  ai_fps?: number;
  cameras_online?: number;
}
