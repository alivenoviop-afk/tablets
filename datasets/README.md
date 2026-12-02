# Данные: что брать, что собирать самим

## Готовые открытые источники

| Задача | Источник | Объём / лицензия | Зачем |
|---|---|---|---|
| Таблетки (id) | [ePillID](https://github.com/usuyama/ePillID-benchmark) | 13k фото, 9804 класса, MIT, CVPR'20 | metric learning, few-shot распознавание |
| Таблетки (фото) | [NIH NLM PIR](https://pir.nlm.nih.gov/challenge/), [Pillbox](https://pillbox.nlm.nih.gov/) | открытый | эталонные снимки |
| Таблетки (детекция) | [Ultralytics Medical-pills](https://huggingface.co/datasets/Ultralytics/Medical-pills) | YOLO-разметка | сразу для обучения YOLO |
| FDA-лейблы | [HHS/pillbox-data-process](https://github.com/HHS/pillbox-data-process) | открытый | метаданные препаратов |
| Руки / лицо | [MediaPipe](https://github.com/google-ai-edge/mediapipe) | 37.8k★, Apache-2.0 | landmarks руки, рта, позы |
| Жесты руки | [IPN Hand](https://github.com/GibranBenitez/IPN-hand) | 4000 жестов, 800k кадров, 50 чел. | предобучение жестов |
| Эгоцентрические видео | [Ego4D](https://ego4d-data.org/), [EPIC-KITCHENS-100](https://epic-kitchens.github.io/2021/) | сотни часов | «рука → объект → рот», синтетика |
| Видео-действия | [MMAction2](https://github.com/open-mmlab/mmaction2) | 5.2k★, Apache-2.0 | TSM/SlowFast, чекпоинты Kinetics |
| Глоток (видео) | [BME-AI-Lab](https://github.com/BME-AI-Lab/Depth_Video_Data_Swallow_Classification_Dataset) | датасет + train.py | точка старта для глотка |
| Глоток (медицина) | [ResearchgroupMITI](https://github.com/ResearchgroupMITI/swallow-detection) | манометрия | архитектура, не камера |
| Приверженность | [DoseMate, JMLR v248](https://raw.githubusercontent.com/mlresearch/v248/main/assets/nzeyimana24a/nzeyimana24a.pdf) | — | реальная оценка в 4 окружениях |
| Сомнительные случаи | [AdCare-VLM, arXiv:2505.00275](https://arxiv.org/pdf/2505.00275) | 806 видео (приватн.) | идея разметки `ambiguous` |

## Чего НЕТ в открытом доступе

Готового датасета «человек прячет таблетку / имитирует глоток перед телефонной камерой» — нет. Его нужно собрать.

### План сбора (цель ≈ 2–3 тыс. клипов)

| Сценарий | Что снимаем | Метка |
|---|---|---|
| 1. Норма | таблетка → рот → глоток | `taken` |
| 2. Прячет | рука с таблеткой уходит в карман/за спину | `suspicious / CONCEALED_TO_POCKET` |
| 3. «Показ» | поднёс ко рту, таблетка осталась в ладони | `suspicious / PILL_REMAINING` |
| 4. Подмена | положил на стол / в стакан, сделал вид, что выпил | `suspicious / PILL_PLACED` |
| 5. Ложные срабатывания | разговор, кашель, питьё воды без таблетки | `missed` / `taken`-без-таблетки |

Рекомендации: 15–25 испытуемых, по 10–15 повторов, 3 ракурса, разное освещение. 70% можно синтезировать: наложить спрайты таблеток из ePillID на видео Ego4D/EPIC-KITCHENS.

## Схема разметки CVAT

Атрибуты кадра/трекa:

```
pill_in_hand     bool
hand_to_mouth    bool
mouth_open       bool
swallow          bool      # только интервал 1–2 с
pill_gone        bool
pill_placed      bool
hand_to_pocket   bool
hand_concealed   bool
verdict          taken | missed | suspicious
confidence       0..1
```

Эти же имена совпадают с `EventType` в `backend/app/pipeline/fsm.py`.

## Приватность

Видео пациента — персональные данные (в РФ: 152-ФЗ). Храни короткие клипы (1–3 с) вокруг события, шифруй, по возможности обрабатывай на устройстве и отправляй только координаты/вердикт.
