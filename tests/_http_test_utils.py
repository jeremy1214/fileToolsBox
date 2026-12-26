import json
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Optional

import uvicorn


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def multipart_body(
    fields: dict[str, Any],
    files: list[tuple[str, str, bytes]],
) -> tuple[bytes, str]:
    boundary = "----FileToolsTestBoundary7MA4YWxkTrZu0gW"
    lines: list[bytes] = []
    for k, v in fields.items():
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        lines.append(f"{v}\r\n".encode())
    for field_name, filename, content in files:
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
        )
        lines.append(b"Content-Type: application/octet-stream\r\n\r\n")
        lines.append(content + b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode())
    return b"".join(lines), f"multipart/form-data; boundary={boundary}"


class LocalTestServer:
    """Minimal background Uvicorn server wrapper for testing an isolated create_app() instance."""

    def __init__(self, asgi_app: Any):
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(asgi_app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> "LocalTestServer":
        self._thread.start()
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{self.base_url}/api/health", timeout=1) as r:
                    if r.status == 200:
                        return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError(f"Test server failed to start on {self.base_url}")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)

    def __enter__(self) -> "LocalTestServer":
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.stop()

    def raw_request(
        self,
        method: str,
        path: str,
        headers: Optional[dict[str, str]] = None,
        body: Optional[bytes] = None,
        timeout: float = 10.0,
    ) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()

    def request_json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        body: Optional[bytes] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, dict[str, Any]]:
        hdrs = dict(headers or {})
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif body is None and method == "POST":
            body = b""
        status, _, raw = self.raw_request(method, path, headers=hdrs, body=body)
        text = raw.decode("utf-8", errors="replace")
        try:
            return status, json.loads(text)
        except Exception:
            return status, {"raw": text}

    def post_multipart(
        self,
        path: str,
        fields: dict[str, Any],
        files: list[tuple[str, str, bytes]],
    ) -> tuple[int, dict[str, str], bytes]:
        body, ctype = multipart_body(fields, files)
        return self.raw_request("POST", path, headers={"Content-Type": ctype}, body=body, timeout=15.0)
