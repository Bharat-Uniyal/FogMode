"""Trip storage: an in-memory store for tests/demo and a DynamoDB store for AWS."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Protocol, Tuple

from risk import Service, Status, TripPlan


@dataclass
class TripState:
    last_status: Optional[Status] = None
    last_alerted: Optional[Status] = None
    last_checked: Optional[datetime] = None
    last_delay_min: int = 0


class TripStore(Protocol):
    def list_active(self) -> List[Tuple[TripPlan, TripState]]: ...
    def save_state(self, trip_id: str, state: TripState, active: bool = True) -> None: ...


class InMemoryStore:
    def __init__(self) -> None:
        self._trips: Dict[str, TripPlan] = {}
        self._state: Dict[str, TripState] = {}
        self._active: Dict[str, bool] = {}

    def add(self, trip: TripPlan) -> None:
        self._trips[trip.trip_id] = trip
        self._state.setdefault(trip.trip_id, TripState())
        self._active[trip.trip_id] = True

    def list_active(self) -> List[Tuple[TripPlan, TripState]]:
        return [(self._trips[i], self._state[i]) for i, on in self._active.items() if on]

    def save_state(self, trip_id: str, state: TripState, active: bool = True) -> None:
        self._state[trip_id] = state
        self._active[trip_id] = active

    def state(self, trip_id: str) -> TripState:
        return self._state[trip_id]

    def is_active(self, trip_id: str) -> bool:
        return self._active[trip_id]


# --------------------------------------------------------------------------
# DynamoDB
# --------------------------------------------------------------------------
def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _num(value) -> int:
    return int(value) if isinstance(value, Decimal) else value


def plan_from_item(item: dict) -> TripPlan:
    alternatives = tuple(
        Service(a["train_no"], a["name"], _dt(a["departs"]))
        for a in item.get("alternatives", [])
    )
    return TripPlan(
        trip_id=item["trip_id"],
        junction=item["junction"],
        destination=item["destination"],
        a_train_no=item["a_train_no"],
        a_train_name=item.get("a_train_name", item["a_train_no"]),
        a_sched_arrival=_dt(item["a_sched_arrival"]),
        b_train_no=item["b_train_no"],
        b_train_name=item.get("b_train_name", item["b_train_no"]),
        b_sched_departure=_dt(item["b_sched_departure"]),
        platform_change_min=_num(item.get("platform_change_min", 15)),
        alternatives=alternatives,
        extra={k: (_num(v) if isinstance(v, Decimal) else v) for k, v in item.get("extra", {}).items()},
    )


def item_from_plan(plan: TripPlan) -> dict:
    """Inverse of plan_from_item. Everything is str/int/bool/list/dict (DynamoDB rejects floats)."""
    return {
        "trip_id": plan.trip_id,
        "active": True,
        "junction": plan.junction,
        "destination": plan.destination,
        "a_train_no": plan.a_train_no,
        "a_train_name": plan.a_train_name,
        "a_sched_arrival": plan.a_sched_arrival.isoformat(),
        "b_train_no": plan.b_train_no,
        "b_train_name": plan.b_train_name,
        "b_sched_departure": plan.b_sched_departure.isoformat(),
        "platform_change_min": plan.platform_change_min,
        "alternatives": [
            {"train_no": s.train_no, "name": s.name, "departs": s.departs.isoformat()}
            for s in plan.alternatives
        ],
        "extra": dict(plan.extra),
    }


def state_from_item(item: dict) -> TripState:
    def status(key: str) -> Optional[Status]:
        return Status(item[key]) if item.get(key) else None

    return TripState(
        last_status=status("last_status"),
        last_alerted=status("last_alerted"),
        last_checked=_dt(item["last_checked"]) if item.get("last_checked") else None,
        last_delay_min=_num(item.get("last_delay_min", 0)),
    )


class DynamoTripStore:
    """Scan-based store. Fine for a demo; add a GSI on `active` for scale."""

    def __init__(self, table) -> None:
        self.table = table

    def list_active(self) -> List[Tuple[TripPlan, TripState]]:
        from boto3.dynamodb.conditions import Attr

        items: List[dict] = []
        kwargs = {"FilterExpression": Attr("active").eq(True)}
        while True:
            page = self.table.scan(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return [(plan_from_item(i), state_from_item(i)) for i in items]

    def save_state(self, trip_id: str, state: TripState, active: bool = True) -> None:
        sets = {
            "active": active,
            "last_delay_min": state.last_delay_min,
        }
        removes = []
        for name, value in (
            ("last_status", state.last_status.value if state.last_status else None),
            ("last_alerted", state.last_alerted.value if state.last_alerted else None),
            ("last_checked", state.last_checked.isoformat() if state.last_checked else None),
        ):
            if value is None:
                removes.append(name)
            else:
                sets[name] = value

        names = {f"#{k}": k for k in list(sets) + removes}
        values = {f":{k}": v for k, v in sets.items()}
        expr = "SET " + ", ".join(f"#{k} = :{k}" for k in sets)
        if removes:
            expr += " REMOVE " + ", ".join(f"#{k}" for k in removes)
        self.table.update_item(
            Key={"trip_id": trip_id},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
