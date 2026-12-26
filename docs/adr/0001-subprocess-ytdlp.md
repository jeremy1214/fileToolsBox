# Run yt-dlp in an isolated subprocess instead of in-process Python import

`FilesTools` lets users click "Update yt-dlp" in the web UI while the local FastAPI server is running, and lets users cancel active downloads mid-flight. We execute `yt-dlp` via `sys.executable -m yt_dlp` in an isolated subprocess instead of importing `yt_dlp.YoutubeDL` in-process, so self-updates take effect on the very next status check or download without restarting the server and cancellation terminates the entire process tree (including any child FFmpeg merge).

## Considered Options

- **Keep in-process `yt_dlp.YoutubeDL` + `sys.modules` purge after `pip install -U yt-dlp`**: Avoids parsing CLI progress templates, but purging and reloading a large multi-submodule Python package in-process is brittle and still cannot interrupt a blocked FFmpeg merge immediately.
- **Subprocess `sys.executable -m yt_dlp` (chosen)**: Matches how **Filee Engine** already spawns CLI processes with Windows `CREATE_NO_WINDOW` and `taskkill /F /T /PID`, guarantees fresh code after every `pip` upgrade, and gives one clean subprocess seam for testing.

## Consequences

- `YtService` parses structured progress lines (`--progress-template`) and final output paths (`--print after_move:...`) from subprocess stdout instead of Python `progress_hooks` dicts.
- `YtJobManager` awaits an async subprocess directly with an `asyncio.Event` rather than bridging a worker thread via `threading.Event` and `loop.call_soon_threadsafe`.
