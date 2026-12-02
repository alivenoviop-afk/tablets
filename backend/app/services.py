"""Виртуальная таблетница и открытие сессий верификации.

Оба класса подписаны на шину. Когда настанет время реального ESP32 —
VirtualDispenser отключается, сообщение приходит прямо от устройства по MQTT,
а SessionOpener остаётся без изменений.
"""

from __future__ import annotations

import uuid

from .bus import InMemoryBus, OfflineQueue
from .config import get_settings
from .db import Dose, SessionLocal, VerificationSession

settings = get_settings()
PREFIX = settings.mqtt_topic_prefix


def command_topic(device_id: str) -> str:
    return f"{PREFIX}/dose/{device_id}/command"


def event_topic(device_id: str) -> str:
    return f"{PREFIX}/dose/{device_id}/event"


class VirtualDispenser:
    """Принимает команду выдачи, публикует событие dose_dispensed."""

    def __init__(self, bus: InMemoryBus):
        self.bus = bus
        self.queue = OfflineQueue(bus)

    def handle(self, topic: str, payload: dict) -> dict:
        device_id = topic.split("/")[-2]
        event = {
            "event": "dose_dispensed",
            "dose_id": payload.get("dose_id"),
            "compartment": int(payload.get("compartment", 0)),
            "device_id": device_id,
            "ts": payload.get("ts"),
        }
        self.queue.push(event_topic(device_id), event, retain=True)
        return event

    @property
    def queue_size(self) -> int:
        return len(self.queue)

    def flush(self) -> int:
        return self.queue.flush()


class SessionOpener:
    """Открывает сессию верификации на событие выдачи, дедупликация по dose_id."""

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self.last_session_id: str | None = None

    def handle(self, topic: str, payload: dict) -> str | None:
        dose_id = payload.get("dose_id")
        if not dose_id or dose_id in self._seen:
            return None

        db = SessionLocal()
        try:
            dose = db.get(Dose, dose_id)
            if dose is None:
                return None
            self._seen.add(dose_id)
            dose.status = "dispensed"
            session = VerificationSession(
                id=str(uuid.uuid4()),
                dose_id=dose.id,
                device_id=payload.get("device_id") or dose.device_id or "",
                window_sec=60.0,
                status="open",
            )
            db.add(session)
            db.commit()
            self.last_session_id = session.id
            return session.id
        finally:
            db.close()

    def reset(self) -> None:
        self._seen.clear()
        self.last_session_id = None
