"""Шина событий: опубликовано так же, как MQTT, но в одном процессе.

Позже InMemoryBus заменяется на MqttBridge без изменения кода потребителей —
те же topic-шаблоны, те же payload.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

log = logging.getLogger(__name__)

Handler = Callable[[str, dict], object]


class BusUnavailable(RuntimeError):
    """Канал недоступен — сообщение уходит в офлайн-очередь."""


def topic_matches(pattern: str, topic: str) -> bool:
    p = pattern.split("/")
    t = topic.split("/")
    for i, segment in enumerate(p):
        if segment == "#":
            return True
        if i >= len(t):
            return False
        if segment == "+":
            continue
        if segment != t[i]:
            return False
    return len(p) == len(t)


class InMemoryBus:
    # Сколько последних сообщений храним для отладки: раньше список рос
    # бесконечно и медленно съедал память при длительной работе.
    HISTORY_LIMIT = 500

    def __init__(self) -> None:
        self._subs: list[tuple[str, Handler]] = []
        self._retained: dict[str, dict] = {}
        self.connected = True
        self.published: list[tuple[str, dict]] = []

    def subscribe(self, pattern: str, handler: Handler) -> None:
        self._subs.append((pattern, handler))

    def publish(self, topic: str, payload: dict, retain: bool = False) -> list:
        if not self.connected:
            raise BusUnavailable(f"Шина недоступна: {topic}")
        results: list = []
        for pattern, handler in list(self._subs):
            if topic_matches(pattern, topic):
                try:
                    results.append(handler(topic, dict(payload)))
                except Exception:  # noqa: BLE001 — один слушатель не должен ронять шину
                    log.exception("Обработчик упал: %s", pattern)
        self.published.append((topic, dict(payload)))
        if len(self.published) > self.HISTORY_LIMIT:
            del self.published[: len(self.published) - self.HISTORY_LIMIT]
        if retain:
            self._retained[topic] = dict(payload)
        return results

    def retained(self, topic: str) -> dict | None:
        return self._retained.get(topic)

    def reset(self) -> None:
        self._subs.clear()
        self._retained.clear()
        self.published.clear()


class OfflineQueue:
    """Офлайн-очередь: пытается отправить сразу, иначе копит до reconnect."""

    def __init__(self, bus: InMemoryBus) -> None:
        self._bus = bus
        self._items: list[tuple[str, dict, bool]] = []

    def push(self, topic: str, payload: dict, retain: bool = True) -> bool:
        """True — отправлено сразу, False — лежит в очереди."""
        if self._send(topic, payload, retain):
            return True
        self._items.append((topic, dict(payload), retain))
        return False

    def flush(self) -> int:
        sent = 0
        while self._items:
            topic, payload, retain = self._items[0]
            if not self._send(topic, payload, retain):
                break
            self._items.pop(0)
            sent += 1
        return sent

    def _send(self, topic: str, payload: dict, retain: bool) -> bool:
        try:
            self._bus.publish(topic, payload, retain=retain)
            return True
        except BusUnavailable:
            return False

    def __len__(self) -> int:
        return len(self._items)
