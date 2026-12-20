"""Exercise the real DynamoDB store and SNS notifier against moto's mock AWS."""
import json
from datetime import datetime, timedelta

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from datasource import SimulatorSource
from handler import lambda_handler
from notifier import SnsNotifier
from risk import IST, Status
from store import DynamoTripStore

T0 = datetime(2026, 12, 19, 15, 0, tzinfo=IST)


def trip_item(trip_id="t1", scenario="fog_worsens"):
    return {
        "trip_id": trip_id,
        "active": True,
        "junction": "Kanpur Central",
        "destination": "Lucknow",
        "a_train_no": "12345",
        "a_train_name": "Shatabdi Express",
        "a_sched_arrival": (T0 + timedelta(minutes=150)).isoformat(),
        "b_train_no": "67890",
        "b_train_name": "Intercity",
        "b_sched_departure": (T0 + timedelta(minutes=240)).isoformat(),
        "platform_change_min": 15,
        "alternatives": [
            {"train_no": "11111", "name": "Evening Passenger",
             "departs": (T0 + timedelta(minutes=330)).isoformat()},
        ],
        "extra": {"sim_scenario": scenario, "sim_start": T0.isoformat(), "sim_speedup": 1},
    }


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        ddb = boto3.resource("dynamodb")
        table = ddb.create_table(
            TableName="FogTrips",
            KeySchema=[{"AttributeName": "trip_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "trip_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        sns = boto3.client("sns")
        sqs = boto3.client("sqs")
        topic_arn = sns.create_topic(Name="FogAlerts")["TopicArn"]
        queue_url = sqs.create_queue(QueueName="inbox")["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(
            QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn)
        yield table, sns, sqs, queue_url, topic_arn


def inbox(sqs, queue_url):
    msgs = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get("Messages", [])
    return [json.loads(m["Body"]) for m in msgs]


def test_full_flow_on_dynamodb_and_sns(aws):
    table, sns, sqs, queue_url, topic_arn = aws
    table.put_item(Item=trip_item("fog", "fog_worsens"))
    table.put_item(Item=trip_item("calm", "on_time"))
    store, notifier = DynamoTripStore(table), SnsNotifier(sns, topic_arn)
    run = lambda minute: lambda_handler(
        {}, None, store=store, source=SimulatorSource(), notifier=notifier,
        now=T0 + timedelta(minutes=minute))

    out = run(0)
    assert {r["trip_id"]: r["status"] for r in out["results"]} == {"fog": "SAFE", "calm": "SAFE"}
    assert inbox(sqs, queue_url) == []

    out = run(44)                                    # fog is now at 51 min late
    by_id = {r["trip_id"]: r for r in out["results"]}
    assert by_id["fog"]["status"] == "AT_RISK" and by_id["fog"]["action"] == "ALERT"
    assert by_id["calm"]["action"] == "NONE"

    messages = inbox(sqs, queue_url)
    assert len(messages) == 1
    assert "Connection at risk" in messages[0]["Subject"]
    assert "Next option: Train 11111" in messages[0]["Message"]

    saved = table.get_item(Key={"trip_id": "fog"})["Item"]
    assert saved["last_alerted"] == "AT_RISK" and saved["active"] is True
    assert saved["last_status"] == "AT_RISK"
    assert "last_checked" in saved


def test_save_state_removes_cleared_fields(aws):
    table, *_ = aws
    table.put_item(Item={**trip_item(), "last_alerted": "AT_RISK", "last_status": "AT_RISK"})
    store = DynamoTripStore(table)
    (plan, state), = store.list_active()
    assert state.last_alerted == Status.AT_RISK
    state.last_alerted = None
    state.last_status = Status.SAFE
    store.save_state(plan.trip_id, state)
    item = table.get_item(Key={"trip_id": "t1"})["Item"]
    assert "last_alerted" not in item and item["last_status"] == "SAFE"


def test_inactive_trips_are_not_listed(aws):
    table, *_ = aws
    table.put_item(Item=trip_item("on"))
    table.put_item(Item={**trip_item("off"), "active": False})
    ids = [p.trip_id for p, _ in DynamoTripStore(table).list_active()]
    assert ids == ["on"]


def test_item_round_trip_matches_the_plan():
    from demo_local import make_trip
    from store import item_from_plan, plan_from_item

    plan = make_trip("rt", "fog_worsens")
    assert plan_from_item(item_from_plan(plan)) == plan
