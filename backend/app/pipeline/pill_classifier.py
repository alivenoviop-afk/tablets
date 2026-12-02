"""Классификация типов таблеток.

Два варианта:
  * HeuristicPillClassifier — цвет + форма, без нейросети и без датасета (по умолчанию);
  * EmbeddingPillClassifier — few-shot: ResNet18-эмбеддинги + косинусная близость
    к эталонным фото (ePillID / NLM Pillbox). Требует torch + torchvision.

Результат попадает в FSM событием PILL_TYPE и сверяется с ожидаемым типом дозы.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .pill_detector import Detection

COLOR_RANGES = (
    ("red", 0, 12),
    ("orange", 12, 25),
    ("yellow", 25, 40),
    ("green", 40, 85),
    ("blue", 85, 130),
    ("purple", 130, 168),
    ("red", 168, 180),
)


@dataclass(frozen=True)
class PillType:
    label: str
    confidence: float
    color: str = ""
    shape: str = ""


class HeuristicPillClassifier:
    """Быстрая классификация: «белая круглая», «красная капсула» и т.п.

    Не претендует на точное определение препарата — для этого нужен few-shot
    вариант или справочник NLM. Здесь достаточно различить типы, чтобы
    поймать подмену таблетки.
    """

    def classify(self, frame, detection: Detection) -> PillType:
        import cv2
        import numpy as np

        x1, y1, x2, y2 = (int(v) for v in detection.bbox)
        crop = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        if crop.size == 0:
            return PillType(label="unknown", confidence=0.0)

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        hue = hsv[..., 0]
        sat = hsv[..., 1]
        val = hsv[..., 2]

        saturated = (sat > 45) & (val > 60)
        if int(saturated.sum()) > max(4, crop.shape[0] * crop.shape[1] // 10):
            median_hue = float(np.median(hue[saturated]))
            color = "gray"
            for name, low, high in COLOR_RANGES:
                if low <= median_hue < high:
                    color = name
                    break
        else:
            mean_sat = float(np.mean(sat))
            mean_val = float(np.mean(val))
            if mean_sat < 45 and mean_val > 150:
                color = "white"
            elif mean_val < 75:
                color = "dark"
            else:
                color = "gray"

        h, w = crop.shape[:2]
        ratio = max(w, h) / max(1, min(w, h))
        if ratio >= 1.75:
            shape = "capsule"
        elif ratio >= 1.28:
            shape = "oval"
        else:
            shape = "round"

        confidence = round(min(0.95, max(0.35, detection.confidence)), 2)
        return PillType(
            label=f"{color}_{shape}",
            confidence=confidence,
            color=color,
            shape=shape,
        )


class EmbeddingPillClassifier:
    """Few-shot распознавание по эталонным изображениям из ePillID.

    Каждая подпапка reference_dir — один тип, внутри фото двух сторон таблетки.
    """

    def __init__(self, reference_dir: str, device: str = "cpu", min_similarity: float = 0.72):
        self.reference_dir = Path(reference_dir)
        self.device = device
        self.min_similarity = min_similarity
        self._model = None
        self._transform = None
        self._refs: list[tuple[str, object]] = []

    def _ensure(self) -> None:
        if self._model is not None:
            return
        try:
            import torch
            from PIL import Image
            from torchvision.models import ResNet18_Weights, resnet18
        except ImportError as exc:
            raise RuntimeError(
                "Для few-shot классификатора нужны torch и torchvision"
            ) from exc

        weights = ResNet18_Weights.DEFAULT
        model = resnet18(weights=weights)
        model.fc = torch.nn.Identity()
        model.to(self.device).eval()
        self._model = model
        self._transform = weights.transforms()

        for folder in sorted(p for p in self.reference_dir.iterdir() if p.is_dir()):
            for image_path in sorted(folder.glob("*.*")):
                with Image.open(image_path) as image:
                    tensor = self._transform(image.convert("RGB")).unsqueeze(0).to(self.device)
                with torch.no_grad():
                    vector = model(tensor).flatten()
                vector = vector / (vector.norm() + 1e-8)
                self._refs.append((folder.name, vector.cpu()))

    def classify(self, frame, detection: Detection) -> PillType:
        import cv2
        import torch
        from PIL import Image

        self._ensure()
        x1, y1, x2, y2 = (int(v) for v in detection.bbox)
        crop = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        if crop.size == 0 or not self._refs:
            return PillType(label="unknown", confidence=0.0)

        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        tensor = self._transform(Image.fromarray(rgb)).unsqueeze(0).to(self.device)
        with torch.no_grad():
            vector = self._model(tensor).flatten()
        vector = vector / (vector.norm() + 1e-8)

        best_name, best_score = "unknown", 0.0
        for name, reference in self._refs:
            score = float(torch.dot(vector.cpu(), reference))
            if score > best_score:
                best_name, best_score = name, score

        label = best_name if best_score >= self.min_similarity else "unknown"
        return PillType(label=label, confidence=round(best_score, 3))
