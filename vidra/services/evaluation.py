import numpy as np
from pydantic import Field, model_validator

from ..domain.models import StrictModel


class EvaluationInput(StrictModel):
    dataset_id: str = Field(min_length=1, max_length=200)
    partition: str = Field(min_length=1, max_length=100)
    synthetic: bool
    labels: list[bool] = Field(min_length=1, max_length=16384)
    predictions: dict[str, list[bool | None]]

    @model_validator(mode="after")
    def aligned(self):
        if not 1 <= len(self.predictions) <= 8:
            raise ValueError("Supply between one and eight named prediction methods")
        for name, predictions in self.predictions.items():
            if not name.strip() or len(name) > 100 or len(predictions) != len(self.labels):
                raise ValueError("Each named method must align exactly with the labels")
        return self


def evaluate(payload):
    truth = np.asarray(payload.labels, dtype=bool)
    methods = {}
    for name, predictions in payload.predictions.items():
        valid = np.asarray([value is not None for value in predictions])
        predicted = np.asarray([bool(value) for value in predictions])[valid]
        observed = truth[valid]
        true_positive = int((predicted & observed).sum())
        false_positive = int((predicted & ~observed).sum())
        false_negative = int((~predicted & observed).sum())
        true_negative = int((~predicted & ~observed).sum())

        def ratio(numerator, denominator):
            return numerator / denominator if denominator else None

        methods[name] = {"evaluated": int(valid.sum()), "abstained": int((~valid).sum()),
                         "coverage": float(valid.mean()), "true_positive": true_positive,
                         "false_positive": false_positive, "false_negative": false_negative,
                         "true_negative": true_negative,
                         "precision": ratio(true_positive, true_positive + false_positive),
                         "recall": ratio(true_positive, true_positive + false_negative),
                         "f1": ratio(2 * true_positive, 2 * true_positive + false_positive + false_negative),
                         "iou": ratio(true_positive, true_positive + false_positive + false_negative),
                         "false_positive_rate": ratio(false_positive, false_positive + true_negative)}
    return {"dataset_id": payload.dataset_id, "declared_partition": payload.partition,
            "synthetic": payload.synthetic, "samples": len(payload.labels), "methods": methods,
            "metric_scope": "Binary supplied labels/predictions on non-abstained samples; partition independence not verified"}