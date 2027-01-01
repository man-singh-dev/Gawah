"""Time rules. Nothing here reads a clock: the current time is always an argument."""

import re
from datetime import datetime, timedelta

# [0-9] and not \d, because \d also accepts digits from other scripts.
ISO_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?"
    r"(Z|[+-][0-9]{2}:[0-5][0-9])"
)
SMALLEST_OFFSET = timedelta(hours=-12)
LARGEST_OFFSET = timedelta(hours=14)


def parse_time(text: str) -> datetime | None:
    """Only a full date, time and UTC offset will do. Without the offset we cannot know the local day."""
    if not ISO_TIME.fullmatch(text):
        return None
    try:
        time = datetime.fromisoformat(text)
    except ValueError:
        return None
    offset = time.utcoffset()
    if offset is None or not SMALLEST_OFFSET <= offset <= LARGEST_OFFSET:
        return None
    return time
