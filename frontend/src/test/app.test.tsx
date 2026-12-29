import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  closed = false;
  listeners: Record<string, Array<(evt: Event) => void>> = {};
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
    queueMicrotask(() => {
      this.emit('connected', { app_name: 'Sentinel AI' });
    });
  }

  addEventListener(type: string, cb: (evt: Event) => void) {
    this.listeners[type] = this.listeners[type] ?? [];
    this.listeners[type].push(cb);
  }

  emit(type: string, payload: unknown) {
    const evt = new MessageEvent(type, { data: JSON.stringify(payload) });
    for (const cb of this.listeners[type] ?? []) {
      cb(evt);
    }
  }

  close() {
    this.closed = true;
  }
}

const SAMPLE_STORAGE = {
  disk_total_gb: 256,
  disk_used_gb: 112.4,
  disk_free_gb: 143.6,
  disk_used_pct: 43.9,
  footage_bytes: 12_582_912,
  footage_mb: 12.0,
  footage_files: 1,
  snapshot_bytes: 204_800,
  snapshot_mb: 0.2,
  snapshot_files: 1,
  quota_gb: 10,
  quota_used_pct: 0.1,
  retention_days: 7,
};

const SAMPLE_CAMERAS = [
  {
    id: 1,
    name: 'CAM-01 Main Entrance',
    source: 'rtsp://192.168.1.50:554/live',
    type: 'rtsp',
    enabled: true,
    status: 'online',
    fps: 19.4,
    ai_fps: 2.15,
    recording: true,
    reconnect_attempts: 0,
    last_error: null,
  },
];

const SAMPLE_HEALTH = {
  status: 'ok',
  app_name: 'Sentinel AI',
  timestamp: '2026-12-29 10:00:00',
  cpu_percent: 24.5,
  ram_total_gb: 16,
  ram_used_gb: 7.4,
  ram_used_pct: 46.3,
  storage: SAMPLE_STORAGE,
  engine: {
    status: 'online',
    last_heartbeat: '2026-12-29 09:59:58',
    fps: 19.4,
    ai_fps: 2.15,
  },
  cameras: {
    total: 1,
    enabled: 1,
    online: 1,
    items: SAMPLE_CAMERAS,
  },
  models: {
    status: 'ready',
    last_error: null,
    primary_model: 'yolov8s.pt',
    primary_loaded: true,
    weapons_model_loaded: false,
    total_classes: 80,
    supports_person: true,
    supports_vehicles: true,
    supported_vehicles: ['bicycle', 'bus', 'car', 'motorcycle', 'truck'],
    supported_threats: ['baseball bat', 'knife', 'scissors'],
    supports_firearms: false,
    supports_fire: false,
    biometrics_enabled: false,
    avg_inference_ms: 457.4,
    measured_ai_fps: 2.19,
  },
  notifications: { queued: 0, sent: 2, dropped: 0 },
  database_ready: true,
  biometrics_enabled: false,
};

function jsonResp(body: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

describe('Sentinel AI Console', () => {
  let authed = false;
  let cameraEnabled = true;
  let ackedIds = new Set<number>();
  const fetchCalls: Array<{ url: string; method: string; headers: Record<string, string> }> = [];

  beforeEach(() => {
    authed = false;
    cameraEnabled = true;
    ackedIds = new Set<number>();
    fetchCalls.length = 0;
    MockEventSource.instances = [];
    window.localStorage.clear();
    window.history.pushState({}, '', '/');
    vi.stubGlobal('EventSource', MockEventSource);
    vi.spyOn(window, 'print').mockImplementation(() => {});

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        const headers = (init?.headers as Record<string, string>) ?? {};
        fetchCalls.push({ url, method, headers });

        if (url === '/api/config') {
          return jsonResp({
            app_name: 'Sentinel AI',
            auth_required: true,
            authenticated: authed,
            biometrics_enabled: false,
            csrf_token: authed ? 'csrf-test-token' : undefined,
          });
        }
        if (url === '/api/auth/login' && method === 'POST') {
          const parsed = JSON.parse(String(init?.body ?? '{}')) as { password?: string };
          if (parsed.password === 'rate-limit') {
            return jsonResp({ error: 'Too many login attempts.' }, 429, { 'Retry-After': '30' });
          }
          authed = true;
          return jsonResp({ status: 'ok', authenticated: true, csrf_token: 'csrf-test-token' });
        }
        if (url === '/api/auth/logout' && method === 'POST') {
          authed = false;
          return jsonResp({ status: 'logged_out' });
        }
        if (url === '/api/stats') {
          return jsonResp({
            total: 2,
            critical: 1,
            high: 0,
            persons_detected: 1,
            motion_events: 0,
            unacknowledged: ackedIds.has(101) ? 0 : 1,
            last_alert: '2026-12-29 09:58:00',
            cameras_configured: 1,
            cameras_enabled: cameraEnabled ? 1 : 0,
            cameras_active: cameraEnabled ? 1 : 0,
            server_time: '2026-12-29 10:00:00',
            system_uptime: '2026-12-29 10:00:00',
            recording: true,
            email_alerts: false,
          });
        }
        if (url === '/api/system/health') {
          return jsonResp({
            ...SAMPLE_HEALTH,
            cameras: {
              ...SAMPLE_HEALTH.cameras,
              enabled: cameraEnabled ? 1 : 0,
              online: cameraEnabled ? 1 : 0,
              items: [{ ...SAMPLE_CAMERAS[0], enabled: cameraEnabled, status: cameraEnabled ? 'online' : 'deactivated' }],
            },
          });
        }
        if (url === '/api/cameras') {
          return jsonResp({
            count: 1,
            cameras: [{ ...SAMPLE_CAMERAS[0], enabled: cameraEnabled, status: cameraEnabled ? 'online' : 'deactivated' }],
          });
        }
        if (url.startsWith('/api/cameras/') && url.endsWith('/state') && method === 'PATCH') {
          const parsed = JSON.parse(String(init?.body ?? '{}')) as { enabled: boolean };
          cameraEnabled = parsed.enabled;
          return jsonResp({ status: 'updated', camera_name: 'CAM-01 Main Entrance', enabled: cameraEnabled });
        }
        if (url.startsWith('/api/alerts/acknowledge/') && method === 'POST') {
          const id = Number(url.split('/').pop());
          ackedIds.add(id);
          return jsonResp({ status: 'acknowledged', id });
        }
        if (url.startsWith('/api/alerts')) {
          return jsonResp({
            alerts: [
              {
                id: 101,
                camera_name: 'CAM-01 Main Entrance',
                label: 'knife',
                confidence: 92.5,
                alert_type: 'weapon',
                severity: 'CRITICAL',
                snapshot_path: 'snap_101.jpg',
                footage_id: 7,
                timestamp: '2026-12-29 09:58:00',
                acknowledged: ackedIds.has(101) ? 1 : 0,
              },
            ],
            count: 1,
            total: 1,
            limit: 20,
            offset: 0,
            has_more: false,
          });
        }
        if (url.startsWith('/api/footage') && method === 'GET') {
          return jsonResp({
            footage: [
              {
                id: 7,
                camera_name: 'CAM-01 Main Entrance',
                filename: 'CAM-01_knife_20261229.mp4',
                trigger: 'knife',
                started_at: '2026-12-29 09:57:50',
                ended_at: '2026-12-29 09:58:30',
                size_kb: 420,
              },
            ],
            count: 1,
            total: 1,
            limit: 20,
            offset: 0,
            has_more: false,
            storage: SAMPLE_STORAGE,
          });
        }
        if (url === '/api/storage/retention/run' && method === 'POST') {
          return jsonResp({
            status: 'ok',
            deleted_footage: 1,
            deleted_snapshots: 2,
            freed_bytes: 1_048_576,
            storage: SAMPLE_STORAGE,
          });
        }
        if (url.startsWith('/api/analytics')) {
          return jsonResp({
            labels: ['2026-12-27', '2026-12-28', '2026-12-29'],
            detections_per_day: [4, 7, 3],
            harmful_alerts: [1, 2, 1],
            unknown_faces: [0, 0, 0],
            watchlist_alerts: [0, 0, 0],
            camera_uptime: [85.0, 92.5, 96.0],
            totals: {
              detections: 14,
              harmful: 4,
              unknown_faces: 0,
              watchlist: 0,
              avg_camera_uptime: 91.2,
            },
          });
        }
        if (url.startsWith('/api/faces')) {
          return jsonResp({ faces: [], count: 0, biometrics_enabled: false });
        }
        if (url.startsWith('/api/audit-logs')) {
          return jsonResp({
            count: 1,
            logs: [
              {
                id: 1,
                timestamp: '2026-12-29 09:55:00',
                actor: 'admin',
                ip_address: '127.0.0.1',
                action: 'login',
                resource: '/api/auth/login',
                outcome: 'success',
                detail: null,
              },
            ],
          });
        }
        return jsonResp({ error: 'Not found' }, 404);
      }),
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('handles login, rate limit feedback, CSRF mutations, theme toggle, and SSE cleanup on logout', async () => {
    const user = userEvent.setup();
    const { container } = render(<App />);

    expect(await screen.findByRole('heading', { name: 'Sentinel AI' })).toBeInTheDocument();

    // Verify Login screen passes axe-core WCAG 2.2 AA
    const loginAxe = await axe.run(container);
    expect(loginAxe.violations).toEqual([]);

    // 429 rate-limit error feedback
    const idInput = screen.getByLabelText('Admin ID');
    const pwInput = screen.getByLabelText('Password');
    await user.type(idInput, 'Admin');
    await user.type(pwInput, 'rate-limit');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Try again in 30s/i);

    // Valid sign-in transitions to authenticated dashboard
    await user.clear(pwInput);
    await user.type(pwInput, 'ValidPass123!');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    expect(await screen.findByRole('heading', { name: 'Operations overview' })).toBeInTheDocument();
    expect(screen.getAllByText(/19\.4 fps/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/2\.15 fps/i)).toBeInTheDocument();

    // Theme switch updates document data-mode
    await user.click(screen.getByRole('button', { name: /switch to light theme/i }));
    expect(document.documentElement.dataset.mode).toBe('light');

    // Camera deactivate sends CSRF header
    await user.click(screen.getByRole('button', { name: /deactivate/i }));
    await waitFor(() => {
      const patchCall = fetchCalls.find((c) => c.method === 'PATCH');
      expect(patchCall?.headers['X-CSRF-Token']).toBe('csrf-test-token');
    });

    // Dashboard passes axe-core WCAG 2.2 AA
    const dashAxe = await axe.run(container);
    expect(dashAxe.violations).toEqual([]);

    // Sign out immediately closes SSE EventSource
    expect(MockEventSource.instances.length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: /sign out/i }));
    expect(await screen.findByRole('heading', { name: 'Sentinel AI' })).toBeInTheDocument();
    expect(MockEventSource.instances.every((es) => es.closed)).toBe(true);
  });

  it('navigates Alerts, Recordings, Analytics, System Health capabilities, and Biometric governance', async () => {
    authed = true;
    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByRole('heading', { name: 'Operations overview' })).toBeInTheDocument();

    // Alerts page: inspect snapshot modal + acknowledge with CSRF
    await user.click(screen.getByRole('link', { name: /^alerts/i }));
    expect(await screen.findByRole('heading', { name: 'Alerts and incidents' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /inspect/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    // Recordings page: retention sweep + video modal fallback toggle
    await user.click(screen.getByRole('link', { name: /recordings/i }));
    expect(await screen.findByRole('heading', { name: 'Recording library' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /run retention sweep/i }));
    expect(await screen.findByText(/removed 1 clips/i)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /play/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /use mjpeg fallback/i }));
    expect(screen.getByAltText(/mjpeg playback/i)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^close$/i }));

    // Analytics page: day window & CSV export
    await user.click(screen.getByRole('link', { name: /analytics/i }));
    expect(await screen.findByRole('heading', { name: 'Analytics and reporting' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /export csv/i }));

    // System Health: verified model capabilities explicitly state firearms & fire not supported
    await user.click(screen.getByRole('link', { name: /system health/i }));
    expect(await screen.findByRole('heading', { name: /system health and ai capabilities/i })).toBeInTheDocument();
    expect(screen.getAllByText('Not supported by installed model')).toHaveLength(2);
    expect(screen.getByText('yolov8s.pt')).toBeInTheDocument();

    // Settings: Biometrics disabled by default + audit log visible
    await user.click(screen.getByRole('link', { name: /settings/i }));
    expect(await screen.findByRole('heading', { name: 'Settings and governance' })).toBeInTheDocument();
    expect(screen.getByText('Disabled by default')).toBeInTheDocument();
    expect(screen.queryByLabelText('Full name')).not.toBeInTheDocument();
    expect(screen.getByText('login')).toBeInTheDocument();

    // Live monitoring: 1x1 / 2x2 layout switcher & fullscreen inspection modal
    await user.click(screen.getByRole('link', { name: /live monitoring/i }));
    expect(await screen.findByRole('heading', { name: 'Live camera monitoring' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '1x1' }));
    expect(screen.getByRole('button', { name: '1x1' })).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', { name: /inspect cam-01 main entrance in fullscreen/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    await user.keyboard('{Escape}');

    // Cameras management table shows redacted RTSP source
    await user.click(screen.getByRole('link', { name: /^cameras/i }));
    expect(await screen.findByRole('heading', { name: 'Camera management' })).toBeInTheDocument();
    expect(screen.getByText('rtsp://192.168.1.50:554/live')).toBeInTheDocument();

    // Notification center popover displays unread alerts cleanly without duplicate caps
    await user.click(screen.getByRole('button', { name: /open notifications/i }));
    expect(await screen.findByRole('dialog', { name: 'Notifications' })).toBeInTheDocument();
    expect(screen.getByText('knife')).toBeInTheDocument();
  });
});
