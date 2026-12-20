"""AWS Lambda entry point, triggered by an EventBridge schedule (rate(2 minutes)).

Each run loads the active trips and, for every trip that is due for a check:
fetch status -> assess -> decide -> notify (only on change) -> save state.

Dependencies are injectable so the whole flow runs in tests without AWS.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from datasource import LiveSource, SimulatorSource, StatusSource
from notifier import Notifier
from risk import (
    ActionKind,
    TripPlan,
    assess,
    build_alert,
    build_recovery,
    decide,
    effective_poll_interval,
    next_service,
    poll_interval_minutes,
)
from store import TripState, TripStore

log = logging.getLogger()
log.setLevel(logging.INFO)

DUE_TOLERANCE_MIN = 0.5      # EventBridge fires with some jitter


def process_trip(
    trip: TripPlan,
    state: TripState,
    store: TripStore,
    source: StatusSource,
    notifier: Notifier,
    now: datetime,
    force: bool = False,
) -> dict:
    """Run one check for one trip. Returns a small dict describing what happened."""
    result = {"trip_id": trip.trip_id, "outcome": "checked"}

    # Journey is over once Train B has left.
    if now > trip.b_sched_departure + timedelta(minutes=state.last_delay_min):
        store.save_state(trip.trip_id, state, active=False)
        result["outcome"] = "journey_over"
        return result

    # Is it time to look again?
    expected = trip.a_sched_arrival + timedelta(minutes=state.last_delay_min)
    interval = effective_poll_interval(
        poll_interval_minutes((expected - now).total_seconds() / 60.0),
        state.last_status,
    )
    if not force:
        if interval is None:
            result["outcome"] = "too_early"
            return result
        if state.last_checked is not None:
            waited = (now - state.last_checked).total_seconds() / 60.0
            if waited < interval - DUE_TOLERANCE_MIN:
                result["outcome"] = "not_due"
                return result

    # Fetch. A failing source means UNCERTAIN, never a silent SAFE.
    def fetch(train_no: str):
        try:
            return source.get(trip, train_no, now)
        except Exception:
            log.exception("status fetch failed for %s", train_no)
            return None

    status_a = fetch(trip.a_train_no)
    status_b = fetch(trip.b_train_no)

    assessment = assess(trip, status_a, now, status_b)
    action = decide(assessment.status, state.last_alerted)

    result.update(
        status=assessment.status.value,
        delay_min=assessment.delay_min,
        staleness_min=assessment.staleness_min,
        adjusted_slack_min=assessment.adjusted_slack_min,
        action=action.kind.value,
    )

    new_state = TripState(
        last_status=assessment.status,
        last_alerted=state.last_alerted,
        last_checked=now,
        last_delay_min=assessment.delay_min if assessment.delay_min is not None else state.last_delay_min,
    )

    topic = trip.extra.get("topic_arn")
    if action.kind == ActionKind.ALERT:
        subject, body = build_alert(trip, assessment, next_service(trip, assessment))
    elif action.kind == ActionKind.RECOVERED:
        subject, body = build_recovery(trip, assessment)
    else:
        subject = body = None

    if subject is not None:
        try:
            notifier.send(trip.trip_id, subject, body, topic)
            new_state.last_alerted = action.new_last_alerted
        except Exception:
            # Keep last_alerted and last_checked as they were so the next run retries.
            log.exception("notification failed for %s", trip.trip_id)
            new_state.last_checked = state.last_checked
            result["outcome"] = "send_failed"
    else:
        new_state.last_alerted = action.new_last_alerted

    arrived = status_a is not None and status_a.arrived
    store.save_state(trip.trip_id, new_state, active=not arrived)
    return result


# --------------------------------------------------------------------------
# Wiring
# --------------------------------------------------------------------------
def _default_store():
    import boto3
    from store import DynamoTripStore

    return DynamoTripStore(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))


def _default_notifier():
    import boto3
    from notifier import SnsNotifier

    return SnsNotifier(boto3.client("sns"), os.environ["TOPIC_ARN"])


def _default_source() -> StatusSource:
    return LiveSource() if os.environ.get("DATA_SOURCE") == "live" else SimulatorSource()


def _clock(event: dict) -> datetime:
    """Real time, unless the demo override is enabled and the event carries a "now".

    The override lets demo_aws.py replay a two-hour fog event against the real
    DynamoDB table and SNS topic in about a minute. It is ignored unless the
    function was deployed with ALLOW_CLOCK_OVERRIDE=1.
    """
    if os.environ.get("ALLOW_CLOCK_OVERRIDE") == "1" and event.get("now"):
        return datetime.fromisoformat(event["now"])
    return datetime.now(timezone.utc)


def lambda_handler(
    event: Optional[dict] = None,
    context=None,
    *,
    store: Optional[TripStore] = None,
    source: Optional[StatusSource] = None,
    notifier: Optional[Notifier] = None,
    now: Optional[datetime] = None,
) -> dict:
    event = event or {}
    store = store or _default_store()
    source = source or _default_source()
    notifier = notifier or _default_notifier()
    now = now or _clock(event)
    force = bool(event.get("force"))

    results = []
    for trip, state in store.list_active():
        try:
            results.append(process_trip(trip, state, store, source, notifier, now, force))
        except Exception:
            # One bad trip must not stop the others.
            log.exception("trip %s failed", trip.trip_id)
            results.append({"trip_id": trip.trip_id, "outcome": "error"})

    log.info("processed %d trips", len(results))
    return {"processed": len(results), "results": results}
