"""Train status sources.

The rest of the app only knows the `StatusSource` interface. Swap
`SimulatorSource` for a live feed by implementing `get()` in `LiveSource`.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Protocol

from risk import TrainStatus, TripPlan


class StatusSource(Protocol):
    def get(self, trip: TripPlan, train_no: str, now: datetime) -> Optional[TrainStatus]:
        ...


class LiveSource:
    """Placeholder for a real train-status provider.

    Implement `get()` to call your provider and map the result to TrainStatus.
    Return None when the provider has nothing, and the decision logic will
    report UNCERTAIN rather than pretending the train is on time.
    """

    def get(self, trip: TripPlan, train_no: str, now: datetime) -> Optional[TrainStatus]:
        raise NotImplementedError("Plug in a real provider here.")


# Scenarios, as functions of simulated minutes since the trip started.
# Each returns (delay_min, minutes_of_last_update, cancelled).
def _fog_worsens(t: float):
    # Fine for 10 min, then fog: delay grows 1.5 min per minute up to 95.
    delay = 0 if t < 10 else min(95, int(1.5 * (t - 10)))
    return delay, (t // 5) * 5, False            # updates arrive every 5 min


def _on_time(t: float):
    return 4, (t // 5) * 5, False                # small, steady delay


def _stale_feed(t: float):
    # Delay is 25 min when the feed dies at t=15, and the data goes stale.
    return 25, min((t // 5) * 5, 15), False


def _cancelled(t: float):
    if t >= 20:
        return 0, (t // 5) * 5, True
    return 5, (t // 5) * 5, False


SCENARIOS = {
    "fog_worsens": _fog_worsens,
    "on_time": _on_time,
    "stale_feed": _stale_feed,
    "cancelled": _cancelled,
}


class SimulatorSource:
    """Replays a scripted scenario so the demo is reliable.

    A trip opts in with extra = {"sim_scenario": "...", "sim_start": ISO,
    "sim_speedup": 1}. Simulated minutes = real minutes since sim_start times
    the speedup, so a 3 minute demo can cover a 2 hour fog event.
    """

    def get(self, trip: TripPlan, train_no: str, now: datetime) -> Optional[TrainStatus]:
        if train_no != trip.a_train_no:
            return None                           # no simulated data for Train B
        extra = trip.extra
        scenario = SCENARIOS.get(extra.get("sim_scenario", "fog_worsens"))
        if scenario is None:
            return None
        start = extra["sim_start"]
        if isinstance(start, str):
            start = datetime.fromisoformat(start)
        speedup = float(extra.get("sim_speedup", 1))
        t = max((now - start).total_seconds() / 60.0 * speedup, 0.0)
        delay, update_t, cancelled = scenario(t)
        last_update = start + timedelta(minutes=update_t / speedup)
        arrived = (trip.a_sched_arrival + timedelta(minutes=delay)) <= now and not cancelled \
            and extra.get("sim_arrives", False)
        return TrainStatus(
            train_no=train_no,
            delay_min=int(delay),
            last_update=last_update,
            cancelled=cancelled,
            arrived=arrived,
        )
