import hashlib
import io
import os
import re
import zipfile
from uuid import uuid4

import numpy as np

from ..common import MAX_UPLOAD_BYTES, relative_path
from ..domain.errors import IntegrityFailure


def decode_masks(content, checksum):
    if len(content) > MAX_UPLOAD_BYTES or hashlib.sha256(content).hexdigest() != checksum:
        raise IntegrityFailure("Analysis artifact checksum or size mismatch")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if len(archive.infolist()) != 3 or sum(item.file_size for item in archive.infolist()) > MAX_UPLOAD_BYTES:
                raise IntegrityFailure("Invalid analysis archive size")
        with np.load(io.BytesIO(content), allow_pickle=False) as archive:
            if set(archive.files) != {"built_up_signal", "vegetation_loss", "valid_mask"}:
                raise IntegrityFailure("Unexpected analysis masks")
            masks = {name: archive[name] for name in archive.files}
        shape = masks["valid_mask"].shape
        if len(shape) != 2 or not all(4 <= dimension <= 128 for dimension in shape):
            raise IntegrityFailure("Invalid analysis mask dimensions")
        if any(array.shape != shape or array.dtype.kind != "b" for array in masks.values()):
            raise IntegrityFailure("Invalid analysis mask types")
        return masks
    except (ValueError, OSError, EOFError, zipfile.BadZipFile) as error:
        raise IntegrityFailure("Unreadable analysis masks") from error


class AnalysisArtifacts:
    def __init__(self, root=None, *, objects=None):
        if (root is None) == (objects is None):
            raise ValueError("Choose exactly one analysis artifact backend")
        self.root = relative_path(root) if root is not None else None
        self.objects = objects

    def path(self, uri):
        if self.root is None or not re.fullmatch(r"analysis_artifacts/[a-f0-9]{64}\.npz", uri):
            raise IntegrityFailure("Invalid local analysis artifact reference")
        return relative_path(self.root / uri)

    def put(self, masks):
        buffer = io.BytesIO()
        np.savez_compressed(buffer, **masks)
        content = buffer.getvalue()
        checksum = hashlib.sha256(content).hexdigest()
        decode_masks(content, checksum)
        if self.objects is not None:
            asset = self.objects.put(content)
            decode_masks(self.objects.get(asset["checksum"]), asset["checksum"])
            return asset
        uri = f"analysis_artifacts/{checksum}.npz"
        path = self.path(uri)
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            with temporary.open("wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return {"storage_uri": uri, "checksum": checksum, "bytes": len(content)}

    def read(self, asset):
        try:
            if self.objects is not None:
                if asset["storage_uri"] != self.objects.uri(asset["checksum"]):
                    raise IntegrityFailure("Analysis artifact is outside the tenant prefix")
                content = self.objects.get(asset["checksum"])
            else:
                with self.path(asset["storage_uri"]).open("rb") as stream:
                    content = stream.read(MAX_UPLOAD_BYTES + 1)
            return decode_masks(content, asset["checksum"])
        except IntegrityFailure:
            raise
        except Exception as error:
            raise IntegrityFailure("Analysis artifact unavailable") from error