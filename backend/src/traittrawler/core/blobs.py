"""SHA-256 content-addressed artifact store for PDFs, figure crops, and OCR blobs."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StoredBlob:
    sha256: str
    relpath: str
    abspath: Path
    size_bytes: int
    already_existed: bool


class BlobStore:
    """Content-addressed local blob store preventing mislabeled/duplicate PDFs."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def sha256_bytes(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def sha256_file(path: Path | str) -> str:
        h = hashlib.sha256()
        with Path(path).open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def _relpath(self, sha256: str, suffix: str) -> str:
        clean_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        return f"sha256/{sha256[:2]}/{sha256[2:4]}/{sha256}{clean_suffix.lower()}"

    def put_bytes(self, data: bytes, *, suffix: str = ".pdf") -> StoredBlob:
        digest = self.sha256_bytes(data)
        rel = self._relpath(digest, suffix)
        target = self.root_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)

        if target.exists():
            return StoredBlob(
                sha256=digest,
                relpath=rel,
                abspath=target,
                size_bytes=target.stat().st_size,
                already_existed=True,
            )

        # Atomic write via temp file in same directory
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_blob_")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return StoredBlob(
            sha256=digest,
            relpath=rel,
            abspath=target,
            size_bytes=len(data),
            already_existed=False,
        )

    def put_file(self, src_path: Path | str, *, suffix: str | None = None) -> StoredBlob:
        src = Path(src_path)
        ext = suffix or src.suffix or ".bin"
        return self.put_bytes(src.read_bytes(), suffix=ext)

    def resolve(self, relpath: str, *, verify_sha256: str | None = None) -> Path:
        target = (self.root_dir / relpath).resolve()
        if not str(target).startswith(str(self.root_dir)):
            raise ValueError(f"Blob path escapes store root: {relpath}")
        if not target.exists():
            raise FileNotFoundError(f"Blob not found: {relpath}")
        if verify_sha256 is not None:
            actual = self.sha256_file(target)
            if actual != verify_sha256:
                raise ValueError(
                    f"Blob integrity mismatch for {relpath}: expected {verify_sha256}, got {actual}"
                )
        return target
