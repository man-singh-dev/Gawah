"""Time rules. Nothing here reads a clock: the current time is always an argument."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

# [0-9] and not \d, because \d also accepts digits from other scripts.
ISO_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?"
    r"(Z|[+-][0-9]{2}:[0-5][0-9])"
)
SMALLEST_OFFSET = timedelta(hours=-12)
LARGEST_OFFSET = timedelta(hours=14)
CLOCK_TOLERANCE = timedelta(minutes=5)
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DATE_PHRASE = re.compile(
    rf"\b(?:today|yesterday|tomorrow|last\s+(?:week|month|{'|'.join(WEEKDAYS)})"
    rf"|next\s+(?:{'|'.join(WEEKDAYS)}))\b",
    re.IGNORECASE,
)
ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class DateRange:
    """Both days are included."""

    first: date
    last: date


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


def check_time(text: str, now: datetime) -> datetime | str:
    """Returns the time, or the code that says why it is refused. For events and questions."""
    time = parse_time(text)
    if time is None:
        return "INVALID_TIME"
    if time.year < 2000 or time > now + CLOCK_TOLERANCE:
        return "TIME_OUT_OF_RANGE"
    return time


def _meaning(phrase: str, anchor: date) -> DateRange:
    match phrase.lower().split():
        case ["today"]:
            return DateRange(anchor, anchor)
        case ["yesterday"]:
            return DateRange(anchor - ONE_DAY, anchor - ONE_DAY)
        case ["tomorrow"]:
            return DateRange(anchor + ONE_DAY, anchor + ONE_DAY)
        case ["last", "week"]:
            this_monday = anchor - anchor.weekday() * ONE_DAY
            return DateRange(this_monday - 7 * ONE_DAY, this_monday - ONE_DAY)
        case ["last", "month"]:
            last_day = anchor.replace(day=1) - ONE_DAY
            return DateRange(last_day.replace(day=1), last_day)
        case ["last", weekday]:
            # 1 to 7 days back, so "last Tuesday" said on a Tuesday is never today.
            days_back = (anchor.weekday() - WEEKDAYS.index(weekday) - 1) % 7 + 1
            return DateRange(anchor - days_back * ONE_DAY, anchor - days_back * ONE_DAY)
        case [_, weekday]:
            days_ahead = (WEEKDAYS.index(weekday) - anchor.weekday() - 1) % 7 + 1
            return DateRange(anchor + days_ahead * ONE_DAY, anchor + days_ahead * ONE_DAY)
    raise ValueError("not a date phrase")


def find_dates(text: str, anchor: date) -> list[tuple[str, DateRange]]:
    """Every date phrase in the text, with the days it means.

    The anchor is the local day the words were said, or the day the question was asked.
    """
    return [(phrase, _meaning(phrase, anchor)) for phrase in DATE_PHRASE.findall(text)]
