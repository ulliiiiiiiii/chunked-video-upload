"""Uploads in pieces, on disk: one data file and one small JSON state file per upload, no database.

Pieces arrive strictly in order. Every piece except the last has exactly the agreed size, so the next expected
piece is always `received // chunk_size`: a client that lost track (a dropped connection, a reload) asks for the
state or gets 409 with the expected index and continues there. A piece that breaks off halfway is cut away again,
so the file never holds half a piece. At the end the server checks the whole file: optionally against the SHA-256
the client announced, and with ffprobe that it is a playable video."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .probe import probe_video

MIB = 1024 * 1024
READ_BLOCK = MIB
SUFFIXES = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
ID = re.compile(r"[0-9a-f]{32}")
SHA256 = re.compile(r"[0-9a-f]{64}")


class UploadError(Exception):
    """A request that cannot be served, with the HTTP status and extra fields for the answer."""

    def __init__(self, status: int, message: str, **extra) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


@dataclass
class Upload:
    id: str
    name: str
    size: int
    chunk_size: int
    received: int = 0
    state: str = "uploading"  # uploading, ready, failed
    sha256_expected: str = ""
    file: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def next_index(self) -> int:
        """The piece to send next; once everything is there, the number of pieces (the last may be short)."""
        return -(-self.received // self.chunk_size)

    def public(self) -> dict:
        data = asdict(self)
        data.pop("sha256_expected")
        data["next_index"] = self.next_index
        return data


class Store:
    def __init__(self, root: Path, chunk_size: int = 50 * MIB, max_size: int = 4096 * MIB,
                 suffixes: tuple[str, ...] = SUFFIXES, probe: Callable[[Path], dict | None] = probe_video) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.chunk_size = chunk_size
        self.max_size = max_size
        self.suffixes = suffixes
        self.probe = probe

    # ------------------------------------------------------------------ files and state

    def _state_path(self, upload_id: str) -> Path:
        if not ID.fullmatch(upload_id or ""):
            raise UploadError(404, "No such upload.")
        return self.root / f"{upload_id}.json"

    def _part(self, upload: Upload) -> Path:
        return self.root / f"{upload.id}.part"

    @contextmanager
    def _locked(self, upload_id: str):
        """The upload's state under an exclusive lock, also across processes; written back when the block ends."""
        path = self._state_path(upload_id)
        try:
            handle = path.open("r+", encoding="utf-8")
        except FileNotFoundError:
            raise UploadError(404, "No such upload.") from None
        with handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            upload = Upload(**json.load(handle))
            try:
                yield upload
            finally:  # also after an error: a failed check must be remembered
                handle.seek(0)
                handle.truncate()
                json.dump(asdict(upload), handle)
                handle.flush()
                os.fsync(handle.fileno())

    def get(self, upload_id: str) -> Upload:
        try:
            return Upload(**json.loads(self._state_path(upload_id).read_text(encoding="utf-8")))
        except FileNotFoundError:
            raise UploadError(404, "No such upload.") from None

    # ------------------------------------------------------------------ the three steps

    def start(self, size, name: str = "", sha256: str = "") -> Upload:
        try:
            size = int(size)
        except (TypeError, ValueError):
            raise UploadError(400, "size must be a number of bytes.") from None
        if size <= 0:
            raise UploadError(400, "The file is empty.")
        if size > self.max_size:
            raise UploadError(413, f"The file is too large; the limit is {self.max_size // MIB} MB.",
                              max_size=self.max_size)
        sha256 = str(sha256 or "").lower()
        if sha256 and not SHA256.fullmatch(sha256):
            raise UploadError(400, "sha256 must be 64 hexadecimal characters.")
        name = Path(str(name or "video.mp4").replace("\\", "/")).name[:200] or "video.mp4"
        upload = Upload(id=uuid.uuid4().hex, name=name, size=size, chunk_size=self.chunk_size,
                        sha256_expected=sha256)
        self._part(upload).touch()
        state = self._state_path(upload.id)
        tmp = state.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(upload)), encoding="utf-8")
        os.replace(tmp, state)  # the state file appears complete or not at all
        return upload

    def put(self, upload_id: str, index: int, read: Callable[[int], bytes], length: int) -> Upload:
        """Append piece `index` of `length` bytes, read from `read(n)`."""
        with self._locked(upload_id) as upload:
            if upload.state != "uploading":
                raise UploadError(409, "This upload is already finished.", state=upload.state)
            if index != upload.next_index:
                raise UploadError(409, "Piece out of order.", expected=upload.next_index, received=upload.received)
            if length > upload.chunk_size:
                raise UploadError(413, "Piece larger than the chunk size.", chunk_size=upload.chunk_size)
            if upload.received + length > upload.size:
                raise UploadError(400, "More data than announced.", received=upload.received)
            if length != upload.chunk_size and upload.received + length != upload.size:
                raise UploadError(400, "Only the last piece may be shorter than the chunk size.",
                                  chunk_size=upload.chunk_size)
            part = self._part(upload)
            rest = length
            with part.open("r+b") as f:
                f.seek(upload.received)
                f.truncate()  # whatever an earlier crash left behind the confirmed data goes
                try:
                    while rest > 0:
                        block = read(min(READ_BLOCK, rest))
                        if not block:
                            break
                        f.write(block)
                        rest -= len(block)
                    f.flush()
                    os.fsync(f.fileno())
                except BaseException:  # reading or writing failed halfway: back to the confirmed data
                    f.truncate(upload.received)
                    raise
            if rest > 0:  # the connection broke off: drop the half piece, the client sends it again
                os.truncate(part, upload.received)
                raise UploadError(400, "Piece incomplete, please send it again.", expected=upload.next_index)
            upload.received += length
            return upload

    def finish(self, upload_id: str) -> Upload:
        """Check the complete file and make it available. Calling it again after success returns the same result."""
        with self._locked(upload_id) as upload:
            if upload.state == "ready":
                return upload
            if upload.state != "uploading" or upload.received != upload.size:
                raise UploadError(409, "Upload incomplete.", received=upload.received, size=upload.size)
            part = self._part(upload)
            digest = sha256_of(part)
            if upload.sha256_expected and digest != upload.sha256_expected:
                self._fail(upload, part)
                raise UploadError(422, "The file arrived changed: its SHA-256 differs from the announced one.",
                                  sha256=digest)
            info = self.probe(part)
            if info is None:
                self._fail(upload, part)
                raise UploadError(422, "This is not a playable video.")
            suffix = Path(upload.name).suffix.lower()
            final = self.root / f"{upload.id}{suffix if suffix in self.suffixes else '.mp4'}"
            os.replace(part, final)
            upload.file, upload.state, upload.meta = final.name, "ready", {**info, "sha256": digest}
            return upload

    def cleanup(self, max_age_s: float, now: float | None = None) -> list[str]:
        """Remove uploads that were never finished, or failed, and saw no activity for `max_age_s` seconds."""
        now = now or time.time()
        removed = []
        for state in self.root.glob("*.json"):
            try:
                upload = Upload(**json.loads(state.read_text(encoding="utf-8")))
                idle = now - max(state.stat().st_mtime, self._part(upload).stat().st_mtime
                                 if self._part(upload).exists() else 0)
            except (OSError, ValueError, TypeError):
                continue
            if upload.state != "ready" and idle > max_age_s:
                self._part(upload).unlink(missing_ok=True)
                state.unlink(missing_ok=True)
                removed.append(upload.id)
        return removed

    def _fail(self, upload: Upload, part: Path) -> None:
        upload.state = "failed"
        part.unlink(missing_ok=True)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(READ_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()
