import { useEffect, useId, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bell, Check } from 'lucide-react';
import { api } from '../api/client';
import { useEvents } from '../context/EventsContext';
import { StatusChip, severityLabel, severityTone } from './StatusChip';

export function NotificationCenter() {
  const { notifications, unreadCount, markAllRead, markAlertAcknowledged } = useEvents();
  const [open, setOpen] = useState(false);
  const [ackBusyId, setAckBusyId] = useState<number | null>(null);
  const [ackError, setAckError] = useState<string | null>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const popoverId = useId();
  const titleId = useId();

  useEffect(() => {
    if (!open) return;
    popoverRef.current?.focus();

    const handleOutside = (event: MouseEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEsc);
    };
  }, [open]);

  const handleAcknowledge = async (alertId: number) => {
    setAckBusyId(alertId);
    setAckError(null);
    try {
      await api.acknowledgeAlert(alertId);
      markAlertAcknowledged(alertId);
    } catch (err) {
      setAckError(err instanceof Error ? err.message : 'Unable to acknowledge alert');
    } finally {
      setAckBusyId(null);
    }
  };

  return (
    <div className="popover-anchor" ref={wrapperRef}>
      <button
        ref={triggerRef}
        type="button"
        className="btn btn--ghost btn--icon"
        aria-label={
          unreadCount > 0
            ? `Open notifications (${unreadCount} unread)`
            : 'Open notifications'
        }
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        aria-haspopup="dialog"
        onClick={() => {
          setAckError(null);
          setOpen((prev) => !prev);
        }}
      >
        <Bell size={18} strokeWidth={1.6} aria-hidden="true" />
        {unreadCount > 0 ? (
          <span className="bell-badge" aria-hidden="true">
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        ) : null}
      </button>

      {open ? (
        <div
          id={popoverId}
          ref={popoverRef}
          className="notification-popover"
          role="dialog"
          aria-labelledby={titleId}
          tabIndex={-1}
        >
          <div className="panel__header">
            <h2 id={titleId} className="panel__title">
              Notifications
            </h2>
            <div className="table-actions">
              {unreadCount > 0 ? (
                <button type="button" className="btn btn--ghost btn--sm" onClick={markAllRead}>
                  Mark read
                </button>
              ) : null}
              <Link
                to="/alerts"
                className="btn btn--sm"
                onClick={() => setOpen(false)}
              >
                All alerts
              </Link>
            </div>
          </div>

          {ackError ? (
            <div className="notice-banner notice-banner--danger" role="alert">
              <span>{ackError}</span>
            </div>
          ) : null}

          {notifications.length === 0 ? (
            <div className="state-box">
              <p className="state-box__title">No unacknowledged alerts</p>
              <p className="state-box__desc">
                New detections streamed over SSE will appear here automatically.
              </p>
            </div>
          ) : (
            <div className="notification-list">
              {notifications.map((item) => (
                <div key={item.id} className="notification-item">
                  <div className="field">
                    <div className="notification-item__head">
                      <StatusChip
                        tone={severityTone(item.severity)}
                        label={severityLabel(item.severity)}
                      />
                      <span className="panel__title">{item.title}</span>
                    </div>
                    <span className="panel__meta">{item.detail}</span>
                    <span className="panel__meta mono">{item.timestamp}</span>
                  </div>
                  {item.alertId ? (
                    <button
                      type="button"
                      className="btn btn--sm"
                      disabled={ackBusyId === item.alertId}
                      onClick={() => void handleAcknowledge(item.alertId!)}
                      aria-label={`Acknowledge alert #${item.alertId}`}
                    >
                      <Check size={14} strokeWidth={1.6} aria-hidden="true" />
                      Ack
                    </button>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
