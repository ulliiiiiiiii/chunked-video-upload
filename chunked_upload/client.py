"""Upload a file from the command line: SHA-256 announced at the start, pieces in order, resumable."""

from __future__ import annotations

import hashlib
import http.client
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from .store import READ_BLOCK


class ClientError(RuntimeError):
    pass


class Client:
    def __init__(self, base_url: str, token: str = "", timeout: float = 120) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ClientError(f"not an http(s) address: {base_url}")
        self.parts, self.token, self.timeout = parts, token, timeout

    def _connection(self):
        cls = http.client.HTTPSConnection if self.parts.scheme == "https" else http.client.HTTPConnection
        return cls(self.parts.hostname, self.parts.port, timeout=self.timeout)

    def call(self, method: str, path: str, body: bytes | None = None, ctype: str = "application/json"):
        headers = {"Content-Type": ctype} | ({"Authorization": f"Bearer {self.token}"} if self.token else {})
        conn = self._connection()
        try:
            conn.request(method, self.parts.path.rstrip("/") + path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            try:
                return resp.status, json.loads(data or b"{}")
            except ValueError:  # a proxy's error page instead of JSON
                return resp.status, {"error": f"HTTP {resp.status} without a JSON answer"}
        finally:
            conn.close()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(READ_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def upload(path: Path, client: Client, upload_id: str = "", retries: int = 5, progress=print) -> dict:
    """Upload `path`; with `upload_id`, continue an upload that broke off. Returns the server's final state."""
    size = path.stat().st_size
    if upload_id:
        status, state = client.call("GET", f"/uploads/{upload_id}")
        if status != 200:
            raise ClientError(state.get("error", f"HTTP {status}"))
        chunk_size, index = state["chunk_size"], state["next_index"]
    else:
        body = json.dumps({"size": size, "name": path.name, "sha256": file_sha256(path)}).encode()
        status, state = client.call("POST", "/uploads", body)
        if status != 201:
            raise ClientError(state.get("error", f"HTTP {status}"))
        upload_id, chunk_size, index = state["id"], state["chunk_size"], 0
    progress(f"upload {upload_id}: {size} bytes in pieces of {chunk_size}")
    tries = conflicts = 0
    with path.open("rb") as f:
        while index * chunk_size < size:
            f.seek(index * chunk_size)
            piece = f.read(chunk_size)
            try:
                status, state = client.call("PUT", f"/uploads/{upload_id}/chunks/{index}", piece,
                                            "application/octet-stream")
            except (OSError, http.client.HTTPException) as exc:
                status, state = 0, {"error": type(exc).__name__}
            if status == 200:
                index, tries, conflicts = state["next_index"], 0, 0
                progress(f"  {state['received']} of {size} bytes")
            elif status == 409 and "expected" in state and conflicts < 10:
                index, conflicts = state["expected"], conflicts + 1  # the server knows which piece comes next
            else:
                tries += 1
                if tries > retries:
                    raise ClientError(f"piece {index}: {state.get('error', f'HTTP {status}')}")
                time.sleep(min(30, 2 ** tries))
                if "expected" in state:
                    index = state["expected"]
    status, state = client.call("POST", f"/uploads/{upload_id}/finish")
    if status != 200:
        raise ClientError(state.get("error", f"HTTP {status}"))
    return state
