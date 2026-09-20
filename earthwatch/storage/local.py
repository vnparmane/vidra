import os
import re
from typing import Protocol
from uuid import uuid4

import numpy as np

from ..common import MAX_UPLOAD_BYTES, file_digest, relative_path
from ..domain.errors import IntegrityFailure
from .grid_codec import decode_grid


class RasterStorage(Protocol):
    def write(self, digest: str, arrays: dict) -> tuple[str, str]: ...
    def read(self, uri: str, checksum: str | None = None) -> dict: ...


class LocalRasterStorage:
    def __init__(self, root):
        self.root = relative_path(root)
        (self.root / "rasters").mkdir(parents=True, exist_ok=True)

    def path(self, uri):
        if not re.fullmatch(r"rasters/[a-f0-9]{64}\.npz", uri):
            raise IntegrityFailure("Invalid raster storage URI")
        path = self.root / uri
        if path.is_symlink():
            raise IntegrityFailure("Raster symlinks are not supported")
        return path

    def write(self, digest, arrays):
        uri = f"rasters/{digest}.npz"
        path = self.path(uri)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as stream:
                np.savez_compressed(stream, **arrays)
                stream.flush()
                os.fsync(stream.fileno())
            checksum = file_digest(temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return uri, checksum

    def read(self, uri, checksum=None):
        path = self.path(uri)
        try:
            with path.open("rb") as stream:
                return decode_grid(stream.read(MAX_UPLOAD_BYTES + 1), checksum)
        except IntegrityFailure:
            raise
        except (OSError, ValueError, EOFError, RuntimeError) as error:
            raise IntegrityFailure(f"Raster unavailable or unreadable: {uri}") from error