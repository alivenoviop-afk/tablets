"""Классификация типов таблеток и извлечение признаков мимики."""

import importlib.util

import pytest

HAS_CV2 = importlib.util.find_spec("cv2") is not None
pytestmark = pytest.mark.skipif(not HAS_CV2, reason="нужен opencv-python")


def _detection(bbox, confidence=0.8):
    from backend.app.pipeline.pill_detector import Detection

    x1, y1, x2, y2 = bbox
    return Detection(
        label="pill",
        confidence=confidence,
        bbox=tuple(float(v) for v in bbox),
        center=((x1 + x2) / 2.0, (y1 + y2) / 2.0),
    )


def test_white_round_pill():
    import cv2
    import numpy as np

    from backend.app.pipeline.pill_classifier import HeuristicPillClassifier

    frame = np.full((80, 80, 3), 30, dtype=np.uint8)
    cv2.circle(frame, (40, 40), 10, (240, 240, 240), -1)
    result = HeuristicPillClassifier().classify(frame, _detection((30, 30, 50, 50)))

    assert result.color == "white"
    assert result.shape == "round"
    assert result.label == "white_round"
    assert result.confidence > 0


def test_red_capsule_pill():
    import cv2
    import numpy as np

    from backend.app.pipeline.pill_classifier import HeuristicPillClassifier

    frame = np.full((80, 80, 3), 25, dtype=np.uint8)
    cv2.ellipse(frame, (40, 40), (20, 7), 0, 0, 360, (0, 0, 220), -1)
    result = HeuristicPillClassifier().classify(frame, _detection((20, 33, 60, 47)))

    assert result.color == "red"
    assert result.shape == "capsule"


def test_expression_scores_mapping():
    from backend.app.pipeline.landmarks import LandmarkExtractor

    scores = LandmarkExtractor._expression_scores(
        {
            "mouthPressLeft": 0.9,
            "mouthPressRight": 0.7,
            "browDownLeft": 0.8,
            "browDownRight": 0.6,
            "mouthSmileLeft": 0.9,
            "mouthSmileRight": 0.1,
            "jawOpen": 0.0,
        }
    )
    assert scores["lip_press"] == pytest.approx(0.8)
    assert scores["fake_smile"] == pytest.approx(0.8)
    assert scores["face_tension"] > 0.6
