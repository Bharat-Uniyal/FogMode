from datetime import datetime, timedelta

import pytest

from risk import (
    ActionKind,
    Service,
    Status,
    TrainStatus,
    TripPlan,
    IST,
    assess,
    build_alert,
    classify,
    compute_margin,
    decide,
    effective_poll_interval,
    next_service,
    poll_interval_minutes,
)

NOW = datetime(2026, 12, 19, 17, 0, tzinfo=IST)


def make_trip(**overrides) -> TripPlan:
    base = dict(
        trip_id="t1",
        junction="Kanpur Central",
        destination="Lucknow",
        a_train_no="12345",
        a_train_name="A",
        a_sched_arrival=NOW + timedelta(minutes=30),     # 17:30
        b_train_no="67890",
        b_train_name="B",
        b_sched_departure=NOW + timedelta(minutes=60),   # 18:00
        platform_change_min=15,
        alternatives=(
            Service("11111", "Evening", NOW + timedelta(minutes=210)),
            Service("22222", "Night", NOW + timedelta(minutes=400)),
        ),
    )
    base.update(overrides)
    return TripPlan(**base)


def status(delay, fresh_min=0, **kw) -> TrainStatus:
    return TrainStatus("12345", delay, NOW - timedelta(minutes=fresh_min), **kw)


# ---- margin -------------------------------------------------------------
def test_margin_grows_with_staleness():
    assert compute_margin(20, 0, False) > compute_margin(0, 0, False)


def test_margin_grows_with_distance_and_is_capped():
    assert compute_margin(0, 150, False) > compute_margin(0, 10, False)
    assert compute_margin(500, 500, False) == 40.0


def test_margin_zero_once_arrived():
    assert compute_margin(30, 100, True) == 0.0


# ---- classify -----------------------------------------------------------
@pytest.mark.parametrize(
    "adjusted,raw,expected",
    [
        (31, 40, Status.SAFE),
        (30, 40, Status.WATCH),       # boundary: > 30 is SAFE
        (10, 20, Status.WATCH),       # boundary: >= 10 is WATCH
        (9.9, 20, Status.AT_RISK),
        (0, 5, Status.AT_RISK),
        (-4, 18, Status.AT_RISK),     # only the margin pushes it below zero
        (-4, -1, Status.LIKELY_MISSED),
    ],
)
def test_classify(adjusted, raw, expected):
    assert classify(adjusted, raw) == expected


# ---- assess -------------------------------------------------------------
def test_on_time_is_safe():
    trip = make_trip(platform_change_min=10, b_sched_departure=NOW + timedelta(minutes=120))
    a = assess(trip, status(0), NOW)
    assert a.status == Status.SAFE


def test_spec_example_connection_missed():
    # Scheduled 17:30, 20 min late -> 17:50. B leaves 18:00, 15 min change -> need 17:45.
    a = assess(make_trip(), status(20), NOW)
    assert a.slack_min == -5.0
    assert a.status == Status.LIKELY_MISSED


def test_early_train_clears_the_alert():
    late = assess(make_trip(), status(10), NOW)
    early = assess(make_trip(), status(-10), NOW)
    assert early.slack_min > late.slack_min


def test_cancelled_train_a_is_likely_missed():
    a = assess(make_trip(), status(0, cancelled=True), NOW)
    assert a.status == Status.LIKELY_MISSED
    assert "cancelled" in a.reason


def test_cancelled_train_b_is_likely_missed():
    b = TrainStatus("67890", 0, NOW, cancelled=True)
    a = assess(make_trip(), status(0), NOW, status_b=b)
    assert a.status == Status.LIKELY_MISSED


def test_no_data_is_uncertain_never_safe():
    assert assess(make_trip(), None, NOW).status == Status.UNCERTAIN


def test_stale_data_with_room_is_uncertain():
    trip = make_trip(b_sched_departure=NOW + timedelta(minutes=240))
    a = assess(trip, status(5, fresh_min=50), NOW)
    assert a.status == Status.UNCERTAIN


def test_stale_data_but_last_delay_already_breaks_it_is_likely_missed():
    a = assess(make_trip(), status(30, fresh_min=50), NOW)
    assert a.status == Status.LIKELY_MISSED


def test_stale_data_lowers_status_compared_with_fresh():
    trip = make_trip(b_sched_departure=NOW + timedelta(minutes=95))
    fresh = assess(trip, status(10, fresh_min=0), NOW)
    stale = assess(trip, status(10, fresh_min=30), NOW)
    assert stale.adjusted_slack_min < fresh.adjusted_slack_min


def test_train_b_delay_buys_time_when_fresh():
    b = TrainStatus("67890", 20, NOW, cancelled=False)
    without_b = assess(make_trip(), status(20), NOW)
    with_b = assess(make_trip(), status(20), NOW, status_b=b)
    assert with_b.slack_min == without_b.slack_min + 20


def test_train_b_delay_ignored_when_stale():
    b = TrainStatus("67890", 20, NOW - timedelta(minutes=40))
    without_b = assess(make_trip(), status(20), NOW)
    with_b = assess(make_trip(), status(20), NOW, status_b=b)
    assert with_b.slack_min == without_b.slack_min


def test_arrived_train_uses_no_margin():
    trip = make_trip(b_sched_departure=NOW + timedelta(minutes=60))
    a = assess(trip, status(5, arrived=True), NOW)
    assert a.margin_min == 0.0


def test_bigger_platform_change_makes_it_worse():
    small = assess(make_trip(platform_change_min=5), status(10), NOW)
    big = assess(make_trip(platform_change_min=25), status(10), NOW)
    assert big.slack_min < small.slack_min


# ---- decide (alert only on change) --------------------------------------
def test_safe_without_prior_alert_does_nothing():
    assert decide(Status.SAFE, None).kind == ActionKind.NONE


def test_watch_never_alerts_and_keeps_memory():
    act = decide(Status.WATCH, Status.AT_RISK)
    assert act.kind == ActionKind.NONE and act.new_last_alerted == Status.AT_RISK


def test_first_at_risk_alerts():
    act = decide(Status.AT_RISK, None)
    assert act.kind == ActionKind.ALERT and act.new_last_alerted == Status.AT_RISK


def test_same_status_does_not_repeat():
    assert decide(Status.AT_RISK, Status.AT_RISK).kind == ActionKind.NONE


def test_worsening_alerts_again():
    assert decide(Status.LIKELY_MISSED, Status.AT_RISK).kind == ActionKind.ALERT
    assert decide(Status.AT_RISK, Status.UNCERTAIN).kind == ActionKind.ALERT


def test_improvement_inside_alertable_group_is_quiet_anti_flap():
    act = decide(Status.AT_RISK, Status.LIKELY_MISSED)
    assert act.kind == ActionKind.NONE and act.new_last_alerted == Status.LIKELY_MISSED


def test_recovery_sends_one_message_and_resets():
    act = decide(Status.SAFE, Status.AT_RISK)
    assert act.kind == ActionKind.RECOVERED and act.new_last_alerted is None


# ---- polling ------------------------------------------------------------
@pytest.mark.parametrize(
    "minutes,expected",
    [(1000, None), (700, 30), (200, 15), (90, 5), (30, 2), (-10, 2)],
)
def test_poll_interval(minutes, expected):
    assert poll_interval_minutes(minutes) == expected


def test_effective_interval_speeds_up_after_watch():
    assert effective_poll_interval(15, Status.SAFE) == 15
    assert effective_poll_interval(15, Status.WATCH) == 5
    assert effective_poll_interval(15, Status.AT_RISK) == 2
    assert effective_poll_interval(None, Status.AT_RISK) is None
    assert effective_poll_interval(2, Status.WATCH) == 2


# ---- next service -------------------------------------------------------
def test_next_service_is_first_one_after_you_can_reach_it():
    trip = make_trip()
    a = assess(trip, status(20), NOW)          # arrives 17:50, ready 18:05
    nxt = next_service(trip, a)
    assert nxt is not None and nxt.train_no == "11111"


def test_next_service_skips_ones_you_cannot_reach():
    trip = make_trip(alternatives=(
        Service("33333", "Too soon", NOW + timedelta(minutes=45)),   # 17:45, before 18:05
        Service("11111", "Evening", NOW + timedelta(minutes=210)),
    ))
    nxt = next_service(trip, assess(trip, status(20), NOW))
    assert nxt.train_no == "11111"


def test_next_service_none_when_timetable_empty():
    trip = make_trip(alternatives=())
    assert next_service(trip, assess(trip, status(20), NOW)) is None


# ---- messages -----------------------------------------------------------
def test_alert_message_has_the_facts():
    trip = make_trip()
    a = assess(trip, status(40, fresh_min=6), NOW)
    subject, body = build_alert(trip, a, next_service(trip, a))
    assert "Kanpur Central" in subject
    assert "40 min late" in body and "last updated 6 min ago" in body
    assert "Next option: Train 11111" in body
    assert "18:10" in body                   # 17:30 + 40 min delay, shown in IST
    assert "17:45" in body                   # 18:00 departure - 15 min platform change
