import asyncio
import unittest

from job_runtime import JobHandle, JobHub


class TestJobHub(unittest.IsolatedAsyncioTestCase):
    async def test_queue_overflow_drops_oldest_and_preserves_terminal_snapshot(self):
        hub = JobHub(ttl_seconds=60.0, heartbeat_seconds=5.0)
        subscribed = asyncio.Event()

        async def _runner(handle: JobHandle) -> None:
            await subscribed.wait()
            for pct in range(1, 100):
                handle.publish({"job_id": handle.job_id, "status": "running", "percent": pct})
            handle.finish({"job_id": handle.job_id, "status": "done", "percent": 100})

        hub.submit("j1", {"job_id": "j1", "status": "queued", "percent": 0}, _runner)

        events = []

        async def _consume() -> None:
            agen = hub.subscribe("j1")
            first = await agen.__anext__()
            events.append(first)
            subscribed.set()
            # Let runner finish bursting 100 events into the 64-slot queue before draining
            await hub.wait("j1")
            async for ev in agen:
                events.append(ev)

        await asyncio.wait_for(_consume(), timeout=2.0)
        self.assertEqual(events[-1]["status"], "done")
        self.assertEqual(events[-1]["percent"], 100)
        await hub.shutdown()

    async def test_periodic_reaper_evicts_expired_jobs_without_new_submit(self):
        hub = JobHub(ttl_seconds=0.08, reaper_interval=0.03)
        evicted = []

        async def _runner(handle: JobHandle) -> None:
            handle.finish({"job_id": handle.job_id, "status": "done"})

        hub.submit(
            "j_exp",
            {"job_id": "j_exp", "status": "queued"},
            _runner,
            on_evict=lambda: evicted.append("j_exp"),
        )
        await hub.wait("j_exp")
        await asyncio.sleep(0.22)
        self.assertIsNone(hub.get("j_exp"))
        self.assertEqual(evicted, ["j_exp"])
        await hub.shutdown()

    async def test_heartbeat_emits_current_snapshot_on_timeout(self):
        hub = JobHub(ttl_seconds=60.0, heartbeat_seconds=0.05)
        release = asyncio.Event()

        async def _runner(handle: JobHandle) -> None:
            handle.publish({"job_id": handle.job_id, "status": "running"})
            await release.wait()
            handle.finish({"job_id": handle.job_id, "status": "done"})

        hub.submit("j_hb", {"job_id": "j_hb", "status": "queued"}, _runner)
        seen = []
        async for ev in hub.subscribe("j_hb"):
            seen.append(ev["status"])
            if len(seen) >= 3:
                release.set()
        self.assertIn("running", seen)
        self.assertEqual(seen[-1], "done")
        await hub.shutdown()

    async def test_cancel_and_shutdown_run_cleanup_hooks(self):
        hub = JobHub(ttl_seconds=60.0)
        started = asyncio.Event()
        cleaned = []

        async def _runner(handle: JobHandle) -> None:
            handle.publish({"job_id": handle.job_id, "status": "running"})
            started.set()
            await handle.cancel_event.wait()
            handle.finish({"job_id": handle.job_id, "status": "cancelled"})

        hub.submit(
            "j_can",
            {"job_id": "j_can", "status": "queued"},
            _runner,
            on_evict=lambda: cleaned.append("j_can"),
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        snap = hub.cancel("j_can", on_cancel=lambda s: {**s, "message": "cancelling"})
        self.assertEqual(snap["message"], "cancelling")
        await hub.wait("j_can")
        self.assertEqual(hub.get("j_can")["status"], "cancelled")

        await hub.shutdown()
        self.assertIsNone(hub.get("j_can"))
        self.assertEqual(cleaned, ["j_can"])


if __name__ == "__main__":
    unittest.main()
