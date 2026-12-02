"""Оркестратор верификационной сессии: кадр -> детекторы -> события -> FSM."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .fsm import Decision, DecisionConfig, DecisionEngine, EventType
from .landmarks import LandmarkExtractor, LandmarkResult
from .pill_classifier import HeuristicPillClassifier
from .pill_detector import HeuristicPillDetector
from .temporal import HeuristicSwallowDetector


@dataclass
class SessionConfig:
    window_sec: float = 60.0
    hand_mouth_threshold: float = 0.14
    mouth_open_threshold: float = 0.045
    swallow_threshold: float = 0.55
    swallow_window_frames: int = 15
    hand_pocket_y: float = 0.75
    face_cue_threshold: float = 0.62
    pill_type_confidence_min: float = 0.35


@dataclass
class VerificationSession:
    dose_id: str
    config: SessionConfig = field(default_factory=SessionConfig)
    extractor: LandmarkExtractor = field(default_factory=LandmarkExtractor)
    pill_detector: HeuristicPillDetector = field(default_factory=HeuristicPillDetector)
    pill_classifier: HeuristicPillClassifier = field(default_factory=HeuristicPillClassifier)
    swallow_detector: object = field(default_factory=HeuristicSwallowDetector)
    engine: object = None
    on_event: Callable[[EventType, float, dict], None] | None = None

    def __post_init__(self) -> None:
        # движок можно передать извне — тогда кадровый путь и ручной (E1..E5)
        # работают с одним и тем же состоянием сессии
        self.engine = getattr(self, "engine", None) or DecisionEngine(
            DecisionConfig(window_sec=self.config.window_sec)
        )
        self._started_at: float | None = None
        self._pill_visible_prev = False
        self._pill_gone_emitted = False
        self._swallow_emitted = False
        self._frames: list = []

    # ---------- публичный API ----------

    def push_frame(self, frame, ts_sec: float) -> LandmarkResult | None:
        """Подать следующий кадр. `ts_sec` — секунды от начала сессии."""
        if self.engine.is_finalized:
            return None
        if self._started_at is None:
            self._started_at = ts_sec
        elapsed = ts_sec - self._started_at
        if elapsed > self.config.window_sec:
            return None

        landmarks = self.extractor.extract(frame, timestamp_ms=int(elapsed * 1000))
        pills = self.pill_detector.detect(frame)
        h, w = frame.shape[:2]

        pill_in_hand = any(
            self.pill_detector.in_hand(p, landmarks.hand_center, (h, w)) for p in pills
        )

        # E1 — таблетка в руке + тип таблетки
        if pill_in_hand:
            self._emit(EventType.PILL_IN_HAND, elapsed, count=len(pills))
            pill_type = self.pill_classifier.classify(frame, pills[0])
            if pill_type.confidence >= self.config.pill_type_confidence_min:
                self._emit(
                    EventType.PILL_TYPE,
                    elapsed,
                    label=pill_type.label,
                    confidence=pill_type.confidence,
                )
        self._pill_visible_prev = pill_in_hand

        # Мимика: признаки имитации по blendshapes + взгляд
        cue_map = {
            "face_tension": EventType.FACE_TENSION,
            "gaze_aversion": EventType.GAZE_AVERSION,
            "lip_press": EventType.LIP_PRESS,
            "fake_smile": EventType.FAKE_SMILE,
        }
        for cue_name, event_type in cue_map.items():
            value = landmarks.expression_scores.get(cue_name, 0.0)
            if value >= self.config.face_cue_threshold:
                self._emit(event_type, elapsed, score=round(value, 3))

        # E2 — поднесение ко рту
        if (
            landmarks.hand_to_mouth_distance is not None
            and landmarks.hand_to_mouth_distance < self.config.hand_mouth_threshold
        ):
            self._emit(
                EventType.HAND_TO_MOUTH,
                elapsed,
                distance=round(landmarks.hand_to_mouth_distance, 4),
            )
            if pill_in_hand:
                self._emit(EventType.PILL_REMAINING, elapsed)

        # E3 — рот открыт
        if (
            landmarks.mouth_openness is not None
            and landmarks.mouth_openness > self.config.mouth_open_threshold
        ):
            self._emit(EventType.MOUTH_OPEN, elapsed)

        # Анти-события: сокрытие
        if pills and landmarks.hand_center and landmarks.hand_center[1] > self.config.hand_pocket_y:
            self._emit(EventType.HAND_TO_POCKET, elapsed)
        if landmarks.hand_count >= 2 and pill_in_hand:
            self._emit(EventType.HAND_CONCEALED, elapsed)

        # E5 — таблетка исчезла
        if self.engine.current().signals["hand_to_mouth"] and not pill_in_hand:
            self._pill_gone_emitted = True
        if self._pill_gone_emitted and not self._already_emitted(EventType.PILL_GONE):
            self._emit(EventType.PILL_GONE, elapsed)

        # E4 — глоток по короткому окну кадров
        self._frames.append(frame)
        if len(self._frames) >= self.config.swallow_window_frames:
            window = list(self._frames[-self.config.swallow_window_frames:])
            prob = self.swallow_detector.predict_frames(window)
            if (
                prob >= self.config.swallow_threshold
                and not self._swallow_emitted
                and self.engine.current().signals["hand_to_mouth"]
            ):
                self._swallow_emitted = True
                self._emit(EventType.SWALLOW, elapsed, probability=round(prob, 3))

        return landmarks

    def close(self) -> Decision:
        self._emit(EventType.WINDOW_CLOSED, self.config.window_sec)
        return self.engine.finalize()

    # ---------- внутреннее ----------

    def _already_emitted(self, event_type: EventType) -> bool:
        return any(e.type is event_type for e in self.engine.events)

    def _emit(self, event_type: EventType, ts: float, **payload) -> None:
        if self._already_emitted(event_type) and event_type not in {
            EventType.PILL_IN_HAND,
            EventType.HAND_TO_MOUTH,
            EventType.MOUTH_OPEN,
            EventType.PILL_TYPE,  # тип может измениться если таблеток несколько
        }:
            return
        self.engine.ingest(event_type, ts, **payload)
        if self.on_event:
            self.on_event(event_type, ts, payload)
