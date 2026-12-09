"""Isotonic confidence calibration (pure Python PAV algorithm — zero sklearn dependency)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class CalibrationMetrics:
    sample_size: int
    value_accuracy: float
    brier_before: float
    brier_after: float
    high_tier_accuracy: float | None
    curation_gate_safety: float  # % of wrong machine rows correctly flagged (not waved into high tier)


class IsotonicCalibrator:
    """Pool-Adjacent-Violators (PAV) monotonic calibrator mapping raw scores -> empirical accuracy."""

    def __init__(self) -> None:
        self._xs: list[float] = []
        self._ys: list[float] = []

    def fit(self, raw_scores: list[float], is_correct: list[bool]) -> CalibrationMetrics:
        if not raw_scores or len(raw_scores) != len(is_correct):
            raise ValueError("raw_scores and is_correct must be non-empty and equal length.")

        pairs = sorted(zip(raw_scores, [1.0 if c else 0.0 for c in is_correct]), key=lambda t: t[0])
        # PAV blocks: [sum_y, count, min_x, max_x]
        blocks: list[list[float]] = []
        for x, y in pairs:
            blocks.append([y, 1.0, x, x])
            while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
                b2 = blocks.pop()
                b1 = blocks.pop()
                blocks.append([b1[0] + b2[0], b1[1] + b2[1], b1[2], b2[3]])

        self._xs = [0.5 * (b[2] + b[3]) for b in blocks]
        self._ys = [b[0] / b[1] for b in blocks]

        brier_before = sum((x - y) ** 2 for x, y in pairs) / len(pairs)
        preds = [self.predict(x) for x, _ in pairs]
        brier_after = sum((p - y) ** 2 for p, (_, y) in zip(preds, pairs)) / len(pairs)

        high_pairs = [(p, y) for p, (_, y) in zip(preds, pairs) if p >= 0.85]
        high_acc = (sum(y for _, y in high_pairs) / len(high_pairs)) if high_pairs else None

        wrong_total = sum(1 for _, y in pairs if y == 0.0)
        wrong_flagged = sum(1 for p, (_, y) in zip(preds, pairs) if y == 0.0 and p < 0.85)
        gate_safety = (wrong_flagged / wrong_total) if wrong_total else 1.0

        return CalibrationMetrics(
            sample_size=len(pairs),
            value_accuracy=round(sum(y for _, y in pairs) / len(pairs), 4),
            brier_before=round(brier_before, 4),
            brier_after=round(brier_after, 4),
            high_tier_accuracy=round(high_acc, 4) if high_acc is not None else None,
            curation_gate_safety=round(gate_safety, 4),
        )

    def predict(self, raw_score: float) -> float:
        if not self._xs:
            return max(0.0, min(1.0, raw_score))
        if raw_score <= self._xs[0]:
            return round(self._ys[0], 4)
        if raw_score >= self._xs[-1]:
            return round(self._ys[-1], 4)
        for i in range(len(self._xs) - 1):
            x0, x1 = self._xs[i], self._xs[i + 1]
            if x0 <= raw_score <= x1:
                if x1 == x0:
                    return round(self._ys[i], 4)
                t = (raw_score - x0) / (x1 - x0)
                return round(self._ys[i] + t * (self._ys[i + 1] - self._ys[i]), 4)
        return round(self._ys[-1], 4)

    @staticmethod
    def tier(calibrated: float) -> str:
        if calibrated >= 0.85:
            return "high"
        if calibrated >= 0.65:
            return "medium"
        return "low"


def fit_project_calibrator(
    session: Session,
    project_id: str,
    *,
    min_samples: int = 3,
) -> tuple[IsotonicCalibrator | None, CalibrationMetrics | None]:
    """Fit an IsotonicCalibrator from human review decisions (`confirm` = correct, `edit`/`reject` = wrong)."""
    from sqlalchemy import select

    from traittrawler.core.models import CanonicalRecord, CurationReview

    rows = session.execute(
        select(CanonicalRecord.calibrated_confidence, CurationReview.action)
        .join(CurationReview, CurationReview.record_id == CanonicalRecord.id)
        .where(
            CanonicalRecord.project_id == project_id,
            CanonicalRecord.calibrated_confidence.is_not(None),
            CurationReview.action.in_(["confirm", "edit", "reject"]),
        )
    ).all()

    if len(rows) < min_samples:
        return None, None

    raw_scores = [float(r[0]) for r in rows]
    is_correct = [r[1] == "confirm" for r in rows]
    cal = IsotonicCalibrator()
    metrics = cal.fit(raw_scores, is_correct)
    return cal, metrics
