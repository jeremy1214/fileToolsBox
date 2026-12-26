# FilesTools

A Windows local-only file processing toolkit combining PDF manipulation, universal file conversion, and YouTube downloading without cloud uploads.

## Language

### Core Workflows

**Conversion Job**:
An asynchronous batch operation that accepts one or more uploaded source files, converts each through the **Filee Engine** to a target extension, and delivers results via **Browser Download** or **Local Folder Output**.
_Avoid_: Task, batch, convert request

**Download Job**:
An asynchronous operation that fetches a single video, audio track, or playlist from a URL through the **YouTube Engine** directly into a local output directory.
_Avoid_: Fetch task, yt task

**PDF Operation**:
A synchronous, in-memory transformation on PDF or image bytes (inspect, merge, split, unlock, compress, or images-to-PDF) returning a result artifact directly to the caller.
_Avoid_: PDF endpoint, PDF handler

### Output & Delivery

**Browser Download**:
A **Conversion Job** delivery mode where output files stay in temporary job storage until downloaded through the browser (single file directly, multiple files bundled as a ZIP archive).
_Avoid_: Download mode, HTTP download

**Local Folder Output**:
A delivery mode that writes completed files directly into a user-chosen Windows directory, disambiguating filename collisions with numeric suffixes (`_1`, `_2`) so existing files are never overwritten.
_Avoid_: Disk mode, folder save

**Job Snapshot**:
An immutable point-in-time status payload representing a **Conversion Job** or **Download Job** (progress, per-file status, messages, output paths, and errors) sent over SSE or polled via HTTP.
_Avoid_: Job state dict, event payload

### External Engines

**Filee Engine**:
The local `filee-cli` executable (bundled Portable edition or system install) responsible for format discovery and 250+ format conversions.
_Avoid_: Converter backend, filee wrapper

**YouTube Engine**:
The local `yt-dlp` CLI paired with bundled `imageio-ffmpeg` responsible for media download, stream merging, and audio extraction.
_Avoid_: Downloader backend, yt wrapper
