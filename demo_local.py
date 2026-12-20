"""Run the whole pipeline locally with a fake clock. No AWS needed.

    python demo_local.py

Shows four trips through the same logic: fog getting worse (alerts, then the
connection is lost), a harmless delay (stays quiet), a dead feed (UNCERTAIN)
and a cancellation. Great for rehearsing the demo video.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from datasource import SimulatorSource
from handler import lambda_handler
from notifier import RecordingNotifier
from risk import IST, Service, TripPlan
from store import InMemoryStore

T0 = datetime(2026, 12, 19, 15, 0, tzinfo=IST)


def make_trip(trip_id: str, scenario: str, t0: datetime = T0) -> TripPlan:
    T0 = t0
    a_arrival = T0 + timedelta(minutes=150)          # 17:30 at the junction
    b_departure = T0 + timedelta(minutes=240)        # 19:00 connection
    return TripPlan(
        trip_id=trip_id,
        junction="Kanpur Central",
        destination="Lucknow",
        a_train_no="12345",
        a_train_name="Shatabdi Express",
        a_sched_arrival=a_arrival,
        b_train_no="67890",
        b_train_name="Intercity Express",
        b_sched_departure=b_departure,
        platform_change_min=15,
        alternatives=(
            Service("11111", "Evening Passenger", T0 + timedelta(minutes=330)),
            Service("22222", "Night Mail", T0 + timedelta(minutes=450)),
        ),
        extra={"sim_scenario": scenario, "sim_start": T0.isoformat()},
    )


def main() -> None:
    store = InMemoryStore()
    notifier = RecordingNotifier(echo=True)
    source = SimulatorSource()
    scenarios = {
        "fog": "fog_worsens",
        "calm": "on_time",
        "dead-feed": "stale_feed",
        "cancel": "cancelled",
    }
    for trip_id, scenario in scenarios.items():
        store.add(make_trip(trip_id, scenario))

    print(f"{'time':<6}{'trip':<11}{'delay':>6}{'stale':>7}{'slack':>7}  {'status':<14}action")
    for minute in range(0, 241, 2):                   # EventBridge: rate(2 minutes)
        now = T0 + timedelta(minutes=minute)
        out = lambda_handler({}, None, store=store, source=source, notifier=notifier, now=now)
        for r in out["results"]:
            if r["outcome"] != "checked":
                continue
            stamp = now.astimezone(IST).strftime("%H:%M")

            def cell(value, width):
                return f"{'-' if value is None else value:>{width}}"

            print(
                f"{stamp:<6}{r['trip_id']:<11}{cell(r['delay_min'], 6)}{cell(r['staleness_min'], 7)}"
                f"{cell(r['adjusted_slack_min'], 7)}  {r['status']:<14}{r['action']}"
            )

    print("\nMessages sent per trip:")
    for trip_id in scenarios:
        n = sum(1 for t, _, _ in notifier.sent if t == trip_id)
        print(f"  {trip_id:<10}{n}")


if __name__ == "__main__":
    main()
