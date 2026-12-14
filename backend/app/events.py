"""In-process broadcaster for live updates (Server-Sent Events). Run uvicorn with ONE worker."""
import asyncio
import json
import threading


class Broadcaster:
    def __init__(self):
        self._subs: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def bind(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        with self._lock:
            self._subs.discard(q)

    def _deliver(self, msg: str):
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass  # a stalled client reloads the full state when it reconnects

    def publish(self, event: dict):
        """Safe to call from any thread."""
        msg = json.dumps(event, ensure_ascii=False)
        if self._loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._deliver(msg)
        else:
            self._loop.call_soon_threadsafe(self._deliver, msg)


bus = Broadcaster()
