import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

TERMINAL_STATUSES = frozenset({"done", "partial", "failed", "cancelled"})


@dataclass
class _JobEntry:
    job_id: str
    snapshot: Dict[str, Any]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: List[asyncio.Queue] = field(default_factory=list)
    task: Optional[asyncio.Task] = None
    finished_at: Optional[float] = None
    on_evict: Optional[Callable[[], None]] = None


class JobHandle:
    """Runner-facing handle to publish snapshots and observe cancellation."""

    def __init__(self, hub: "JobHub", entry: _JobEntry):
        self._hub = hub
        self._entry = entry

    @property
    def job_id(self) -> str:
        return self._entry.job_id

    @property
    def cancel_event(self) -> asyncio.Event:
        return self._entry.cancel_event

    def publish(self, snapshot: Dict[str, Any]) -> None:
        self._hub._publish_entry(self._entry, snapshot)

    def finish(self, snapshot: Dict[str, Any]) -> None:
        self._entry.finished_at = time.time()
        self._hub._publish_entry(self._entry, snapshot)


class JobHub:
    """Deep async job runtime: registry, drop-oldest pub/sub, SSE heartbeat, TTL reaper, shutdown."""

    def __init__(
        self,
        ttl_seconds: float = 1800.0,
        reaper_interval: Optional[float] = None,
        heartbeat_seconds: float = 15.0,
    ):
        self.ttl_seconds = float(ttl_seconds)
        self._reaper_interval = (
            float(reaper_interval)
            if reaper_interval is not None
            else min(60.0, max(0.05, self.ttl_seconds / 2.0))
        )
        self._heartbeat_seconds = float(heartbeat_seconds)
        self._entries: Dict[str, _JobEntry] = {}
        self._reaper_task: Optional[asyncio.Task] = None

    def _evict_expired(self) -> None:
        now = time.time()
        expired = [
            jid
            for jid, entry in list(self._entries.items())
            if entry.finished_at is not None and (now - entry.finished_at) > self.ttl_seconds
        ]
        for jid in expired:
            entry = self._entries.pop(jid, None)
            if entry and entry.on_evict:
                try:
                    entry.on_evict()
                except Exception:
                    pass

    def _ensure_reaper(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            return

        async def _reaper_loop() -> None:
            try:
                while True:
                    await asyncio.sleep(self._reaper_interval)
                    self._evict_expired()
            except asyncio.CancelledError:
                return

        self._reaper_task = asyncio.create_task(_reaper_loop())

    def _publish_entry(self, entry: _JobEntry, snapshot: Dict[str, Any]) -> None:
        entry.snapshot = snapshot
        for q in list(entry.subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(snapshot)
            except asyncio.QueueFull:
                pass

    def submit(
        self,
        job_id: str,
        initial_snapshot: Dict[str, Any],
        runner: Callable[[JobHandle], Awaitable[None]],
        on_evict: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        self._evict_expired()
        entry = _JobEntry(job_id=job_id, snapshot=initial_snapshot, on_evict=on_evict)
        self._entries[job_id] = entry
        handle = JobHandle(self, entry)

        async def _run() -> None:
            try:
                await runner(handle)
            finally:
                if entry.finished_at is None:
                    entry.finished_at = time.time()

        entry.task = asyncio.create_task(_run())
        self._ensure_reaper()
        return entry.snapshot

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        entry = self._entries.get(job_id)
        return entry.snapshot if entry else None

    def cancel(
        self,
        job_id: str,
        on_cancel: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        entry = self._entries.get(job_id)
        if not entry:
            return None
        entry.cancel_event.set()
        snap = entry.snapshot
        if on_cancel is not None and snap.get("status") not in TERMINAL_STATUSES:
            snap = on_cancel(snap)
        self._publish_entry(entry, snap)
        return entry.snapshot

    async def wait(self, job_id: str) -> None:
        entry = self._entries.get(job_id)
        if entry and entry.task:
            await entry.task

    async def subscribe(self, job_id: str) -> AsyncIterator[Dict[str, Any]]:
        entry = self._entries.get(job_id)
        if not entry:
            return
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        entry.subscribers.append(q)
        try:
            snap = entry.snapshot
            yield snap
            if snap.get("status") in TERMINAL_STATUSES:
                return
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=self._heartbeat_seconds)
                    yield event
                    if event.get("status") in TERMINAL_STATUSES:
                        return
                except asyncio.TimeoutError:
                    cur = entry.snapshot
                    yield cur
                    if cur.get("status") in TERMINAL_STATUSES:
                        return
        finally:
            if q in entry.subscribers:
                entry.subscribers.remove(q)

    async def shutdown(self, timeout: float = 5.0) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
            try:
                await self._reaper_task
            except asyncio.CancelledError:
                pass
        self._reaper_task = None

        tasks: List[asyncio.Task] = []
        for entry in list(self._entries.values()):
            entry.cancel_event.set()
            if entry.task is not None and not entry.task.done():
                tasks.append(entry.task)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
            except asyncio.TimeoutError:
                for t in tasks:
                    if not t.done():
                        t.cancel()

        for entry in list(self._entries.values()):
            if entry.on_evict:
                try:
                    entry.on_evict()
                except Exception:
                    pass
        self._entries.clear()
