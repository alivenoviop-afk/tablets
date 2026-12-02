"""Тесты шины событий и офлайн-очереди."""

import pytest

from backend.app.bus import BusUnavailable, InMemoryBus, OfflineQueue, topic_matches


def test_topic_wildcards():
    assert topic_matches("tablets/dose/+/command", "tablets/dose/dev-001/command")
    assert not topic_matches("tablets/dose/+/command", "tablets/dose/dev-001/event")
    assert topic_matches("tablets/#", "tablets/a/b/c")
    assert not topic_matches("a/b", "a/b/c")


def test_publish_reaches_matching_subscriber():
    bus = InMemoryBus()
    received = []
    bus.subscribe("tablets/dose/+/command", lambda t, p: received.append((t, p)))
    bus.publish("tablets/dose/dev-001/command", {"cmd": "dispense"})

    assert len(received) == 1
    assert received[0][0] == "tablets/dose/dev-001/command"
    assert received[0][1]["cmd"] == "dispense"


def test_publish_raises_when_bus_is_down():
    bus = InMemoryBus()
    bus.connected = False
    with pytest.raises(BusUnavailable):
        bus.publish("a/b", {})


def test_offline_queue_buffers_until_reconnect():
    bus = InMemoryBus()
    received = []
    bus.subscribe("a/b", lambda t, p: received.append(p))
    queue = OfflineQueue(bus)

    bus.connected = False
    assert queue.push("a/b", {"n": 1}) is False
    assert len(queue) == 1
    assert received == []

    bus.connected = True
    assert queue.flush() == 1
    assert len(queue) == 0
    assert received == [{"n": 1}]


def test_retained_message_is_stored():
    bus = InMemoryBus()
    bus.publish("a/b", {"n": 7}, retain=True)
    assert bus.retained("a/b") == {"n": 7}
    assert bus.retained("x/y") is None


def test_failing_subscriber_does_not_break_bus():
    bus = InMemoryBus()
    ok = []
    bus.subscribe("a/b", lambda t, p: 1 / 0)
    bus.subscribe("a/b", lambda t, p: ok.append(p))
    bus.publish("a/b", {"n": 1})
    assert ok == [{"n": 1}]
