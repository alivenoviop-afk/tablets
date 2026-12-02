# Прошивка таблетницы (ESP32)

Основой служит проект https://github.com/sachinchakravarthy/smart-pill-dispenser — там же есть схема и STL-модели.

## Комплектующие

| Компонент | Кол-во | Примечание |
|---|---|---|
| ESP32 Dev Module | 1 | WiFi |
| 28BYJ-48 + ULN2003 | 1 | поворот поддона, 6 отсеков |
| SG90 | 1 | шибер (затвор) |
| Кнопка, buzzer, 3×LED | — | ручной выдачи и индикация |
| HX711 + тензодатчик | опц. | подтверждение, что таблетка выпала |

## Пины

См. таблицу в `src/main.cpp`. Источник: `IN1=18, IN2=19, IN3=21, IN4=22, servo=13, button=14, buzzer=25, LEDs=26/27/32`.

## Запуск

```powershell
cd firmware
pio run --target upload
pio device monitor
```

Замени в `src/main.cpp`: `WIFI_SSID`, `WIFI_PASS`, `MQTT_HOST`, `DEVICE_ID`.

## Протокол

**Команда от сервера** → `tablets/dose/{device_id}/command`
```json
{"cmd":"dispense","dose_id":"uuid","compartment":2,"ts":"2026-11-23T08:00:00"}
```

**Событие от устройства** → `tablets/dose/{device_id}/event` (retain)
```json
{"event":"dose_dispensed","dose_id":"uuid","compartment":2,"device_id":"dev-001","ts":"..."}
```

**Статус** → `tablets/device/{device_id}/status` (retain, каждые 30 с).
