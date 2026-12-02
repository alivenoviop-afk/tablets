"""Кадровый пайплайн: детектор таблетки, landmarks и эндпоинт /frames."""

import base64
import importlib.util

import pytest

HAS_CV2 = importlib.util.find_spec("cv2") is not None
HAS_MP = importlib.util.find_spec("mediapipe") is not None

pytestmark = pytest.mark.skipif(
    not (HAS_CV2 and HAS_MP),
    reason="нужны opencv-python и mediapipe (день 2 сжатого плана)",
)


def _frame_with_disc():
    import cv2
    import numpy as np

    frame = np.full((480, 640, 3), 30, dtype=np.uint8)
    cv2.circle(frame, (320, 240), 14, (240, 240, 240), -1)  # «таблетка»
    return frame


def _jpeg_base64(frame) -> str:
    import cv2

    ok, buffer = cv2.imencode(".jpg", frame)
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(buffer).decode()


def test_heuristic_pill_detector_finds_bright_disc():
    from backend.app.pipeline.pill_detector import HeuristicPillDetector

    detections = HeuristicPillDetector().detect(_frame_with_disc())
    assert detections, "яркий компактный диск не обнаружен"
    center_x, center_y = detections[0].center
    assert abs(center_x - 320) < 25
    assert abs(center_y - 240) < 25
    assert detections[0].label == "pill"


def test_heuristic_pill_detector_ignores_uniform_frame():
    import numpy as np

    from backend.app.pipeline.pill_detector import HeuristicPillDetector

    blank = np.full((480, 640, 3), 40, dtype=np.uint8)
    assert HeuristicPillDetector().detect(blank) == []


def test_landmark_extractor_runs_without_face_and_hand():
    import numpy as np

    from backend.app.pipeline.landmarks import LandmarkExtractor

    result = LandmarkExtractor().extract(np.full((480, 640, 3), 40, dtype=np.uint8), 0)
    assert result.hand_visible is False
    assert result.face_visible is False
    assert result.hand_to_mouth_distance is None


def test_frames_endpoint_reports_pipeline_available(client, make_user):
    patient = make_user("patient")
    headers = patient["headers"]

    dose_id = client.post("/api/v1/doses", json={}, headers=headers).json()["id"]
    session = client.post(f"/api/v1/doses/{dose_id}/dispense", headers=headers).json()

    response = client.post(
        f"/api/v1/sessions/{session['id']}/frames",
        json={"image_b64": _jpeg_base64(_frame_with_disc()), "ts": 0.5},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True, body.get("reason")
    assert isinstance(body["events"], list)
