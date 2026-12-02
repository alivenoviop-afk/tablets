"""Детекция таблетки в кадре через Ultralytics YOLO.

Базовая модель: https://huggingface.co/datasets/Ultralytics/Medical-pills
Дообучение: training/train_pill.py
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PILL_KEYWORDS = ("pill", "tablet", "capsule", "medicine", "medication", "drug")


@dataclass(frozen=True)
class Detection:
    label: str
    confidence: float
    bbox: tuple[float, float, float, float]  # x1, y1, x2, y2 в пикселях
    center: tuple[float, float]

    @property
    def area(self) -> float:
        x1, y1, x2, y2 = self.bbox
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)


class PillDetector:
    def __init__(
        self,
        weights: str = "yolov8n.pt",
        conf: float = 0.35,
        iou: float = 0.5,
        pill_keywords: tuple[str, ...] = DEFAULT_PILL_KEYWORDS,
    ):
        self.weights = weights
        self.conf = conf
        self.iou = iou
        self.pill_keywords = tuple(k.lower() for k in pill_keywords)
        self._model = None

    def _ensure(self) -> None:
        if self._model is not None:
            return
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError("Установи ultralytics: pip install ultralytics") from exc
        self._model = YOLO(self.weights)

    def detect(self, frame) -> list[Detection]:
        self._ensure()
        results = self._model.predict(
            source=frame, conf=self.conf, iou=self.iou, verbose=False
        )
        if not results:
            return []

        found: list[Detection] = []
        names = results[0].names or {}
        for box in results[0].boxes:
            label = names.get(int(box.cls), str(int(box.cls)))
            if not any(k in label.lower() for k in self.pill_keywords):
                continue
            x1, y1, x2, y2 = (float(v) for v in box.xyxy[0])
            found.append(
                Detection(
                    label=label,
                    confidence=float(box.conf[0]),
                    bbox=(x1, y1, x2, y2),
                    center=((x1 + x2) / 2, (y1 + y2) / 2),
                )
            )
        return found

    @staticmethod
    def in_hand(
        detection: Detection,
        hand_center: tuple[float, float] | None,
        frame_shape: tuple[int, int],
    ) -> bool:
        """Примитивная проверка: центр таблетки рядом с запястьем/ладонью."""
        if hand_center is None:
            return False
        h, w = frame_shape[:2]
        hx, hy = hand_center[0] * w, hand_center[1] * h
        dx = detection.center[0] - hx
        dy = detection.center[1] - hy
        radius = max(60.0, 0.12 * min(w, h))
        return (dx * dx + dy * dy) ** 0.5 <= radius


class HeuristicPillDetector(PillDetector):
    """Бинарный детектор «объект-таблетка в кадре» без нейросети.

    Ищет компактный светлый/окрашенный объект нужной округлости. Намеренно
    не распознаёт вид таблетки — это экономит тысячи размеченных фото
    (см. docs/PLAN.md: единица модели — доза, а не таблетка).

    Ложные срабатывания отсекает привязка к кисти в session.py
    (PillDetector.in_hand) и ручной режим E1..E5.
    """

    def __init__(
        self,
        min_value: int = 165,
        min_area_ratio: float = 4e-4,
        max_area_ratio: float = 2.5e-2,
        min_circularity: float = 0.55,
        max_candidates: int = 5,
    ):
        super().__init__(weights="heuristic")
        self.min_value = min_value
        self.min_area_ratio = min_area_ratio
        self.max_area_ratio = max_area_ratio
        self.min_circularity = min_circularity
        self.max_candidates = max_candidates

    def _ensure(self) -> None:
        try:
            import cv2  # noqa: F401
            import numpy  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("Установи opencv-python numpy") from exc

    def detect(self, frame) -> list[Detection]:
        import cv2
        import numpy as np

        h, w = frame.shape[:2]
        frame_area = float(h * w)

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        value = hsv[..., 2]
        mask = cv2.inRange(value, self.min_value, 255)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        found: list[tuple[float, Detection]] = []
        for contour in contours:
            area = cv2.contourArea(contour)
            ratio = area / frame_area
            if not (self.min_area_ratio <= ratio <= self.max_area_ratio):
                continue
            perimeter = cv2.arcLength(contour, True)
            if perimeter <= 0:
                continue
            circularity = 4.0 * np.pi * area / (perimeter * perimeter)
            if circularity < self.min_circularity:
                continue
            x, y, bw, bh = cv2.boundingRect(contour)
            found.append(
                (
                    ratio,
                    Detection(
                        label="pill",
                        confidence=round(min(circularity, 1.0), 3),
                        bbox=(float(x), float(y), float(x + bw), float(y + bh)),
                        center=(float(x + bw / 2), float(y + bh / 2)),
                    ),
                )
            )

        found.sort(key=lambda item: item[0], reverse=True)
        return [detection for _, detection in found[: self.max_candidates]]
