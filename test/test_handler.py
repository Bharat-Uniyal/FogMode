from datetime import datetime, timedelta

from handler import lambda_handler
from notifier import RecordingNotifier
from risk import IST, Service, Status, TrainStatus, TripPlan
from store import InMemoryStore

T0 = datetime(2026, 12, 19, 15, 0, tzinfo=IST)


def make_trip(trip_id="t1", **extra) -> TripPlan:
    return TripPlan(
        trip_id=trip_id,
        junction="Kanpur Central",
        destination="Lucknow",
        a_train_no="12345",
        a_train_name="A",
        a_sched_arrival=T0 + timedelta(minutes=150),
        b_train_no="67890",
        b_train_name="B",
        b_sched_departure=T0 + timedelta(minutes=240),
        platform_change_min=15,
        alternatives=(Service("11111", "Evening", T0 + timedelta(minutes=330)),),
        extra=extra,
    )


class ScriptedSource:
    """Returns whatever delay the test sets, fresh as of `now`."""

    def __init__(self):
        self.delay = 0
        self.cancelled = False
        self.fail = False
        self.none = False

    def get(self, trip, train_no, now):
        if self.fail:
            raise RuntimeError("provider down")
        if self.none or train_no != trip.a_train_no:
            return None
        return TrainStatus(train_no, self.delay, now, cancelled=self.cancelled)


def run(store, source, notifier, minute, **event):
    return lambda_handler(event, None, store=store, source=source,
                          notifier=notifier, now=T0 + timedelta(minutes=minute))


def setup():
    store, source, notifier = InMemoryStore(), ScriptedSource(), RecordingNotifier()
    store.add(make_trip())
    return store, source, notifier


def test_quiet_when_connection_is_safe():
    store, source, notifier = setup()
    for minute in range(0, 120, 2):
        run(store, source, notifier, minute)
    assert notifier.sent == []


def test_alert_once_then_silence_then_recovery():
    store, source, notifier = setup()
    source.delay = 60                       # at risk / likely missed
    run(store, source, notifier, 100)
    assert len(notifier.sent) == 1
    first_subject = notifier.sent[0][1]

    run(store, source, notifier, 102)       # same situation, must not repeat
    run(store, source, notifier, 104)
    assert len(notifier.sent) == 1

    source.delay = 0                        # fog clears
    run(store, source, notifier, 106)
    assert len(notifier.sent) == 2
    assert "back on track" in notifier.sent[1][1]
    assert first_subject != notifier.sent[1][1]

    run(store, source, notifier, 108)       # and no repeated recovery
    assert len(notifier.sent) == 2


def test_escalation_alerts_again():
    store, source, notifier = setup()
    source.delay = 60                       # raw slack +15, margin pushes it to AT_RISK
    run(store, source, notifier, 100)
    assert store.state("t1").last_status == Status.AT_RISK
    assert "at risk" in notifier.sent[0][1].lower()
    source.delay = 95                       # now actually broken -> LIKELY_MISSED
    run(store, source, notifier, 104)       # AT_RISK trips are polled every 2 min
    assert len(notifier.sent) == 2
    assert "likely missed" in notifier.sent[1][1].lower()


def test_failing_provider_gives_uncertain_not_silence():
    store, source, notifier = setup()
    source.fail = True
    out = run(store, source, notifier, 100)
    assert out["results"][0]["status"] == Status.UNCERTAIN.value
    assert len(notifier.sent) == 1


def test_not_due_is_skipped_but_force_overrides():
    store, source, notifier = setup()
    out1 = run(store, source, notifier, 0)
    assert out1["results"][0]["outcome"] == "checked"
    out2 = run(store, source, notifier, 2)               # 15 min interval this far out
    assert out2["results"][0]["outcome"] == "not_due"
    out3 = run(store, source, notifier, 2, force=True)
    assert out3["results"][0]["outcome"] == "checked"


def test_too_early_to_poll():
    store, source, notifier = setup()
    out = lambda_handler({}, None, store=store, source=source, notifier=notifier,
                         now=T0 - timedelta(hours=14))
    assert out["results"][0]["outcome"] == "too_early"


def test_journey_over_deactivates_trip():
    store, source, notifier = setup()
    out = run(store, source, notifier, 241)
    assert out["results"][0]["outcome"] == "journey_over"
    assert store.is_active("t1") is False


def test_send_failure_is_retried_next_run():
    store, source, _ = setup()
    source.delay = 60

    class Flaky(RecordingNotifier):
        def __init__(self):
            super().__init__()
            self.fail = True

        def send(self, *a, **k):
            if self.fail:
                raise RuntimeError("SNS down")
            super().send(*a, **k)

    notifier = Flaky()
    out = run(store, source, notifier, 100)
    assert out["results"][0]["outcome"] == "send_failed"
    assert store.state("t1").last_alerted is None
    notifier.fail = False
    run(store, source, notifier, 102)
    assert len(notifier.sent) == 1


def test_one_bad_trip_does_not_stop_the_others():
    store, source, notifier = setup()
    store.add(make_trip("t2"))
    original_save = store.save_state

    def broken_save(trip_id, state, active=True):
        if trip_id == "t1":
            raise RuntimeError("DynamoDB throttled")
        original_save(trip_id, state, active)

    store.save_state = broken_save
    source.delay = 60
    out = run(store, source, notifier, 100)
    outcomes = {r["trip_id"]: r["outcome"] for r in out["results"]}
    assert outcomes == {"t1": "error", "t2": "checked"}
    assert store.state("t2").last_alerted is not None


def test_faster_polling_once_watch():
    store, source, notifier = setup()
    source.delay = 33                       # 150 min out, 33 late -> WATCH
    run(store, source, notifier, 0)
    assert store.state("t1").last_status == Status.WATCH
    out = run(store, source, notifier, 6)   # SAFE would wait 15 min; WATCH waits 5
    assert out["results"][0]["outcome"] == "checked"


def test_clock_override_only_works_when_enabled(monkeypatch):
    from handler import _clock

    stamp = "2026-12-19T15:30:00+05:30"
    monkeypatch.delenv("ALLOW_CLOCK_OVERRIDE", raising=False)
    assert _clock({"now": stamp}).isoformat() != stamp        # ignored when not enabled
    monkeypatch.setenv("ALLOW_CLOCK_OVERRIDE", "1")
    assert _clock({"now": stamp}).isoformat() == stamp
