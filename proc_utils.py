import asyncio
import os
import subprocess
from typing import Any, Callable, List, Optional

WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def kill_process_tree(pid: int) -> None:
    """Force-terminate a Windows process and all of its child encoders (e.g. FFmpeg/LibreOffice)."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                creationflags=WIN_NO_WINDOW,
                timeout=5,
            )
        except Exception:
            pass


def run_sync_command(cmd: List[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=WIN_NO_WINDOW,
        timeout=timeout,
    )


async def stream_process_lines(
    cmd: List[str],
    *,
    on_line: Callable[[str, bool], None],
    cancel_event: Optional[asyncio.Event] = None,
    process_factory: Optional[Any] = None,
    line_limit: int = 4 * 1024 * 1024,
    env: Optional[dict[str, str]] = None,
) -> int:
    """Spawn a subprocess, stream stdout/stderr UTF-8 lines, and kill its process tree on cancel."""
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError("程序已取消")

    factory = process_factory or asyncio.create_subprocess_exec
    kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "limit": line_limit,
        "creationflags": WIN_NO_WINDOW,
    }
    if env is not None:
        kwargs["env"] = env
    proc = await factory(*cmd, **kwargs)

    async def _read_stream(stream: Optional[Any], is_stderr: bool) -> None:
        if stream is None:
            return
        while True:
            try:
                raw = await stream.readline()
            except ValueError:
                # Skip overlong single line (> line_limit) without aborting the process.
                continue
            if not raw:
                break
            text = raw.decode("utf-8", errors="replace").strip()
            if text:
                on_line(text, is_stderr)

    reader_tasks = [
        asyncio.create_task(_read_stream(proc.stdout, False)),
        asyncio.create_task(_read_stream(proc.stderr, True)),
    ]

    async def _terminate_proc() -> None:
        if proc.returncode is None:
            await asyncio.to_thread(kill_process_tree, proc.pid)
            try:
                proc.kill()
            except OSError:
                pass
        for rt in reader_tasks:
            if not rt.done():
                rt.cancel()

    async def _watch_cancel() -> None:
        assert cancel_event is not None
        await cancel_event.wait()
        await _terminate_proc()

    watcher = asyncio.create_task(_watch_cancel()) if cancel_event is not None else None
    try:
        await asyncio.gather(*reader_tasks, return_exceptions=True)
        returncode = await proc.wait()
    except asyncio.CancelledError:
        await _terminate_proc()
        await asyncio.gather(*reader_tasks, return_exceptions=True)
        raise
    finally:
        if watcher and not watcher.done():
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass

    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError("程序已取消")

    return int(returncode)
