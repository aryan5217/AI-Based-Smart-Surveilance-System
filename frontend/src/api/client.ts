import type {
  AccessLevel,
  AlertsResponse,
  AnalyticsResponse,
  AuditLogsResponse,
  AuthStatusResponse,
  CamerasResponse,
  ClientConfig,
  FacesResponse,
  FootageResponse,
  LoginResponse,
  RetentionSweepResponse,
  StatsResponse,
  SystemHealth,
} from '../types/api';

export class ApiError extends Error {
  status: number;
  retryAfter?: number;

  constructor(message: string, status: number, retryAfter?: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

let csrfToken = '';
let authEpoch = 0;
let onUnauthorizedCallback: (() => void) | null = null;

export function setApiCsrfToken(token: string): void {
  csrfToken = token || '';
  authEpoch += 1;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorizedCallback = handler;
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
  skipUnauthorizedHook?: boolean;
}

async function requestJson<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const requestEpoch = authEpoch;
  const headers: Record<string, string> = {};

  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (method !== 'GET' && csrfToken) {
    headers['X-CSRF-Token'] = csrfToken;
  }

  const response = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers,
    body: options.formData
      ? options.formData
      : options.body !== undefined
        ? JSON.stringify(options.body)
        : undefined,
    signal: options.signal,
  });

  if (response.status === 401 && !options.skipUnauthorizedHook && requestEpoch === authEpoch) {
    csrfToken = '';
    authEpoch += 1;
    onUnauthorizedCallback?.();
  }

  const contentType = response.headers.get('content-type') || '';
  const data = contentType.includes('application/json')
    ? await response.json().catch(() => ({}))
    : {};

  if (!response.ok) {
    const retryHeader = response.headers.get('Retry-After');
    const retryAfter = retryHeader ? Number.parseInt(retryHeader, 10) : undefined;
    const rawError =
      data !== null && typeof data === 'object' && 'error' in data
        ? (data as { error?: unknown }).error
        : undefined;
    const message =
      typeof rawError === 'string'
        ? rawError
        : `Request failed with HTTP ${response.status}`;
    throw new ApiError(
      message,
      response.status,
      Number.isFinite(retryAfter) ? retryAfter : undefined,
    );
  }

  return data as T;
}

function buildQuery(params: Record<string, string | number | boolean | undefined>): string {
  const sp = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === '' || val === false) continue;
    sp.set(key, String(val));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

export const api = {
  getConfig: (signal?: AbortSignal) =>
    requestJson<ClientConfig>('/api/config', { signal, skipUnauthorizedHook: true }),

  getAuthStatus: (signal?: AbortSignal) =>
    requestJson<AuthStatusResponse>('/api/auth/status', { signal, skipUnauthorizedHook: true }),

  login: (adminId: string, password: string) =>
    requestJson<LoginResponse>('/api/auth/login', {
      method: 'POST',
      body: { admin_id: adminId, password },
      skipUnauthorizedHook: true,
    }),

  logout: () =>
    requestJson<{ status: string }>('/api/auth/logout', {
      method: 'POST',
      skipUnauthorizedHook: true,
    }),

  getStats: (signal?: AbortSignal) => requestJson<StatsResponse>('/api/stats', { signal }),

  getSystemHealth: (signal?: AbortSignal) =>
    requestJson<SystemHealth>('/api/system/health', { signal }),

  getCameras: (signal?: AbortSignal) => requestJson<CamerasResponse>('/api/cameras', { signal }),

  setCameraEnabled: (cameraName: string, enabled: boolean) =>
    requestJson<{ status: string; camera_name: string; enabled: boolean }>(
      `/api/cameras/${encodeURIComponent(cameraName)}/state`,
      {
        method: 'PATCH',
        body: { enabled },
      },
    ),

  getAlerts: (
    params: {
      limit?: number;
      offset?: number;
      severity?: string;
      unacknowledged?: boolean;
      search?: string;
      camera?: string;
      type?: string;
      from?: string;
      to?: string;
    } = {},
    signal?: AbortSignal,
  ) => requestJson<AlertsResponse>(`/api/alerts${buildQuery(params)}`, { signal }),

  acknowledgeAlert: (alertId: number) =>
    requestJson<{ status: string; id: number }>(`/api/alerts/acknowledge/${alertId}`, {
      method: 'POST',
    }),

  clearAlerts: () =>
    requestJson<{ status: string; deleted: number }>('/api/alerts/clear', {
      method: 'POST',
    }),

  getFootage: (
    params: {
      limit?: number;
      offset?: number;
      camera?: string;
      trigger?: string;
      search?: string;
      from?: string;
      to?: string;
    } = {},
    signal?: AbortSignal,
  ) => requestJson<FootageResponse>(`/api/footage${buildQuery(params)}`, { signal }),

  deleteFootage: (footageId: number) =>
    requestJson<{ status: string; id: number; file_deleted: boolean }>(
      `/api/footage/${footageId}`,
      { method: 'DELETE' },
    ),

  runRetentionSweep: () =>
    requestJson<RetentionSweepResponse>('/api/storage/retention/run', {
      method: 'POST',
    }),

  getAnalytics: (days = 14, signal?: AbortSignal) =>
    requestJson<AnalyticsResponse>(`/api/analytics${buildQuery({ days })}`, { signal }),

  getFaces: (limit = 200, signal?: AbortSignal) =>
    requestJson<FacesResponse>(`/api/faces${buildQuery({ limit })}`, { signal }),

  registerFace: (name: string, accessLevel: AccessLevel, image: File) => {
    const formData = new FormData();
    formData.append('name', name);
    formData.append('access_level', accessLevel);
    formData.append('image', image);
    return requestJson<{ status: string; id: number; name: string; access_level: string }>(
      '/api/faces/register',
      { method: 'POST', formData },
    );
  },

  updateFaceAccessLevel: (faceId: number, accessLevel: AccessLevel) =>
    requestJson<{ status: string; id: number; access_level: string }>(
      `/api/faces/${faceId}/access-level`,
      { method: 'PATCH', body: { access_level: accessLevel } },
    ),

  deleteFace: (faceId: number) =>
    requestJson<{ status: string; id: number; image_deleted: boolean }>(
      `/api/faces/${faceId}`,
      { method: 'DELETE' },
    ),

  getAuditLogs: (limit = 100, signal?: AbortSignal) =>
    requestJson<AuditLogsResponse>(`/api/audit-logs${buildQuery({ limit })}`, { signal }),
};

export function cameraStreamUrl(cameraName: string, cacheKey?: number): string {
  const base = `/api/stream/${encodeURIComponent(cameraName)}`;
  return cacheKey ? `${base}?t=${cacheKey}` : base;
}

export function alertSnapshotUrl(alertId: number): string {
  return `/api/alerts/${alertId}/snapshot`;
}

export function footageVideoUrl(footageId: number): string {
  return `/footage/id/${footageId}`;
}

export function footageMjpegUrl(footageId: number): string {
  return `/footage/stream/${footageId}`;
}
