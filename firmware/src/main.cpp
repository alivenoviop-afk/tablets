/*
 * Таблетница на ESP32.
 * Основа: github.com/sachinchakravarthy/smart-pill-dispenser
 *
 * Публикует событие dose_dispensed в MQTT, чтобы backend открыл сессию
 * видео-верификации. Подписывается на команды dispense.
 *
 * Перед прошивкой замени WIFI_SSID / WIFI_PASS / MQTT_HOST / DEVICE_ID.
 */

#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Stepper.h>
#include <ESP32Servo.h>
#include <time.h>

// ---------- настройки ----------
static const char* WIFI_SSID = "YOUR_WIFI_SSID";
static const char* WIFI_PASS = "YOUR_WIFI_PASSWORD";
static const char* MQTT_HOST = "192.168.1.10";
static const int MQTT_PORT = 1883;
static const char* DEVICE_ID = "dev-001";
static const int COMPARTMENTS = 6;

// ---------- пины ----------
static const int IN1 = 18, IN2 = 19, IN3 = 21, IN4 = 22;
static const int SERVO_PIN = 13;
static const int BUTTON_PIN = 14;
static const int BUZZER_PIN = 25;
static const int LED_GREEN = 26, LED_YELLOW = 27, LED_RED = 32;

Stepper stepper(2048, IN1, IN3, IN2, IN4);  // 28BYJ-48 + ULN2003
Servo gate;
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

int currentCompartment = 0;
unsigned long lastMqttAttempt = 0;
unsigned long lastStatus = 0;
bool buttonLatch = false;

String topicPrefix() { return String("tablets"); }
String eventsTopic() { return topicPrefix() + "/dose/" + DEVICE_ID + "/event"; }
String commandsTopic() { return topicPrefix() + "/dose/" + DEVICE_ID + "/command"; }
String statusTopic() { return topicPrefix() + "/device/" + DEVICE_ID + "/status"; }

// ---------- утилиты ----------
void setLed(int pin, bool on) { digitalWrite(pin, on ? HIGH : LOW); }

void beep(int ms) {
  digitalWrite(BUZZER_PIN, HIGH);
  delay(ms);
  digitalWrite(BUZZER_PIN, LOW);
}

String isoTime() {
  struct tm timeinfo;
  if (!getLocalTime(&timeinfo)) return String(millis());
  char buf[32];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%S", &timeinfo);
  return String(buf);
}

// ---------- механика ----------
void rotateTo(int compartment) {
  compartment = constrain(compartment, 0, COMPARTMENTS - 1);
  int steps = (compartment - currentCompartment + COMPARTMENTS) % COMPARTMENTS;
  steps *= (2048 / COMPARTMENTS);
  stepper.setSpeed(10);
  stepper.step(steps);
  currentCompartment = compartment;
  delay(150);
}

void publishEvent(const String& doseId, int compartment) {
  JsonDocument doc;
  doc["event"] = "dose_dispensed";
  doc["dose_id"] = doseId;
  doc["compartment"] = compartment;
  doc["device_id"] = DEVICE_ID;
  doc["ts"] = isoTime();

  String payload;
  serializeJson(doc, payload);
  mqtt.publish(eventsTopic().c_str(), payload.c_str(), true);  // retain=true
  Serial.println("EVENT " + payload);
}

void dispense(int compartment, const String& doseId) {
  setLed(LED_RED, true);
  rotateTo(compartment);

  gate.write(90);   // открыть шибер
  delay(800);
  gate.write(0);    // закрыть
  delay(200);

  setLed(LED_RED, false);
  setLed(LED_GREEN, true);
  beep(120);
  publishEvent(doseId, compartment);
  delay(400);
  setLed(LED_GREEN, false);
}

// ---------- MQTT ----------
void mqttCallback(char* topic, byte* payload, unsigned int length) {
  String body;
  body.reserve(length);
  for (unsigned int i = 0; i < length; ++i) body += static_cast<char>(payload[i]);

  JsonDocument doc;
  if (deserializeJson(doc, body) != DeserializationError::Ok) return;

  const char* cmd = doc["cmd"];
  if (!cmd || String(cmd) != "dispense") return;

  int compartment = doc["compartment"] | currentCompartment;
  const char* doseId = doc["dose_id"] | "manual";
  dispense(compartment, String(doseId));
}

void reconnectMqtt() {
  if (mqtt.connected()) return;
  if (millis() - lastMqttAttempt < 3000) return;
  lastMqttAttempt = millis();

  setLed(LED_YELLOW, true);
  if (mqtt.connect(DEVICE_ID)) {
    mqtt.subscribe(commandsTopic().c_str());
    setLed(LED_YELLOW, false);
    beep(60);
  }
}

void publishStatus() {
  JsonDocument doc;
  doc["device_id"] = DEVICE_ID;
  doc["state"] = mqtt.connected() ? "online" : "offline";
  doc["compartment"] = currentCompartment;
  doc["uptime_ms"] = millis();
  String payload;
  serializeJson(doc, payload);
  mqtt.publish(statusTopic().c_str(), payload.c_str(), true);
}

// ---------- Arduino ----------
void setup() {
  Serial.begin(115200);

  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_YELLOW, OUTPUT);
  pinMode(LED_RED, OUTPUT);

  stepper.setSpeed(10);
  gate.attach(SERVO_PIN);
  gate.write(0);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.println("\nWiFi OK: " + WiFi.localIP().toString());

  configTime(3 * 3600, 0, "pool.ntp.org", "time.nist.gov");
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(mqttCallback);
}

void loop() {
  mqtt.loop();
  reconnectMqtt();

  bool pressed = digitalRead(BUTTON_PIN) == LOW;
  if (pressed && !buttonLatch) {
    buttonLatch = true;
    dispense(currentCompartment, "manual");
  } else if (!pressed) {
    buttonLatch = false;
  }

  if (millis() - lastStatus > 30000) {
    lastStatus = millis();
    if (mqtt.connected()) publishStatus();
  }
}
