"""In-process change feed for Server-Sent Events.

Writers (the agent's worker threads, HTTP handlers, the follow-up worker) call `publish()` whenever persisted
state changes. Each connected browser holds a `Subscriber` whose asyncio queue lives on the server's event loop;
`publish()` hands events over with `call_soon_threadsafe`, so it is safe from any thread and never blocks.

Events carry only *what* changed (kind + case id or recipient), never the data itself. The browser re-fetches
through the normal REST endpoints, which apply RBAC, so the stream cannot leak anything a user may not see.
"""
import asyncio
import itertools
import threading
from dataclasses import dataclass, field

QUEUE_SIZE = 512


@dataclass(eq=False)
class Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    overflowed: bool = False  # the client missed events and must re-sync everything


class EventBus:
    def __init__(self) -> None:
        self._subs: set[Subscriber] = set()
        self._lock = threading.Lock()
        self._seq = itertools.count(1)

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscriber:
        sub = Subscriber(loop)
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, kind: str, case_id: int | None = None, recipient: str | None = None) -> None:
        event = {"seq": next(self._seq), "kind": kind, "case_id": case_id, "recipient": recipient}
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(_deliver, sub, event)
            except RuntimeError:  # the subscriber's loop is closed: drop it
                self.unsubscribe(sub)


def _deliver(sub: Subscriber, event: dict) -> None:
    try:
        sub.queue.put_nowait(event)
    except asyncio.QueueFull:
        sub.overflowed = True


bus = EventBus()


def publish(kind: str, case_id: int | None = None, recipient: str | None = None) -> None:
    bus.publish(kind, case_id, recipient)
