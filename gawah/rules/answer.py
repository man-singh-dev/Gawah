"""Writes the answer from the witnesses. Every sentence in it is a quote with its date."""

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from gawah.rules.time import DateRange, find_dates

NO_SUPPORT = "I have no memory that supports an answer."
NEEDS_DETAIL = "Please name a topic or one date, such as a person, a place or \"last Tuesday\"."
ERASED = "The evidence for this answer was erased."


@dataclass(frozen=True)
class Witness:
    memory_id: UUID
    kind: str
    event_id: UUID
    captured_at: datetime
    said_on: date
    quote: str


def matched_on(quote: str, said_on: date, days: DateRange) -> str | None:
    """Was it said on those days, or does it talk about them?"""
    if days.first <= said_on <= days.last:
        return "SAID"
    for _, meant in find_dates(quote, said_on):
        if days.first <= meant.first and meant.last <= days.last:
            return "REFERS_TO"
    return None


def show_day(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b %Y}"


def _line(witnesses: list[Witness], days: DateRange | None) -> str:
    newest = witnesses[0]
    if newest.kind == "REPEAT":
        said_on = sorted({witness.said_on for witness in witnesses})
        return (
            f'You said "{newest.quote}" on {len(said_on)} days: '
            f"{', '.join(show_day(day) for day in said_on)}."
        )
    line = f'On {show_day(newest.said_on)} you said: "{newest.quote}"'
    if days and matched_on(newest.quote, newest.said_on, days) == "REFERS_TO":
        # Show the date we worked out, so a wrong guess is visible.
        for phrase, meant in find_dates(newest.quote, newest.said_on):
            first, last = show_day(meant.first), show_day(meant.last)
            line += f' ("{phrase}" is {first if first == last else f"{first} to {last}"})'
    return line


def write_answer(witnesses: list[Witness], days: DateRange | None) -> str:
    """One line per memory, in the order the witnesses come: newest first."""
    by_memory: dict[UUID, list[Witness]] = {}
    for witness in witnesses:
        by_memory.setdefault(witness.memory_id, []).append(witness)
    return "\n".join(_line(group, days) for group in by_memory.values())
