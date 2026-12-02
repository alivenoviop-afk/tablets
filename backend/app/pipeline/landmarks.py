"""MediaPipe: руки, лицо, рот.

Тяжёлые зависимости импортируются лениво, чтобы тесты FSM работали без
установленных mediapipe/opencv. Модели MediaPipe Tasks кладутся в ./models/:
  hand_landmarker.task, face_landmarker.task
Ссылки: https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Гасим INFO/WARNING-логи LiteRT/TFLite до импорта mediapipe.
os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

MODEL_DIR = Path(__file__).resolve().parents[3] / "models"


@dataclass
class LandmarkResult:
    hand_visible: bool = False
    face_visible: bool = False
    hand_to_mouth_distance: float | None = None  # нормировано на высоту лица
    mouth_openness: float | None = None          # нормировано на высоту лица
    hand_center: tuple[float, float] | None = None
    fingertip_center: tuple[float, float] | None = None
    hand_count: int = 0
    blendshapes: dict[str, float] = field(default_factory=dict)
    expression_scores: dict[str, float] = field(default_factory=dict)
    gaze_offset: float | None = None


class LandmarkExtractor:
    """Извлекает landmarks и производные признаки из одного кадра BGR."""

    def __init__(
        self,
        hand_model: str | None = None,
        face_model: str | None = None,
        num_hands: int = 2,
    ):
        self.hand_model = hand_model or str(MODEL_DIR / "hand_landmarker.task")
        self.face_model = face_model or str(MODEL_DIR / "face_landmarker.task")
        self.num_hands = num_hands
        self._hand = None
        self._face = None

    def _ensure(self) -> None:
        if self._hand is not None and self._face is not None:
            return
        try:
            import mediapipe as mp
        except ImportError as exc:
            raise RuntimeError("Установи mediapipe: pip install mediapipe") from exc

        for path in (self.hand_model, self.face_model):
            if not Path(path).exists():
                raise FileNotFoundError(
                    f"Нет модели {path}. Скачай .task-файлы MediaPipe в папку ./models/"
                )

        BaseOptions = mp.tasks.BaseOptions
        VisionRunningMode = mp.tasks.vision.RunningMode
        self._hand = mp.tasks.vision.HandLandmarker.create_from_options(
            mp.tasks.vision.HandLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=self.hand_model),
                running_mode=VisionRunningMode.VIDEO,
                num_hands=self.num_hands,
                min_hand_detection_confidence=0.5,
            )
        )
        self._face = mp.tasks.vision.FaceLandmarker.create_from_options(
            mp.tasks.vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=self.face_model),
                running_mode=VisionRunningMode.VIDEO,
                num_faces=1,
                output_face_blendshapes=True,
            )
        )

    def extract(self, frame, timestamp_ms: int = 0) -> LandmarkResult:
        import cv2
        import mediapipe as mp

        self._ensure()
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)

        hands = self._hand.detect_for_video(image, timestamp_ms).hand_landmarks
        face_result = self._face.detect_for_video(image, timestamp_ms)
        faces = face_result.face_landmarks

        result = LandmarkResult(hand_count=len(hands), face_visible=bool(faces))

        blendshape_groups = getattr(face_result, "face_blendshapes", None)
        if blendshape_groups:
            for category in blendshape_groups[0]:
                result.blendshapes[category.category_name] = float(category.score)
            result.expression_scores = self._expression_scores(result.blendshapes)

        if hands:
            lm = hands[0]
            result.hand_visible = True
            wrist = lm[0]
            result.hand_center = (wrist.x, wrist.y)
            index_tip = lm[8]
            thumb_tip = lm[4]
            result.fingertip_center = (
                (index_tip.x + thumb_tip.x) / 2,
                (index_tip.y + thumb_tip.y) / 2,
            )

        if faces:
            face = faces[0]
            upper, lower = face[13], face[14]      # внутренние губы
            forehead, chin = face[10], face[152]
            face_h = max(abs(chin.y - forehead.y), 1e-4)
            mouth = ((upper.x + lower.x) / 2, (upper.y + lower.y) / 2)
            result.mouth_openness = abs(lower.y - upper.y) / face_h

            if result.fingertip_center:
                fx, fy = result.fingertip_center
                result.hand_to_mouth_distance = (
                    ((fx - mouth[0]) ** 2 + (fy - mouth[1]) ** 2) ** 0.5 / face_h
                )

            # зрачки: 468–472 левый, 473–477 правый (если модель их отдаёт)
            if len(face) > 477:
                left_iris, right_iris = face[468], face[473]
                left_eye = ((face[33].x + face[133].x) / 2, (face[33].y + face[133].y) / 2)
                right_eye = ((face[362].x + face[263].x) / 2, (face[362].y + face[263].y) / 2)
                face_w = max(abs(face[234].x - face[454].x), 1e-4)
                offset = (
                    abs(left_iris.x - left_eye[0]) + abs(right_iris.x - right_eye[0])
                ) / (2 * face_w)
                result.gaze_offset = round(offset, 4)
                result.expression_scores["gaze_aversion"] = round(min(1.0, offset * 6), 3)

        return result

    @staticmethod
    def _expression_scores(blend: dict[str, float]) -> dict[str, float]:
        """Признаки мимики из MediaPipe blendshapes (0..1)."""

        def score(name: str) -> float:
            return float(blend.get(name, 0.0))

        lip_press = (score("mouthPressLeft") + score("mouthPressRight")) / 2
        brow_down = (score("browDownLeft") + score("browDownRight")) / 2
        smile_asymmetry = abs(score("mouthSmileLeft") - score("mouthSmileRight"))
        jaw_open = score("jawOpen")
        tension = min(1.0, brow_down * 0.7 + lip_press * 0.5 + max(0.0, 0.25 - jaw_open))

        return {
            "lip_press": round(lip_press, 3),
            "face_tension": round(tension, 3),
            "fake_smile": round(smile_asymmetry, 3),
            "jaw_open": round(jaw_open, 3),
        }
