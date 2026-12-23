import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


MAX_UPLOAD_BYTES = 4 * 1024 * 1024


def now():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(document):
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def relative_path(value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or str(path) in {"", "."}:
        raise ValueError("Use a non-root path relative to the workspace")
    if any(parent.is_symlink() for parent in [path, *path.parents]):
        raise ValueError("Symlinked data paths are not supported")
    return path


def data_path(value):
    path = Path(value)
    if ".." in path.parts or str(path) in {"", "."}:
        raise ValueError("Use a non-root path without parent traversal")
    if any(parent.is_symlink() for parent in [path, *path.parents]):
        raise ValueError("Symlinked data paths are not supported")
    return path


def file_digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()