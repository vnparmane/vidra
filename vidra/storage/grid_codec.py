import hashlib
import io
import zipfile

import numpy as np

from ..common import MAX_UPLOAD_BYTES
from ..domain.errors import IntegrityFailure


def decode_grid(content, checksum=None):
    try:
        if not isinstance(content, bytes) or not 0 < len(content) <= MAX_UPLOAD_BYTES:
            raise IntegrityFailure("Stored raster exceeds size limit or is empty")
        if checksum and hashlib.sha256(content).hexdigest() != checksum:
            raise IntegrityFailure("Raster checksum mismatch")
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if len(archive.infolist()) != 5 or sum(item.file_size for item in archive.infolist()) > MAX_UPLOAD_BYTES:
                raise IntegrityFailure("Stored raster expands beyond size limit or has unexpected entries")
        with np.load(io.BytesIO(content), allow_pickle=False) as archive:
            if set(archive.files) != {"red", "green", "nir", "swir", "valid_mask"}:
                raise IntegrityFailure("Unexpected raster bands")
            arrays = {name: archive[name] for name in archive.files}
        if arrays["valid_mask"].dtype.kind != "b":
            raise IntegrityFailure("Stored mask must be boolean")
        shape = arrays["red"].shape
        if len(shape) != 2 or not all(4 <= size <= 128 for size in shape):
            raise IntegrityFailure("Invalid stored raster grid")
        for name, array in arrays.items():
            if array.shape != shape or array.dtype.kind not in "fbiu" or not np.isfinite(array).all():
                raise IntegrityFailure("Invalid stored raster values")
            if name != "valid_mask" and np.any((array < 0) | (array > 1)):
                raise IntegrityFailure("Stored reflectance out of range")
        return arrays
    except IntegrityFailure:
        raise
    except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile) as error:
        raise IntegrityFailure("Stored raster is unreadable") from error