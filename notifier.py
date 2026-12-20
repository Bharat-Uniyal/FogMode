"""Notifications: SNS in AWS, a recording fake for tests and the local demo."""
from __future__ import annotations

from typing import List, Optional, Protocol, Tuple


class Notifier(Protocol):
    def send(self, trip_id: str, subject: str, body: str, topic_arn: Optional[str] = None) -> None: ...


class SnsNotifier:
    def __init__(self, sns_client, default_topic_arn: str) -> None:
        self.sns = sns_client
        self.default_topic_arn = default_topic_arn

    def send(self, trip_id: str, subject: str, body: str, topic_arn: Optional[str] = None) -> None:
        self.sns.publish(
            TopicArn=topic_arn or self.default_topic_arn,
            Subject=subject[:100],                     # SNS subject limit is 100 chars
            Message=body,
            MessageAttributes={"trip_id": {"DataType": "String", "StringValue": trip_id}},
        )


class RecordingNotifier:
    """Keeps messages in memory. Optionally prints them for the local demo."""

    def __init__(self, echo: bool = False) -> None:
        self.sent: List[Tuple[str, str, str]] = []
        self.echo = echo

    def send(self, trip_id: str, subject: str, body: str, topic_arn: Optional[str] = None) -> None:
        self.sent.append((trip_id, subject, body))
        if self.echo:
            print(f"    >> SNS  {subject}\n       " + body.replace("\n", "\n       "))
