"""Replay the fog event against the DEPLOYED Lambda, DynamoDB and SNS.

    python demo_aws.py --function <FogFunction name> --t0 <same --t0 you seeded with>

Each call passes a simulated "now" to the Lambda (requires ALLOW_CLOCK_OVERRIDE=1,
which the template sets for the demo). Real emails go out through SNS when a
trip changes status. Takes about a minute instead of four hours.
"""
import argparse
import json
import time
from datetime import datetime, timedelta

import boto3

from demo_local import T0


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--function", required=True)
    p.add_argument("--t0", default=T0.isoformat())
    p.add_argument("--step", type=int, default=2, help="simulated minutes per call")
    p.add_argument("--minutes", type=int, default=240)
    p.add_argument("--pause", type=float, default=0.15, help="real seconds between calls")
    args = p.parse_args()

    t0 = datetime.fromisoformat(args.t0)
    client = boto3.client("lambda")

    def cell(v, w):
        return f"{'-' if v is None else v:>{w}}"

    print(f"{'sim time':<9}{'trip':<11}{'delay':>6}{'slack':>7}  {'status':<14}action")
    for minute in range(0, args.minutes + 1, args.step):
        now = t0 + timedelta(minutes=minute)
        resp = client.invoke(FunctionName=args.function, Payload=json.dumps({"now": now.isoformat()}))
        out = json.loads(resp["Payload"].read())
        for r in out.get("results", []):
            if r.get("outcome") != "checked":
                continue
            marker = "  <-- email sent" if r["action"] != "NONE" else ""
            print(f"{now.strftime('%H:%M'):<9}{r['trip_id']:<11}{cell(r['delay_min'], 6)}"
                  f"{cell(r['adjusted_slack_min'], 7)}  {r['status']:<14}{r['action']}{marker}")
        time.sleep(args.pause)


if __name__ == "__main__":
    main()
