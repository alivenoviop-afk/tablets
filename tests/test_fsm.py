import pytest

from backend.app.pipeline.fsm import DecisionConfig, DecisionEngine, EventType, Reason, Verdict


def run(events: list[tuple[EventType, float]], config: DecisionConfig | None = None):
    engine = DecisionEngine(config)
    for event_type, ts in events:
        engine.ingest(event_type, ts)
    return engine.finalize()


def test_normal_intake_is_taken():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.MOUTH_OPEN, 1.4),
        (EventType.SWALLOW, 2.0),
        (EventType.PILL_GONE, 2.4),
    ])
    assert decision.verdict is Verdict.TAKEN
    assert decision.confidence >= 0.9
    assert decision.reasons == []
    assert all(decision.signals.values())


def test_hides_pill_in_pocket():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.HAND_TO_POCKET, 1.8),
        (EventType.PILL_GONE, 2.0),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.CONCEALED_TO_POCKET.value in decision.reasons


def test_fake_hand_to_mouth_pill_stays_in_hand():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.MOUTH_OPEN, 1.3),
        (EventType.PILL_REMAINING, 2.5),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.PILL_REMAINING.value in decision.reasons


def test_pill_placed_on_table():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.PILL_PLACED, 1.8),
        (EventType.PILL_GONE, 2.0),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.PILL_PLACED.value in decision.reasons


def test_other_hand_covers_palm():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_CONCEALED, 1.0),
        (EventType.HAND_TO_MOUTH, 1.5),
        (EventType.SWALLOW, 2.0),
        (EventType.PILL_GONE, 2.2),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.HAND_COVERED.value in decision.reasons


def test_no_action_is_missed():
    decision = run([])
    assert decision.verdict is Verdict.MISSED
    assert decision.confidence == 0.92


def test_swallow_before_hand_to_mouth_does_not_count():
    decision = run([
        (EventType.SWALLOW, 0.4),
        (EventType.PILL_IN_HAND, 1.0),
        (EventType.HAND_TO_MOUTH, 2.0),
        (EventType.PILL_GONE, 2.4),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.NO_SWALLOW.value in decision.reasons
    assert decision.signals["swallow"] is False


def test_pill_visible_before_hand_to_mouth_is_normal():
    decision = run([
        (EventType.PILL_REMAINING, 0.2),
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.SWALLOW, 2.0),
        (EventType.PILL_GONE, 2.3),
    ])
    assert decision.verdict is Verdict.TAKEN


def test_swallow_too_late_is_not_counted():
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.0),
        (EventType.SWALLOW, 12.0),
        (EventType.PILL_GONE, 12.4),
    ])
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.NO_SWALLOW.value in decision.reasons


def test_pending_before_finalize_and_no_ingest_after():
    engine = DecisionEngine()
    assert engine.current().verdict is Verdict.PENDING
    engine.ingest(EventType.PILL_IN_HAND, 0.1)
    assert engine.current().verdict is Verdict.PENDING
    assert engine.verdict is Verdict.PENDING
    engine.finalize()
    with pytest.raises(RuntimeError):
        engine.ingest(EventType.SWALLOW, 1.0)


def test_require_mouth_open_config():
    config = DecisionConfig(require_mouth_open=True)
    decision = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.SWALLOW, 2.0),
        (EventType.PILL_GONE, 2.4),
    ], config=config)
    assert decision.verdict is Verdict.SUSPICIOUS

    decision_ok = run([
        (EventType.PILL_IN_HAND, 0.5),
        (EventType.HAND_TO_MOUTH, 1.2),
        (EventType.MOUTH_OPEN, 1.3),
        (EventType.SWALLOW, 2.0),
        (EventType.PILL_GONE, 2.4),
    ], config=config)
    assert decision_ok.verdict is Verdict.TAKEN


def _run_with_config(events, config):
    engine = DecisionEngine(config)
    for event_type, ts, payload in events:
        engine.ingest(event_type, ts, **payload)
    return engine.finalize()


def test_pill_type_mismatch_is_suspicious():
    decision = _run_with_config(
        [
            (EventType.PILL_IN_HAND, 0.4, {}),
            (EventType.PILL_TYPE, 0.5, {"label": "red_capsule"}),
            (EventType.HAND_TO_MOUTH, 1.1, {}),
            (EventType.MOUTH_OPEN, 1.3, {}),
            (EventType.SWALLOW, 1.9, {}),
            (EventType.PILL_GONE, 2.2, {}),
        ],
        DecisionConfig(expected_pill_type="white_round"),
    )
    assert decision.verdict is Verdict.SUSPICIOUS
    assert Reason.PILL_TYPE_MISMATCH.value in decision.reasons
    assert decision.pill_type == "red_capsule"


def test_correct_pill_type_still_taken():
    decision = _run_with_config(
        [
            (EventType.PILL_IN_HAND, 0.4, {}),
            (EventType.PILL_TYPE, 0.5, {"label": "white_round"}),
            (EventType.HAND_TO_MOUTH, 1.1, {}),
            (EventType.MOUTH_OPEN, 1.3, {}),
            (EventType.SWALLOW, 1.9, {}),
            (EventType.PILL_GONE, 2.2, {}),
        ],
        DecisionConfig(expected_pill_type="white_round"),
    )
    assert decision.verdict is Verdict.TAKEN
    assert decision.pill_type == "white_round"
    assert decision.reasons == []


def test_face_cues_make_verdict_suspicious():
    decision = _run_with_config(
        [
            (EventType.PILL_IN_HAND, 0.4, {}),
            (EventType.FACE_TENSION, 0.6, {"score": 0.8}),
            (EventType.LIP_PRESS, 0.7, {"score": 0.9}),
            (EventType.GAZE_AVERSION, 0.8, {"score": 0.75}),
            (EventType.FAKE_SMILE, 0.9, {"score": 0.7}),
            (EventType.HAND_TO_MOUTH, 1.1, {}),
            (EventType.SWALLOW, 1.9, {}),
            (EventType.PILL_GONE, 2.2, {}),
        ],
        DecisionConfig(),
    )
    assert decision.verdict is Verdict.SUSPICIOUS
    for reason in (Reason.FACE_TENSION, Reason.LIP_PRESS, Reason.GAZE_AVERSION, Reason.FAKE_SMILE):
        assert reason.value in decision.reasons


def test_face_cues_do_not_count_as_positive_signals():
    engine = DecisionEngine()
    engine.ingest(EventType.FACE_TENSION, 0.1, score=0.9)
    assert all(not value for value in engine.current().signals.values())


def test_string_events_are_accepted():
    engine = DecisionEngine()
    for name, ts in [("pill_in_hand", 0.1), ("hand_to_mouth", 1.0),
                     ("swallow", 1.8), ("pill_gone", 2.0)]:
        engine.ingest(name, ts)
    assert engine.finalize().verdict is Verdict.TAKEN
