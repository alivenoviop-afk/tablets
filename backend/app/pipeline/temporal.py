"""Детекция глотка по короткому видеоклипу (1–2 секунды).

Два варианта:
  * MMAction2SwallowDetector — 3D-CNN / TSM, дообученный на своих клипах;
  * HeuristicSwallowDetector  — запасной вариант на оптическом потоке области
    под ртом, работает без тяжёлых моделей (для MVP и демо).
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np


class MMAction2SwallowDetector:
    def __init__(
        self,
        config: str,
        checkpoint: str,
        device: str = "cpu",
        score_threshold: float = 0.5,
        swallow_label: str = "swallow",
    ):
        self.config = config
        self.checkpoint = checkpoint
        self.device = device
        self.score_threshold = score_threshold
        self.swallow_label = swallow_label
        self._model = None

    def _ensure(self) -> None:
        if self._model is not None:
            return
        try:
            from mmaction.apis import init_recognizer
        except ImportError as exc:
            raise RuntimeError(
                "MMAction2 не установлен. См. docs/ARCHITECTURE.md"
            ) from exc
        self._model = init_recognizer(
            self.config, self.checkpoint, device=self.device
        )

    def predict(self, video_path: str) -> float:
        """Вернуть вероятность глотка для видеофайла."""
        self._ensure()
        from mmaction.apis import inference_recognizer

        results = inference_recognizer(self._model, video_path)
        for label, score in results:
            if self.swallow_label in str(label):
                return float(score)
        return max((float(s) for _, s in results), default=0.0)

    def predict_frames(self, frames: list) -> float:
        import cv2

        if not frames:
            return 0.0
        h, w = frames[0].shape[:2]
        with NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            path = tmp.name
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 15, (w, h))
        try:
            for frame in frames:
                writer.write(frame)
        finally:
            writer.release()
        try:
            return self.predict(path)
        finally:
            Path(path).unlink(missing_ok=True)


class HeuristicSwallowDetector:
    """Оценка по вертикальному движению в области шеи/нижней челюсти.

    Это НЕ медицинский детектор — только для MVP/демо. Для продакшена используй
    MMAction2SwallowDetector и свой датасет.
    """

    def __init__(self, threshold: float = 2.2, history_sec: float = 1.0, fps: int = 15):
        self.threshold = threshold
        self.buffer: deque = deque(maxlen=max(3, int(history_sec * fps)))

    def predict_frames(self, frames: list) -> float:
        import cv2

        if len(frames) < 3:
            return 0.0
        gray = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
        h, w = gray[0].shape[:2]
        # область под ртом / горло: центральные 40% ширины, 35–65% высоты
        roi = (slice(int(h * 0.35), int(h * 0.65)), slice(int(w * 0.30), int(w * 0.70)))

        motion = 0.0
        for prev, curr in zip(gray, gray[1:]):
            a, b = prev[roi], curr[roi]
            flow = cv2.calcOpticalFlowFarneback(
                a, b, None, 0.5, 3, 15, 3, 5, 1.2, 0
            )
            motion += float(np.mean(np.abs(flow[..., 1])))
        score = motion / max(1, len(gray) - 1)
        return float(np.clip(score / (self.threshold * 2.0), 0.0, 1.0))

    def predict(self, video_path: str) -> float:
        import cv2

        cap = cv2.VideoCapture(video_path)
        frames = []
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frames.append(frame)
        cap.release()
        return self.predict_frames(frames)
