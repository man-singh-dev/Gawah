"""Decides when the same sentence, said on several days, is a repeat."""

from collections.abc import Iterable
from datetime import date, timedelta

DAYS_NEEDED = 3
# 30 calendar days counting both ends, so the first and last are at most 29 apart.
LONGEST_GAP = timedelta(days=29)


def can_repeat(normalised: str) -> bool:
    """One word, such as "okay", says nothing about a habit."""
    return len(normalised.split()) >= 2


def repeat_days(days: Iterable[date]) -> set[date]:
    """The days that prove a repeat. Empty means it is not one."""
    # A set first, because three times in one day is still one day.
    in_order = sorted(set(days))
    proof: set[date] = set()
    for start in range(len(in_order) - DAYS_NEEDED + 1):
        window = in_order[start : start + DAYS_NEEDED]
        if window[-1] - window[0] <= LONGEST_GAP:
            proof.update(window)
    return proof
