from __future__ import annotations

import asyncio
import threading


class JournalEventHub:
    def __init__(self, *, queue_size: int = 64) -> None:
        self.queue_size = max(1, int(queue_size))
        self._lock = threading.Lock()
        self._subscribers: dict[
            int,
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict]],
        ] = {}

    def subscribe(
        self,
        loop: asyncio.AbstractEventLoop,
    ) -> asyncio.Queue[dict]:
        subscriber: asyncio.Queue[dict] = asyncio.Queue(
            maxsize=self.queue_size
        )
        with self._lock:
            self._subscribers[id(subscriber)] = (loop, subscriber)
        return subscriber

    def unsubscribe(self, subscriber: asyncio.Queue[dict]) -> None:
        with self._lock:
            self._subscribers.pop(id(subscriber), None)

    def publish(self, event: dict) -> None:
        with self._lock:
            subscribers = list(self._subscribers.items())
        dropped = []
        for subscriber_id, (loop, subscriber) in subscribers:
            if loop.is_closed():
                dropped.append(subscriber_id)
                continue
            loop.call_soon_threadsafe(
                self._put_nowait,
                subscriber_id,
                subscriber,
                event,
            )
        if dropped:
            with self._lock:
                for subscriber_id in dropped:
                    self._subscribers.pop(subscriber_id, None)

    def _put_nowait(
        self,
        subscriber_id: int,
        subscriber: asyncio.Queue[dict],
        event: dict,
    ) -> None:
        try:
            subscriber.put_nowait(event)
        except asyncio.QueueFull:
            with self._lock:
                self._subscribers.pop(subscriber_id, None)
