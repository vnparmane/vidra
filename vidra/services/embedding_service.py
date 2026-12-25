"""Env-driven RemoteCLIP + dedicated SAR embedding engine (PS 26227)."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage


SAR_EMBEDDING_DIM = 32


def percentile_stretch_rgb(red: np.ndarray, green: np.ndarray, blue: np.ndarray) -> np.ndarray:
    """2%-98% percentile reflectance stretch into uint8 RGB (H, W, 3)."""
    channels = []
    for ch in (red, green, blue):
        arr = np.asarray(ch, dtype=np.float32)
        finite = np.isfinite(arr)
        if finite.any():
            lo, hi = np.percentile(arr[finite], [2.0, 98.0])
            hi = max(hi, lo + 1e-6)
            scaled = np.clip((arr - lo) / (hi - lo), 0.0, 1.0)
        else:
            scaled = np.zeros_like(arr)
        channels.append((np.nan_to_num(scaled, nan=0.0) * 255.0).astype(np.uint8))
    return np.stack(channels, axis=-1)


def compute_sar_feature_vector(vv: np.ndarray, vh: np.ndarray | None = None) -> np.ndarray:
    """Dedicated 32-dim normalized SAR backscatter + VV/VH ratio texture embedding (never mixed into CLIP space)."""
    vv_lin = np.clip(np.asarray(vv, dtype=np.float32), 1e-5, None)
    vv_db = 10.0 * np.log10(vv_lin)
    vh_lin = np.clip(np.asarray(vh, dtype=np.float32), 1e-5, None) if vh is not None else (vv_lin * 0.35)
    vh_db = 10.0 * np.log10(vh_lin)
    ratio_db = vv_db - vh_db

    vv_hist, _ = np.histogram(np.clip(vv_db, -30.0, 5.0), bins=8, range=(-30.0, 5.0))
    vh_hist, _ = np.histogram(np.clip(vh_db, -35.0, 0.0), bins=8, range=(-35.0, 0.0))
    rat_hist, _ = np.histogram(np.clip(ratio_db, -5.0, 15.0), bins=8, range=(-5.0, 15.0))

    sobel_vv = np.hypot(ndimage.sobel(vv_db, axis=0), ndimage.sobel(vv_db, axis=1))
    stats = np.array([
        float(np.mean(vv_db)), float(np.std(vv_db)), float(np.percentile(vv_db, 10)), float(np.percentile(vv_db, 90)),
        float(np.mean(vh_db)), float(np.std(vh_db)), float(np.mean(ratio_db)), float(np.mean(sobel_vv)),
    ], dtype=np.float32)

    vec = np.concatenate([
        vv_hist.astype(np.float32) / max(1, vv_hist.sum()),
        vh_hist.astype(np.float32) / max(1, vh_hist.sum()),
        rat_hist.astype(np.float32) / max(1, rat_hist.sum()),
        stats,
    ])
    norm = float(np.linalg.norm(vec))
    return (vec / norm).astype(np.float32) if norm > 1e-8 else vec


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class EmbeddingService:
    """Loads RemoteCLIP from chendelong/RemoteCLIP via open_clip; fails closed unless backend='test-deterministic'."""

    def __init__(
        self,
        *,
        model_name: str | None = None,
        cache_dir: str | Path | None = None,
        offline_mode: bool | None = None,
        backend: str | None = None,
    ):
        self.model_name = model_name or os.environ.get("VIDRA_EMBEDDING_MODEL", "RemoteCLIP-ViT-B-32")
        env_cache = cache_dir or os.environ.get("VIDRA_MODEL_CACHE_DIR") or "data/models"
        self.cache_dir = Path(env_cache)
        if offline_mode is None:
            self.offline_mode = os.environ.get("VIDRA_OFFLINE_MODE", "0").lower() in {"1", "true", "yes"} or os.environ.get("HF_HUB_OFFLINE", "0") == "1"
        else:
            self.offline_mode = offline_mode

        requested_backend = backend or os.environ.get("VIDRA_EMBEDDING_BACKEND", "remoteclip")
        self._clip_model = None
        self._clip_preprocess = None
        self._clip_tokenizer = None
        self.weights_sha256: str | None = None

        if requested_backend == "test-deterministic":
            self.backend = "test-deterministic"
            self.dimensions = 64
            self.weights_sha256 = "test-deterministic-0" * 3
            return

        self._load_remoteclip()

    def _load_remoteclip(self) -> None:
        try:
            import open_clip  # type: ignore
            import torch  # type: ignore
            from huggingface_hub import hf_hub_download  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "RemoteCLIP dependencies missing. Install torch, open-clip-torch, and huggingface-hub."
            ) from exc

        arch = "ViT-L-14" if "L-14" in self.model_name else "ViT-B-32"
        ckpt_filename = f"RemoteCLIP-{arch}.pt"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        local_ckpt = self.cache_dir / ckpt_filename

        if not local_ckpt.is_file():
            if self.offline_mode:
                raise RuntimeError(
                    f"RemoteCLIP weights missing at {local_ckpt} while offline mode (VIDRA_OFFLINE_MODE/HF_HUB_OFFLINE) is enabled."
                )
            try:
                downloaded = hf_hub_download(
                    repo_id="chendelong/RemoteCLIP",
                    filename=ckpt_filename,
                    local_dir=str(self.cache_dir),
                )
                local_ckpt = Path(downloaded)
            except Exception as exc:
                raise RuntimeError(
                    f"Failed to download RemoteCLIP weights ({ckpt_filename}) from chendelong/RemoteCLIP: {exc}"
                ) from exc

        try:
            model, _, preprocess = open_clip.create_model_and_transforms(arch)
            state = torch.load(str(local_ckpt), map_location="cpu", weights_only=True)
            model.load_state_dict(state)
            model.eval()
        except Exception as exc:
            raise RuntimeError(f"Failed to load RemoteCLIP checkpoint {local_ckpt}: {exc}") from exc

        self._clip_model = model
        self._clip_preprocess = preprocess
        self._clip_tokenizer = open_clip.get_tokenizer(arch)
        self.backend = f"remoteclip-{arch}"
        self.dimensions = 768 if arch == "ViT-L-14" else 512
        self.weights_sha256 = _sha256_file(local_ckpt)

    def encode_rgb_chip(self, rgb_uint8: np.ndarray) -> np.ndarray:
        """Encode a (H, W, 3) uint8 optical RGB chip into an L2-normalized RemoteCLIP vector."""
        img = Image.fromarray(rgb_uint8, mode="RGB").resize((224, 224), Image.Resampling.BILINEAR)
        if self.backend == "test-deterministic":
            from .semantic_geo import embed_uploaded_image
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return embed_uploaded_image(buf.getvalue())

        import torch  # type: ignore
        tensor = self._clip_preprocess(img).unsqueeze(0)
        with torch.no_grad():
            feat = self._clip_model.encode_image(tensor)
            feat = feat / feat.norm(dim=-1, keepdim=True)
        return feat.squeeze(0).cpu().numpy().astype(np.float32)

    def encode_text(self, query: str, *, domain_ensemble: bool = True) -> np.ndarray:
        """Encode a natural-language query into the RemoteCLIP text-image space."""
        if self.backend == "test-deterministic":
            lower = query.lower()
            vec = np.zeros(self.dimensions, dtype=np.float32)
            if any(k in lower for k in ("water", "river", "lake", "flood", "coast")):
                vec[16:24] += 0.5
                vec[48] += 0.6
            if any(k in lower for k in ("construct", "building", "urban", "road", "vehicle", "structur")):
                vec[8:16] += 0.5
                vec[42:46] += 0.4
                vec[53] += 0.6
            if any(k in lower for k in ("forest", "tree", "vegetat", "crop", "green", "clear")):
                vec[0:8] += 0.5
                vec[51] += 0.6
            if np.linalg.norm(vec) < 1e-6:
                seed = int.from_bytes(hashlib.sha256(lower.encode()).digest()[:4], "little")
                vec = np.random.default_rng(seed).normal(size=self.dimensions).astype(np.float32)
            return (vec / np.linalg.norm(vec)).astype(np.float32)

        import torch  # type: ignore
        prompts = (
            [f"satellite imagery of {query}", f"aerial view of {query}", query]
            if domain_ensemble
            else [query]
        )
        tokens = self._clip_tokenizer(prompts)
        with torch.no_grad():
            feats = self._clip_model.encode_text(tokens)
            feats = feats / feats.norm(dim=-1, keepdim=True)
            mean_feat = feats.mean(dim=0)
            mean_feat = mean_feat / mean_feat.norm()
        return mean_feat.cpu().numpy().astype(np.float32)

    def read_and_encode_tile(self, tile: dict[str, Any]) -> np.ndarray:
        """Read a 256x256 window from local GeoTIFF/COG via rasterio and encode optical (CLIP) or SAR."""
        import rasterio
        from rasterio.windows import Window

        pw = tile["pixel_window"]
        win = Window(pw["col_off"], pw["row_off"], pw["width"], pw["height"])
        band_map = tile.get("band_map") or {}
        cog_uri = tile["cog_uri"]

        if tile["modality"] == "sar":
            with rasterio.open(band_map.get("vv", cog_uri)) as src:
                vv = src.read(1, window=win)
            vh = None
            if band_map.get("vh") and Path(band_map["vh"]).is_file():
                with rasterio.open(band_map["vh"]) as vh_src:
                    vh = vh_src.read(1, window=win)
            return compute_sar_feature_vector(vv, vh)

        with rasterio.open(cog_uri) as src:
            if src.count >= 3:
                r = src.read(1, window=win)
                g = src.read(2, window=win)
                b = src.read(3, window=win)
            elif all(k in band_map and Path(band_map[k]).is_file() for k in ("red", "green", "blue")):
                with rasterio.open(band_map["red"]) as sr:
                    r = sr.read(1, window=win)
                with rasterio.open(band_map["green"]) as sg:
                    g = sg.read(1, window=win)
                with rasterio.open(band_map["blue"]) as sb:
                    b = sb.read(1, window=win)
            else:
                band1 = src.read(1, window=win)
                r = g = b = band1
        rgb = percentile_stretch_rgb(r, g, b)
        return self.encode_rgb_chip(rgb)
