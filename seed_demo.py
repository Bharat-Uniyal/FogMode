"""Put the four demo trips into the deployed DynamoDB table.

    python seed_demo.py --table <TripsTable name from the stack outputs>

The trips use the simulator, so the demo works without any live train feed.
"""
import argparse
from datetime import datetime

import boto3

from demo_local import T0, make_trip
from risk import IST
from store import item_from_plan

SCENARIOS = {"fog": "fog_worsens", "calm": "on_time", "dead-feed": "stale_feed", "cancel": "cancelled"}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--table", required=True)
    p.add_argument("--t0", default=T0.isoformat(), help="demo start time (ISO, with offset)")
    p.add_argument("--topic-arn", help="optional: send these trips to a specific SNS topic")
    args = p.parse_args()

    t0 = datetime.fromisoformat(args.t0).astimezone(IST)
    table = boto3.resource("dynamodb").Table(args.table)
    for trip_id, scenario in SCENARIOS.items():
        item = item_from_plan(make_trip(trip_id, scenario, t0))
        if args.topic_arn:
            item["extra"]["topic_arn"] = args.topic_arn
        table.put_item(Item=item)
        print(f"seeded {trip_id:<10} scenario={scenario}")
    print(f"\nDemo clock starts at {t0.isoformat()}. Run: python demo_aws.py --function <name> --t0 {t0.isoformat()}")


if __name__ == "__main__":
    main()
