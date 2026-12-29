import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { api } from '../api/client';
import type { AlertItem, LiveCameraStatusEvent, LiveHealthEvent } from '../types/api';
import { useAuth } from './AuthContext';

export type SseConnectionState = 'offline' | 'connecting' | 'live' | 'reconnecting';

export interface NotificationEntry {
  id: string;
  alertId?: number;
  title: string;
  detail: string;
  severity: string;
  timestamp: string;
  read: boolean;
}

interface EventsContextValue {
  connectionState: SseConnectionState;
  notifications: NotificationEntry[];
  unreadCount: number;
  cameraOverrides: Record<string, LiveCameraStatusEvent>;
  latestHealth: LiveHealthEvent | null;
  lastAlertEvent: AlertItem | null;
  lastAcknowledgedId: number | null;
  markAllRead: () => void;
  markAlertAcknowledged: (alertId: number) => void;
  clearCameraOverrides: () => void;
  clearHealthOverride: () => void;
  refreshUnreadAlerts: () => Promise<void>;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object';
}

const EventsContext = createContext<EventsContextValue | null>(null);

export function EventsProvider({ children }: { children: React.ReactNode }) {
  const { status, refreshConfig } = useAuth();
  const [connectionState, setConnectionState] = useState<SseConnectionState>('offline');
  const [notifications, setNotifications] = useState<NotificationEntry[]>([]);
  const [serverUnreadTotal, setServerUnreadTotal] = useState<number>(0);
  const [cameraOverrides, setCameraOverrides] = useState<Record<string, LiveCameraStatusEvent>>({});
  const [latestHealth, setLatestHealth] = useState<LiveHealthEvent | null>(null);
  const [lastAlertEvent, setLastAlertEvent] = useState<AlertItem | null>(null);
  const [lastAcknowledgedId, setLastAcknowledgedId] = useState<number | null>(null);
  const retryDelayRef = useRef(1500);
  const unreadSeqRef = useRef(0);
  const seenSseIdsRef = useRef<Set<string>>(new Set());

  const refreshUnreadAlerts = useCallback(async () => {
    if (status !== 'authenticated') return;
    const reqId = ++unreadSeqRef.current;
    try {
      const res = await api.getAlerts({ limit: 15, unacknowledged: true });
      if (reqId !== unreadSeqRef.current) return;
      setServerUnreadTotal(res.total);
      seenSseIdsRef.current = new Set(res.alerts.map((alert) => `alert-${alert.id}`));
      setNotifications(
        res.alerts.map((alert) => ({
          id: `alert-${alert.id}`,
          alertId: alert.id,
          title: alert.label,
          detail: `${alert.camera_name}, ${Number(alert.confidence || 0).toFixed(1)}% confidence`,
          severity: alert.severity,
          timestamp: alert.timestamp,
          read: false,
        })),
      );
    } catch {
      // Handled by auth/network boundary
    }
  }, [status]);

  useEffect(() => {
    if (status !== 'authenticated') {
      unreadSeqRef.current += 1;
      retryDelayRef.current = 1500;
      seenSseIdsRef.current.clear();
      setConnectionState('offline');
      setNotifications([]);
      setServerUnreadTotal(0);
      setCameraOverrides({});
      setLatestHealth(null);
      setLastAlertEvent(null);
      setLastAcknowledgedId(null);
      return;
    }

    void refreshUnreadAlerts();

    if (typeof EventSource === 'undefined') {
      setConnectionState('offline');
      return;
    }

    let cancelled = false;
    let source: EventSource | null = null;
    let reconnectTimer: number | null = null;

    const closeSource = () => {
      if (source) {
        source.close();
        source = null;
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = () => {
      if (cancelled) return;
      setConnectionState((prev) => (prev === 'offline' ? 'connecting' : 'reconnecting'));
      source = new EventSource('/api/events', { withCredentials: true });

      source.addEventListener('connected', () => {
        if (cancelled) return;
        retryDelayRef.current = 1500;
        setConnectionState('live');
      });

      source.addEventListener('alert', (evt) => {
        if (cancelled) return;
        try {
          const raw: unknown = JSON.parse((evt as MessageEvent).data);
          if (!isObject(raw) || typeof raw.id !== 'number' || typeof raw.label !== 'string') {
            return;
          }
          const payload: AlertItem = {
            id: raw.id,
            camera_name: typeof raw.camera_name === 'string' ? raw.camera_name : 'Unknown',
            label: raw.label,
            confidence: typeof raw.confidence === 'number' ? raw.confidence : 0,
            alert_type: typeof raw.alert_type === 'string' ? raw.alert_type : 'detection',
            severity: typeof raw.severity === 'string' ? raw.severity : 'LOW',
            person_name: typeof raw.person_name === 'string' ? raw.person_name : null,
            footage_path: typeof raw.footage_path === 'string' ? raw.footage_path : null,
            snapshot_path: typeof raw.snapshot_path === 'string' ? raw.snapshot_path : null,
            footage_id: typeof raw.footage_id === 'number' ? raw.footage_id : null,
            timestamp: typeof raw.timestamp === 'string' ? raw.timestamp : '',
            acknowledged: 0,
          };
          setLastAlertEvent(payload);
          const entryId = `alert-${payload.id}`;
          if (!seenSseIdsRef.current.has(entryId)) {
            seenSseIdsRef.current.add(entryId);
            if (seenSseIdsRef.current.size > 200) {
              const oldest = seenSseIdsRef.current.values().next().value;
              if (oldest) seenSseIdsRef.current.delete(oldest);
            }
            setServerUnreadTotal((count) => count + 1);
          }
          setNotifications((prev) => {
            if (prev.some((item) => item.id === entryId)) {
              return prev;
            }
            const next: NotificationEntry = {
              id: entryId,
              alertId: payload.id,
              title: payload.label,
              detail: `${payload.camera_name}, ${payload.confidence.toFixed(1)}% confidence`,
              severity: payload.severity,
              timestamp: payload.timestamp,
              read: false,
            };
            return [next, ...prev].slice(0, 30);
          });
        } catch {
          // Ignore malformed SSE payload
        }
      });

      source.addEventListener('camera_status', (evt) => {
        if (cancelled) return;
        try {
          const raw: unknown = JSON.parse((evt as MessageEvent).data);
          if (!isObject(raw) || typeof raw.camera_name !== 'string') return;
          const payload: LiveCameraStatusEvent = {
            camera_name: raw.camera_name,
            enabled: typeof raw.enabled === 'boolean' ? raw.enabled : true,
            status: typeof raw.status === 'string' ? raw.status : 'offline',
            fps: typeof raw.fps === 'number' ? raw.fps : undefined,
            ai_fps: typeof raw.ai_fps === 'number' ? raw.ai_fps : undefined,
            last_error:
              typeof raw.last_error === 'string' || raw.last_error === null
                ? raw.last_error
                : undefined,
          };
          setCameraOverrides((prev) => ({
            ...prev,
            [payload.camera_name]: {
              ...prev[payload.camera_name],
              ...payload,
            },
          }));
        } catch {
          // Ignore malformed SSE payload
        }
      });

      source.addEventListener('health', (evt) => {
        if (cancelled) return;
        try {
          const raw: unknown = JSON.parse((evt as MessageEvent).data);
          if (!isObject(raw) || typeof raw.engine_status !== 'string') return;
          setLatestHealth({
            engine_status: raw.engine_status,
            fps: typeof raw.fps === 'number' ? raw.fps : undefined,
            ai_fps: typeof raw.ai_fps === 'number' ? raw.ai_fps : undefined,
            cameras_online:
              typeof raw.cameras_online === 'number' ? raw.cameras_online : undefined,
          });
        } catch {
          // Ignore malformed SSE payload
        }
      });

      source.onerror = () => {
        if (cancelled) return;
        closeSource();
        setConnectionState('reconnecting');
        const delay = retryDelayRef.current;
        retryDelayRef.current = Math.min(retryDelayRef.current * 1.6, 15000);
        reconnectTimer = window.setTimeout(async () => {
          if (cancelled) return;
          try {
            const auth = await api.getAuthStatus();
            if (cancelled) return;
            if (!auth.authenticated && auth.auth_required) {
              await refreshConfig();
              return;
            }
          } catch {
            // Backend temporarily unreachable; keep bounded retry
          }
          if (!cancelled) {
            connect();
          }
        }, delay);
      };
    };

    connect();

    return () => {
      cancelled = true;
      closeSource();
      setConnectionState('offline');
    };
  }, [status, refreshConfig, refreshUnreadAlerts]);

  const markAllRead = useCallback(() => {
    setNotifications((prev) => prev.map((item) => ({ ...item, read: true })));
    setServerUnreadTotal(0);
  }, []);

  const markAlertAcknowledged = useCallback((alertId: number) => {
    setLastAcknowledgedId(alertId);
    setNotifications((prev) => prev.filter((item) => item.alertId !== alertId));
    setServerUnreadTotal((count) => Math.max(0, count - 1));
  }, []);

  const clearCameraOverrides = useCallback(() => {
    setCameraOverrides({});
  }, []);

  const clearHealthOverride = useCallback(() => {
    setLatestHealth(null);
  }, []);

  const unreadCount = useMemo(() => {
    const localUnread = notifications.filter((item) => !item.read).length;
    return Math.max(localUnread, serverUnreadTotal);
  }, [notifications, serverUnreadTotal]);

  const value = useMemo(
    () => ({
      connectionState,
      notifications,
      unreadCount,
      cameraOverrides,
      latestHealth,
      lastAlertEvent,
      lastAcknowledgedId,
      markAllRead,
      markAlertAcknowledged,
      clearCameraOverrides,
      clearHealthOverride,
      refreshUnreadAlerts,
    }),
    [
      connectionState,
      notifications,
      unreadCount,
      cameraOverrides,
      latestHealth,
      lastAlertEvent,
      lastAcknowledgedId,
      markAllRead,
      markAlertAcknowledged,
      clearCameraOverrides,
      clearHealthOverride,
      refreshUnreadAlerts,
    ],
  );

  return <EventsContext.Provider value={value}>{children}</EventsContext.Provider>;
}

export function useEvents(): EventsContextValue {
  const ctx = useContext(EventsContext);
  if (!ctx) {
    throw new Error('useEvents must be used within EventsProvider');
  }
  return ctx;
}
