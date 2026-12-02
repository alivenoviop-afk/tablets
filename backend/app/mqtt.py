"""Мост MQTT между таблетницей и backend.

Если paho-mqtt не установлен или брокер недоступен — работает в режиме no-op,
чтобы API и тесты FSM запускались без железa.
"""

import json
import logging
from datetime import datetime, timezone

from .config import Settings

log = logging.getLogger(__name__)


class MqttBridge:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None
        self.connected = False

    def connect(self) -> bool:
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log.warning("paho-mqtt не установлен — MQTT отключён (no-op режим)")
            return False

        try:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.connect(self.settings.mqtt_host, self.settings.mqtt_port, keepalive=30)
            client.loop_start()
            self._client = client
            log.info("MQTT подключён к %s:%s", self.settings.mqtt_host, self.settings.mqtt_port)
            return True
        except Exception as exc:  # брокер может быть не поднят
            log.warning("MQTT недоступен: %s — работаем без него", exc)
            return False

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = True
        prefix = self.settings.mqtt_topic_prefix
        client.subscribe(f"{prefix}/dose/+/event")
        client.subscribe(f"{prefix}/device/+/status")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = False

    def publish(self, topic: str, payload: dict) -> bool:
        if self._client is None:
            log.info("[MQTT no-op] %s -> %s", topic, payload)
            return False
        info = self._client.publish(topic, json.dumps(payload), qos=1, retain=False)
        return info.rc == 0

    def publish_dispense(self, device_id: str, dose_id: str, compartment: int) -> bool:
        topic = f"{self.settings.mqtt_topic_prefix}/dose/{device_id}/command"
        return self.publish(
            topic,
            {
                "cmd": "dispense",
                "dose_id": dose_id,
                "compartment": compartment,
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        )

    def disconnect(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
