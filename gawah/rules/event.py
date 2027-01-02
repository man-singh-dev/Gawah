"""What makes one uploaded event acceptable."""

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from gawah.rules.time import check_time

MOST_TEXT_BYTES = 8 * 1024
LARGEST_SEQUENCE = 2**53 - 1  # Larger numbers lose precision in JavaScript.
EVENT_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")


@dataclass(frozen=True)
class Event:
    event_id: str
    sequence: int
    captured_at: datetime
    text: str

    @property
    def offset_minutes(self) -> int:
        offset = self.captured_at.utcoffset()
        assert offset is not None
        return int(offset.total_seconds()) // 60

    @property
    def fingerprint(self) -> bytes:
        """Same content, same fingerprint. The text comes last, so it cannot imitate another field."""
        captured = self.captured_at.astimezone(UTC).isoformat()
        content = f"{self.sequence}\n{captured}\n{self.offset_minutes}\n{self.text}"
        return hashlib.sha256(content.encode()).digest()


def valid_event_id(event_id: str) -> bool:
    return EVENT_ID.fullmatch(event_id) is not None


def event_key(event_id: str) -> bytes:
    """All we keep of an erased event: enough to recognise it, and nothing it said."""
    return hashlib.sha256(event_id.encode()).digest()


def check_event(
    event_id: str, sequence: int, captured_at: str, text: str, now: datetime
) -> Event | str:
    """Returns the event, or the code that says why it is refused."""
    if not valid_event_id(event_id):
        return "INVALID_EVENT_ID"
    if not 0 <= sequence <= LARGEST_SEQUENCE:
        return "INVALID_SEQUENCE"
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:  # Half of a surrogate pair.
        return "INVALID_TEXT"
    if "\0" in text:
        return "INVALID_TEXT"
    if not text.strip():
        return "EMPTY_PAYLOAD"
    if size > MOST_TEXT_BYTES:
        return "PAYLOAD_TOO_LARGE"
    time = check_time(captured_at, now)
    if isinstance(time, str):
        return time
    return Event(event_id, sequence, time, text)
