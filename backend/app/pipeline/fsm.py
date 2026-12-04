"""Ядро изобретения: машина состояний верификации приёма таблетки.

Модуль не зависит от ML-библиотек и БД — его можно тестировать сразу после
клонирования репозитория.

Поток событий:
    DOSE_DISPENSED
      -> PILL_IN_HAND (E1)
      -> HAND_TO_MOUTH (E2)
      -> MOUTH_OPEN (E3)
      -> SWALLOW (E4)
      -> PILL_GONE (E5)
      -> WINDOW_CLOSED

Любая «анти-последовательность» даёт verdict SUSPICIOUS с кодом причины.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EventType(str, Enum):
    DOSE_DISPENSED = "dose_dispensed"
    PILL_IN_HAND = "pill_in_hand"          # E1
    HAND_TO_MOUTH = "hand_to_mouth"        # E2
    MOUTH_OPEN = "mouth_open"              # E3
    SWALLOW = "swallow"                    # E4
    PILL_GONE = "pill_gone"                # E5

    # Анти-события (сигналы обмана)
    PILL_REMAINING = "pill_remaining"      # таблетка осталась в ладони ПОСЛЕ поднесения
    HAND_TO_POCKET = "hand_to_pocket"      # рука с таблеткой ушла в карман/за спину
    HAND_CONCEALED = "hand_concealed"      # вторая рука закрывает ладонь
    PILL_PLACED = "pill_placed"            # таблетка положена на стол/в стакан

    # Тип таблетки и мимика
    PILL_TYPE = "pill_type"                # распознанный тип (payload: label, confidence)
    FACE_TENSION = "face_tension"          # напряжение бровей/челюсти
    GAZE_AVERSION = "gaze_aversion"        # взгляд в сторону
    LIP_PRESS = "lip_press"                # сжатые губы
    FAKE_SMILE = "fake_smile"              # асимметричная улыбка

    WINDOW_CLOSED = "window_closed"


class Verdict(str, Enum):
    PENDING = "pending"
    TAKEN = "taken"
    MISSED = "missed"
    SUSPICIOUS = "suspicious"


class Reason(str, Enum):
    NO_PILL_SEEN = "NO_PILL_SEEN"
    NO_HAND_TO_MOUTH = "NO_HAND_TO_MOUTH"
    NO_SWALLOW = "NO_SWALLOW"
    PILL_REMAINING = "PILL_REMAINING"
    CONCEALED_TO_POCKET = "CONCEALED_TO_POCKET"
    HAND_COVERED = "HAND_COVERED"
    PILL_PLACED = "PILL_PLACED"
    PILL_TYPE_MISMATCH = "PILL_TYPE_MISMATCH"
    FACE_TENSION = "FACE_TENSION"
    GAZE_AVERSION = "GAZE_AVERSION"
    LIP_PRESS = "LIP_PRESS"
    FAKE_SMILE = "FAKE_SMILE"
    INCOMPLETE_EVIDENCE = "INCOMPLETE_EVIDENCE"


@dataclass
class DecisionConfig:
    window_sec: float = 60.0
    require_mouth_open: bool = False
    swallow_max_delay_sec: float = 8.0
    order_tolerance_sec: float = 0.3
    expected_pill_type: str | None = None


@dataclass(frozen=True)
class Event:
    type: EventType
    ts: float = 0.0
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    confidence: float
    reasons: list[str]
    signals: dict[str, bool]
    pill_type: str | None = None


class DecisionEngine:
    def __init__(self, config: DecisionConfig | None = None):
        self.config = config or DecisionConfig()
        self._events: list[Event] = []
        self._first_ts: dict[str, float] = {}
        self._suspicions: set[Reason] = set()
        self._pill_type: str | None = None
        self._verdict: Verdict = Verdict.PENDING
        self._finalized: bool = False

    # ---------- публичный API ----------

    @property
    def verdict(self) -> Verdict:
        return self._verdict

    @property
    def is_finalized(self) -> bool:
        return self._finalized

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events)

    def ingest(
        self,
        event: EventType | str | Event,
        ts: float | None = None,
        **payload: Any,
    ) -> Decision:
        """Добавить событие. Возвращает текущее (промежуточное) решение."""
        if self._finalized:
            raise RuntimeError("Сессия уже закрыта finalize()")

        if isinstance(event, Event):
            ev = event
        else:
            et = EventType(event) if isinstance(event, str) else event
            if not isinstance(et, EventType):
                raise TypeError(f"Ожидался EventType/str/Event, получен {type(event)!r}")
            ev = Event(type=et, ts=float(ts or 0.0), payload=payload)

        self._events.append(ev)
        self._first_ts.setdefault(ev.type.value, ev.ts)
        self._apply(ev)
        return self.current()

    def current(self) -> Decision:
        signals = self._signals()
        verdict = self._verdict if self._finalized else Verdict.PENDING
        return Decision(
            verdict=verdict,
            confidence=self._confidence(verdict, signals),
            reasons=self._reasons(verdict, signals),
            signals=signals,
            pill_type=self._pill_type,
        )

    def finalize(self) -> Decision:
        """Закрыть окно наблюдения и выдать итоговый verdict."""
        signals = self._signals()

        nothing_happened = (
            not signals["pill_in_hand"]
            and not signals["hand_to_mouth"]
            and not signals["swallow"]
            and not self._suspicions
        )
        full_chain = (
            signals["pill_in_hand"]
            and signals["hand_to_mouth"]
            and signals["swallow"]
            and signals["pill_gone"]
            and (signals["mouth_open"] or not self.config.require_mouth_open)
        )

        if nothing_happened:
            self._verdict = Verdict.MISSED
        elif self._suspicions:
            self._verdict = Verdict.SUSPICIOUS
        elif full_chain:
            self._verdict = Verdict.TAKEN
        else:
            self._verdict = Verdict.SUSPICIOUS

        self._finalized = True
        return self.current()

    def reset(self) -> None:
        self.__init__(self.config)

    # ---------- внутренняя логика ----------

    def _has(self, event_type: EventType) -> bool:
        return event_type.value in self._first_ts

    def _first(self, event_type: EventType) -> float | None:
        return self._first_ts.get(event_type.value)

    def _apply(self, ev: Event) -> None:
        hand_ts = self._first(EventType.HAND_TO_MOUTH)
        tol = self.config.order_tolerance_sec

        if ev.type is EventType.PILL_TYPE:
            label = (ev.payload or {}).get("label")
            if label:
                self._pill_type = str(label)
                expected = self.config.expected_pill_type
                if expected and self._pill_type.lower() != str(expected).lower():
                    self._suspicions.add(Reason.PILL_TYPE_MISMATCH)
            return

        face_reasons = {
            EventType.FACE_TENSION: Reason.FACE_TENSION,
            EventType.GAZE_AVERSION: Reason.GAZE_AVERSION,
            EventType.LIP_PRESS: Reason.LIP_PRESS,
            EventType.FAKE_SMILE: Reason.FAKE_SMILE,
        }
        if ev.type in face_reasons:
            self._suspicions.add(face_reasons[ev.type])
            return

        if ev.type in {
            EventType.DOSE_DISPENSED,
            EventType.PILL_IN_HAND,
            EventType.HAND_TO_MOUTH,
            EventType.MOUTH_OPEN,
            EventType.SWALLOW,
            EventType.WINDOW_CLOSED,
        }:
            return

        if ev.type is EventType.PILL_GONE:
            if not self._has(EventType.PILL_IN_HAND):
                self._suspicions.add(Reason.NO_PILL_SEEN)
            return

        if ev.type is EventType.PILL_REMAINING:
            if hand_ts is not None and ev.ts >= hand_ts - tol:
                self._suspicions.add(Reason.PILL_REMAINING)
            return

        if ev.type is EventType.HAND_TO_POCKET:
            if self._has(EventType.PILL_IN_HAND):
                self._suspicions.add(Reason.CONCEALED_TO_POCKET)
            return

        if ev.type is EventType.HAND_CONCEALED:
            if self._has(EventType.PILL_IN_HAND):
                self._suspicions.add(Reason.HAND_COVERED)
            return

        if ev.type is EventType.PILL_PLACED:
            self._suspicions.add(Reason.PILL_PLACED)
            return

    def _swallow_valid(self) -> bool:
        swallow_ts = self._first(EventType.SWALLOW)
        hand_ts = self._first(EventType.HAND_TO_MOUTH)
        if swallow_ts is None or hand_ts is None:
            return False
        tol = self.config.order_tolerance_sec
        if swallow_ts < hand_ts - tol:
            return False
        if swallow_ts > hand_ts + self.config.swallow_max_delay_sec:
            return False
        return True

    def _signals(self) -> dict[str, bool]:
        return {
            "pill_in_hand": self._has(EventType.PILL_IN_HAND),
            "hand_to_mouth": self._has(EventType.HAND_TO_MOUTH),
            "mouth_open": self._has(EventType.MOUTH_OPEN),
            "swallow": self._swallow_valid(),
            "pill_gone": self._has(EventType.PILL_GONE),
        }

    def _confidence(self, verdict: Verdict, signals: dict[str, bool]) -> float:
        keys = ["pill_in_hand", "hand_to_mouth", "swallow", "pill_gone"]
        if self.config.require_mouth_open:
            keys.append("mouth_open")
        score = sum(signals[k] for k in keys) / len(keys)

        if verdict is Verdict.TAKEN:
            base = 0.6 + 0.4 * score
        elif verdict is Verdict.SUSPICIOUS:
            base = 0.85
        elif verdict is Verdict.MISSED:
            base = 0.92
        else:
            base = score

        # Любое замечание (рука в кармане, таблетка осталась, мимика…)
        # снижает уверенность — иначе «процент» не отражает качество приёма.
        penalty = 0.15 * len(self._suspicions)
        return round(max(0.05, base - penalty), 2)

    def _reasons(self, verdict: Verdict, signals: dict[str, bool]) -> list[str]:
        reasons = [r.value for r in sorted(self._suspicions, key=lambda r: r.value)]
        if verdict is Verdict.SUSPICIOUS and not reasons:
            if not signals["pill_in_hand"]:
                reasons.append(Reason.NO_PILL_SEEN.value)
            if not signals["hand_to_mouth"]:
                reasons.append(Reason.NO_HAND_TO_MOUTH.value)
            if not signals["swallow"]:
                reasons.append(Reason.NO_SWALLOW.value)
            if not reasons:
                reasons.append(Reason.INCOMPLETE_EVIDENCE.value)
        return reasons
