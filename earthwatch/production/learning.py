import json
import os
from datetime import datetime
from uuid import uuid4

import numpy as np
from pydantic import Field, field_validator

from ..common import fingerprint, relative_path
from ..domain.models import StrictModel
from .contracts import identifier


FEATURES = ("ndvi_before", "ndbi_before", "ndwi_before", "delta_ndvi", "delta_ndbi", "delta_ndwi")


class LabeledSample(StrictModel):
    features: list[float] = Field(min_length=6, max_length=6)
    changed: bool
    region: str = Field(min_length=1, max_length=100)
    acquired_at: datetime

    @field_validator("features")
    @classmethod
    def spectral_range(cls, values):
        if any(abs(value) > (1 if index < 3 else 2) for index, value in enumerate(values)):
            raise ValueError("Index features must be in [-1,1]; index differences in [-2,2]")
        return values

    @field_validator("acquired_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Labeled acquisitions require timezones")
        return value


class TrainingInput(StrictModel):
    train: list[LabeledSample] = Field(min_length=10, max_length=5000)
    calibration: list[LabeledSample] = Field(min_length=10, max_length=5000)
    test: list[LabeledSample] = Field(min_length=10, max_length=5000)
    label_source: str = Field(min_length=3, max_length=300)
    data_license: str = Field(min_length=3, max_length=300)
    synthetic: bool = False
    iterations: int = Field(default=500, ge=20, le=2000)


def sigmoid(values):
    return 1 / (1 + np.exp(-np.clip(values, -40, 40)))


def fit_logistic(features, labels, iterations, regularization=.001):
    design = np.column_stack([features, np.ones(len(features))])
    weights = np.zeros(design.shape[1])
    step = 1 / (.25 * np.linalg.norm(design, ord=2) ** 2 / len(design) + regularization)
    for iteration in range(iterations):
        gradient = design.T @ (sigmoid(design @ weights) - labels) / len(labels)
        gradient[:-1] += regularization * weights[:-1]
        weights -= step * gradient
    return weights


def reliability(probabilities, labels, *, bins=10):
    probabilities, labels = np.asarray(probabilities, dtype=float), np.asarray(labels)
    if probabilities.ndim != 1 or probabilities.shape != labels.shape or not len(labels) or not 2 <= bins <= 50:
        raise ValueError("Nonempty aligned evaluation vectors required")
    if not np.isfinite(probabilities).all() or np.any((probabilities < 0) | (probabilities > 1)) or not np.isin(labels, [0, 1]).all():
        raise ValueError("Invalid probabilities or binary labels")
    rows = []
    calibration_error = 0
    for index in range(bins):
        mask = (probabilities >= index / bins) & ((probabilities < (index + 1) / bins) if index < bins - 1 else (probabilities <= 1))
        count = int(mask.sum())
        predicted = float(probabilities[mask].mean()) if count else None
        observed = float(labels[mask].mean()) if count else None
        if count:
            calibration_error += count / len(labels) * abs(predicted - observed)
        rows.append({"lower": index / bins, "upper": (index + 1) / bins, "count": count, "mean_probability": predicted, "observed_frequency": observed})
    decisions = probabilities >= .5
    true_positive = int(np.sum(decisions & (labels == 1)))
    false_positive = int(np.sum(decisions & (labels == 0)))
    false_negative = int(np.sum(~decisions & (labels == 1)))
    denominator = 2 * true_positive + false_positive + false_negative
    return {"count": len(labels), "brier_score": float(np.mean((probabilities - labels) ** 2)),
            "expected_calibration_error": float(calibration_error), "reliability_bins": rows,
            "precision": true_positive / (true_positive + false_positive) if true_positive + false_positive else None,
            "recall": true_positive / (true_positive + false_negative) if true_positive + false_negative else None,
            "f1": 2 * true_positive / denominator if denominator else None, "threshold": .5}


def train_model(payload):
    payload = TrainingInput.model_validate(payload)
    splits = [payload.train, payload.calibration, payload.test]
    regions = [{sample.region for sample in split} for split in splits]
    if any(regions[first] & regions[second] for first, second in ((0, 1), (0, 2), (1, 2))):
        raise ValueError("Training, calibration and test regions must be disjoint")
    if any(max(sample.acquired_at for sample in splits[index]) >= min(sample.acquired_at for sample in splits[index + 1]) for index in (0, 1)):
        raise ValueError("Holdouts must be strictly later than the preceding partition")
    for split in splits:
        if len({sample.changed for sample in split}) != 2:
            raise ValueError("Every partition requires positive and negative independent labels")
    features = [np.asarray([sample.features for sample in split]) for split in splits]
    labels = [np.asarray([sample.changed for sample in split], dtype=float) for split in splits]
    mean = features[0].mean(axis=0)
    scale = features[0].std(axis=0)
    scale = np.where(scale < 1e-8, 1, scale)
    weights = fit_logistic((features[0] - mean) / scale, labels[0], payload.iterations)
    calibration_logits = ((features[1] - mean) / scale) @ weights[:-1] + weights[-1]
    calibrator = fit_logistic(calibration_logits[:, None], labels[1], payload.iterations)
    test_logits = ((features[2] - mean) / scale) @ weights[:-1] + weights[-1]
    document = {"schema": 1, "architecture": "spectral-logistic-change-v1", "features": list(FEATURES),
                "mean": mean.tolist(), "scale": scale.tolist(), "weights": weights.tolist(),
                "calibrator": calibrator.tolist(), "training_digest": fingerprint(payload.model_dump(mode="json")),
                "label_source": payload.label_source, "data_license": payload.data_license, "synthetic": payload.synthetic,
                "counts": dict(zip(("train", "calibration", "test"), map(len, splits))),
                "split_policy": "disjoint regions; train < calibration < test",
                "test_raw": reliability(sigmoid(test_logits), labels[2]),
                "test_calibrated": reliability(sigmoid(test_logits * calibrator[0] + calibrator[1]), labels[2]),
                "calibration_status": "fitted on supplied holdout; deployment validity not established",
                "auto_promote_events": False}
    return {**document, "model_id": fingerprint(document)}


def predict(model, features, *, calibrated=True):
    document = {key: value for key, value in model.items() if key != "model_id"}
    if model.get("model_id") != fingerprint(document) or model.get("architecture") != "spectral-logistic-change-v1" or model.get("features") != list(FEATURES):
        raise ValueError("Model artifact identity or feature contract mismatch")
    features = np.asarray(features, dtype=float)
    if features.ndim != 2 or features.shape[1] != len(FEATURES) or len(features) > 16384 or not np.isfinite(features).all():
        raise ValueError("Expected bounded finite six-feature rows")
    if np.any(np.abs(features[:, :3]) > 1) or np.any(np.abs(features[:, 3:]) > 2):
        raise ValueError("Spectral features exceed physical index ranges")
    mean, scale, weights, calibrator = (np.asarray(model[name], dtype=float) for name in ("mean", "scale", "weights", "calibrator"))
    if mean.shape != (6,) or scale.shape != (6,) or weights.shape != (7,) or calibrator.shape != (2,) or np.any(scale <= 0) or not all(np.isfinite(array).all() for array in (mean, scale, weights, calibrator)):
        raise ValueError("Invalid numeric model artifact")
    logits = ((features - mean) / scale) @ weights[:-1] + weights[-1]
    return sigmoid(logits * calibrator[0] + calibrator[1] if calibrated else logits)


class ModelRegistry:
    def __init__(self, root):
        self.root = relative_path(relative_path(root) / "models")
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, model):
        predict(model, [[0] * 6])
        destination = self.root / f"{identifier(model['model_id'])}.json"
        if not destination.exists() and len(list(self.root.glob("*.json"))) >= 100:
            raise ValueError("Model registry budget reached; archive unused artifacts")
        temporary = destination.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(model, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return model["model_id"]

    def load(self, model_id):
        path = self.root / f"{identifier(model_id)}.json"
        if path.is_symlink() or path.stat().st_size > 1024 * 1024:
            raise ValueError("Invalid model artifact file")
        model = json.loads(path.read_text(encoding="utf-8"))
        predict(model, [[0] * 6])
        if model["model_id"] != model_id:
            raise ValueError("Model filename mismatch")
        return model