"""Thread-safe Server-Sent Events (SSE) pub/sub event bus with bounded queues."""

from __future__ import annotations

from datetime import datetime
import json
import queue
import threading
from typing import Any


class EventBus:
    """In-process pub/sub bus with drop-oldest backpressure and clean shutdown."""

    def __init__(self, max_queue_size: int = 100) -> None:
        self._max_queue_size = max(8, int(max_queue_size))
        self._lock = threading.Lock()
        self._subscribers: dict[int, queue.Queue[dict[str, Any] | None]] = {}
        self._next_id = 1
        self._closed = False

    def subscribe(self) -> tuple[int, queue.Queue[dict[str, Any] | None]]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            sub_id = self._next_id
            self._next_id += 1
            if self._closed:
                q.put_nowait(None)
            else:
                self._subscribers[sub_id] = q
        return sub_id, q

    def unsubscribe(self, sub_id: int) -> None:
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        """Publish an event to all subscribers without blocking or evicting shutdown sentinels."""
        envelope = {
            "event": str(event_type or "message"),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "data": payload,
        }
        delivered = 0
        with self._lock:
            if self._closed:
                return 0
            for q in self._subscribers.values():
                try:
                    q.put_nowait(envelope)
                    delivered += 1
                except queue.Full:
                    try:
                        dropped = q.get_nowait()
                        if dropped is None:
                            q.put_nowait(None)
                            continue
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(envelope)
                        delivered += 1
                    except queue.Full:
                        pass
        return delivered

    def close_all(self) -> None:
        """Signal all active SSE subscribers to terminate cleanly."""
        with self._lock:
            self._closed = True
            queues = list(self._subscribers.values())
            self._subscribers.clear()
            for q in queues:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(None)
                    except (queue.Empty, queue.Full):
                        pass

    def reopen(self) -> None:
        """Reset bus state (used during restarts/tests)."""
        with self._lock:
            self._closed = False
            self._subscribers.clear()


def format_sse(event_type: str, payload: dict[str, Any], event_id: str | None = None) -> str:
    """Format a payload according to the text/event-stream wire protocol."""
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_type}")
    lines.append(f"data: {json.dumps(payload, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


event_bus = EventBus()
