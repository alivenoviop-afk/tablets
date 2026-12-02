# ИИ: типы таблеток и мимика

## 1. Классификация типов таблеток

`backend/app/pipeline/pill_classifier.py`

### Базовый режим (по умолчанию) — `HeuristicPillClassifier`

По вырезанному детектором фрагменту определяет **цвет + форму**:
`white_round`, `red_capsule`, `blue_oval` и т.п. Никакой нейросети и датасета,
работает на OpenCV. Этого достаточно, чтобы поймать **подмену таблетки**:
в дозе хранится `expected_pill_type`, и при несовпадении FSM выдает
`SUSPICIOUS / PILL_TYPE_MISMATCH`.

⚠️ Это грубая классификация («капсула/круглая, красная/белая»), а не
идентификация препарата по названию.

### Апгрейд — `EmbeddingPillClassifier` (few-shot)

Тот же подход, что в **ePillID** (CVPR 2020, MIT): один-два эталонных снимка
на тип → ResNet18-эмбеддинги → косинусная близость.

```powershell
pip install torch torchvision
# эталонные фото: datasets/pill_refs/<тип>/*.jpg (две стороны таблетки)
```

В `pipeline/session.py` заменить фабрику:

```python
pill_classifier=EmbeddingPillClassifier("datasets/pill_refs")
```

Лицензии: ePillID — MIT, torch/torchvision — BSD-3-Clause. Патентных ограничений нет.

## 2. Mimicry / мимика

`pipeline/landmarks.py` → `LandmarkExtractor._expression_scores()`

MediaPipe FaceLandmarker с `output_face_blendshapes=True` возвращает blendshapes.
Из них считаются четыре признака (0..1):

| Признак | Источник | Событие | Причина в FSM |
|---|---|---|---|
| `face_tension` | browDownLeft/Right + сжатая челюсть | `FACE_TENSION` | `FACE_TENSION` |
| `lip_press` | mouthPressLeft/Right | `LIP_PRESS` | `LIP_PRESS` |
| `fake_smile` | разница mouthSmileLeft/Right | `FAKE_SMILE` | `FAKE_SMILE` |
| `gaze_aversion` | зрачки (468/473) относительно центров глаз | `GAZE_AVERSION` | `GAZE_AVERSION` |

Порог — `SessionConfig.face_cue_threshold` (по умолчанию 0.62). Каждое событие
срабатывает один раз за сессию. Признаки **не являются позитивными сигналами**
и не могут превратить «принято» в «принято» — они только добавляют подозрение.

## 3. Итоговая логика вердикта

```
taken      = E1+E2+E4+E5 (+ E3 при require_mouth_open) и нет подозрений
suspicious = любая причина:
    PILL_REMAINING / CONCEALED_TO_POCKET / HAND_COVERED / PILL_PLACED
    PILL_TYPE_MISMATCH
    FACE_TENSION / GAZE_AVERSION / LIP_PRESS / FAKE_SMILE
    NO_PILL_SEEN / NO_HAND_TO_MOUTH / NO_SWALLOW / INCOMPLETE_EVIDENCE
missed     = за окно нет действий
```

## 4. Что нужно для продакшена

- 30–50 своих клипов с разными типами таблеток и мимикой (см. `datasets/README.md`).
- Калибровка порога `face_cue_threshold` под конкретную камеру/освещение.
- Для точного определения препарата — few-shot + справочник NLM Pillbox.
- Ни один из этих признаков не является медицинским диагнозом — это эвристическая
  оценка достоверности факта приёма.
