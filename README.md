# Fog Mode

**Warns you by email when winter fog puts a train connection at risk, and tells you the next train you can take.**

Built for Winter Hacks (AWS x Builder Center), Dec 17-20, 2026.

![Architecture](fogmode-architecture.png)

## The problem

You are travelling home for winter on two trains: Train A to a junction, then Train B onwards. In fog, Train A runs late. If it is late enough you miss Train B and get stuck at the station, sometimes for hours.

Fog Mode watches Train A for you. If your connection is in danger, it sends an email early, with the reasons and the next service you could catch.

**The hard part is deciding when to alert.** Train updates are patchy, and changing platforms takes a different amount of time at every station. Alert too late and the warning is useless. Alert too often and people ignore it. Fog Mode is built around that decision.

## How it works

1. **EventBridge** triggers the Lambda function on a schedule (every 2 minutes in real use).
2. **Lambda** loads the active trips, asks the status source for Train A's delay, and works out whether the connection is safe.
3. **DynamoDB** stores each trip and remembers what the user was last told, so the same alert is never sent twice.
4. **SNS** sends the email, but only when the situation gets worse (or recovers).

Everything is serverless. There are no servers to run.

## The decision logic

```
expected_arrival = scheduled_arrival_A + delay_A
needed_by        = departure_B - platform_change_time
slack            = needed_by - expected_arrival
margin           = 5 + 0.5 x minutes_since_last_update + 0.1 x minutes_until_arrival   (capped at 40)
adjusted_slack   = slack - margin
```

| Status | When | What the user gets |
|---|---|---|
| SAFE | adjusted slack above 30 min | nothing |
| WATCH | 10 to 30 min | nothing, but checks speed up |
| AT_RISK | under 10 min, but the latest data still gets you there | alert + next train |
| LIKELY_MISSED | the latest delay already breaks the connection, or Train A is cancelled | alert + next train |
| UNCERTAIN | no usable data, or data older than 45 min | alert saying we cannot confirm |

### Design choices

- **Patchy data is handled, not ignored.** The older the last update, the bigger the safety margin. Data older than 45 minutes is never reported as SAFE.
- **Platform change time is per trip** (default 15 minutes), because a footbridge at a big junction is not a same-platform change.
- **Honest labels.** "Likely missed" is only said when the latest data really breaks the connection. If only the safety margin pushes it under, the alert says the data still gets you there but not safely.
- **No spam.** An alert is sent only when the status gets worse than what the user was last told. A status flapping near a threshold stays quiet. One "back on track" email is sent when the trip recovers.
- **Adaptive polling.** Far from the junction it checks every 15 to 30 minutes, closer every 5 to 2 minutes. Once a trip leaves SAFE it is checked every 5 minutes (WATCH) or every 2 minutes (AT_RISK), so a fast-growing delay cannot jump over the alert window.
- **Failures are loud, not silent.** If the status source errors, the trip becomes UNCERTAIN. If SNS fails, the alert is retried on the next run.
- **Train B's own delay is used** (so a delayed connection buys time) only when that data is fresh. Cancelled trains are treated as LIKELY_MISSED straight away.

## Data

DynamoDB table `TripsTable`, key `trip_id`.

- Trip fields: `active`, `junction`, `destination`, `a_train_no`, `a_sched_arrival`, `b_train_no`, `b_sched_departure`, `platform_change_min`, `alternatives` (later services), `extra` (simulator settings, optional `topic_arn`).
- State written by the Lambda: `last_status`, `last_alerted`, `last_checked`, `last_delay_min`.

The demo scans for active trips. For many users, add a global secondary index on `active`.

## Train status data (honest note)

There is no clean official public API for Indian train running status. The app talks to a `StatusSource` interface in `datasource.py`:

- **`SimulatorSource`** (used in the demo) replays scripted scenarios: fog getting worse, a harmless delay, a dead feed, and a cancellation.
- **`LiveSource`** is the placeholder for a real provider. Implement `get()` and deploy with `DataSource=live`. A missing answer becomes UNCERTAIN, never a silent SAFE.

The decision logic, state handling, alerts and AWS wiring are the same for both sources.

## Project files

| File | What it does |
|---|---|
| `risk.py` | The decision logic: slack, margin, status, alert-on-change, polling speed, next train, messages. No AWS code. |
| `handler.py` | The Lambda entry point. Runs one check per due trip. |
| `datasource.py` | Train status sources: simulator and live placeholder. |
| `store.py` | Trip storage: DynamoDB and an in-memory version for tests. |
| `notifier.py` | Sends alerts: SNS and a recording version for tests. |
| `template.yaml` | The AWS stack: DynamoDB, SNS, Lambda, EventBridge schedule. |
| `demo_local.py` | Runs the whole pipeline on your computer with a fake clock. No AWS needed. |
| `seed_demo.py` | Loads four demo trips into the deployed table. |
| `demo_aws.py` | Replays the fog event against the deployed Lambda, DynamoDB and SNS. |
| `tests/` | 56 automated tests. |

## Run it locally (no AWS needed)

```
pip install pytest "moto[dynamodb,sns]" boto3
python -m pytest -q
python demo_local.py
```

The tests cover every status, the edge cases (cancelled trains, stale data, early trains, Train B delays), alert-on-change, retries, and the real DynamoDB and SNS code against a mocked AWS. On Windows, use `py` instead of `python`, and `py -m pip` instead of `pip`, if the plain commands are not found.

## Deploy to AWS

You need the AWS CLI, logged in (`aws sts get-caller-identity` should show your account). You do not need the SAM CLI. The template is plain CloudFormation, so the AWS CLI can deploy it. Run these in the project folder.

**1. Create a bucket for the code** (pick a unique name):
```
aws s3 mb s3://<your-bucket-name> --region ap-south-1
```

**2. Package:**
```
aws cloudformation package --template-file template.yaml --s3-bucket <your-bucket-name> --output-template-file packaged.yaml --region ap-south-1
```

**3. Deploy:**
```
aws cloudformation deploy --template-file packaged.yaml --stack-name fogmode --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameter-overrides AlertEmail=<your-email> --region ap-south-1
```

**4. Confirm the SNS email.** AWS sends a "Subscription Confirmation" email. Click the link in it, or no alerts will arrive.

**5. Get the resource names:**
```
aws cloudformation describe-stacks --stack-name fogmode --query "Stacks[0].Outputs" --output table --region ap-south-1
```
Note `TripsTableName` and `FunctionName`.

If you have the SAM CLI, `sam build && sam deploy --guided` also works.

### Template settings

| Parameter | Default | Meaning |
|---|---|---|
| `AlertEmail` | (required) | Where alerts are sent |
| `DataSource` | `simulator` | `simulator` or `live` |
| `ScheduleState` | `DISABLED` | The 2-minute EventBridge rule. Disabled for the demo, because the demo trips are dated in the past and real-time runs would close them as "journey over". Use `ENABLED` for real use. |
| `AllowClockOverride` | `1` | Demo only. Lets `demo_aws.py` pass a simulated "now". Use `0` for real use. |

For real use, deploy with `ScheduleState=ENABLED AllowClockOverride=0`.

## Run the demo on AWS

Use the same region as the deployment. In PowerShell: `$env:AWS_DEFAULT_REGION="ap-south-1"`. On Mac or Linux: `export AWS_DEFAULT_REGION=ap-south-1`.

```
pip install boto3
python seed_demo.py --table <TripsTableName>
python demo_aws.py --function <FunctionName> --t0 2026-12-19T15:00:00+05:30
```

`seed_demo.py` prints the `--t0` value at the end. The replay covers 4 simulated hours in about a minute against the real Lambda, DynamoDB and SNS, and sends real emails.

For a slower run that is easier to record, add `--step 6 --pause 2`.

**Run `seed_demo.py` again before every replay.** It resets the trips. Without it, they remember the last run and stay silent.

### What you should see

| Demo trip | What happens | Emails |
|---|---|---|
| `fog` | Delay grows: SAFE, then WATCH, then AT_RISK, then LIKELY_MISSED | 2 |
| `calm` | A small steady delay. It stays SAFE. | 0 |
| `dead-feed` | The feed stops updating. It becomes UNCERTAIN. | 1 |
| `cancel` | Train A cancelled. LIKELY_MISSED straight away. | 1 |

Four emails in total, each starting with "Fog Mode:". Check your spam folder if they do not arrive.

## Limitations and next steps

- Train data is simulated in the demo. A live feed needs a provider implementing `LiveSource`.
- Trips are loaded by the seed script. The next step is a small web form (Amplify and API Gateway) so travellers can enter their own trips.
- Alerts go by email through SNS. SMS or push notifications would be a small change in `notifier.py`.
- Trip lookup uses a table scan, which is fine for a demo. Add an index on `active` for many users.
