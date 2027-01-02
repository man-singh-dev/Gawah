"""Works out what a question asks for: a type, some days and the words that must match."""

import re
from dataclasses import dataclass
from datetime import date

from gawah.rules.text import normalise
from gawah.rules.time import DATE_PHRASE, DateRange, find_dates

KIND_WORDS = {
    "DECISION": r"decide|decided|decision|decisions",
    "INTENTION": r"promise|promised|promises",
    "REPEAT": r"(?:keep|kept) (?:on )?saying",
}
KIND = re.compile("|".join(rf"\b(?P<{kind}>{words})\b" for kind, words in KIND_WORDS.items()))

# PostgreSQL's own list of English words that its search ignores. Ours must ignore them too,
# or a question made only of these would look useful and then match nothing.
IGNORED = set(
    """
i me my myself we our ours ourselves you your yours yourself yourselves he him his himself
she her hers herself it its itself they them their theirs themselves what which who whom
this that these those am is are was were be been being have has had having do does did doing
a an the and but if or because as until while of at by for with about against between into
through during before after above below to from up down in out on off over under again
further then once here there when where why how all any both each few more most other some
such no nor not only own same so than too very s t can will just don should now
""".split()
)
# Words people use to ask, which say nothing about the topic.
IGNORED |= set("say said saying tell told talk talked mention mentioned remember ever".split())
IGNORED |= set("anything something everything".split())


@dataclass(frozen=True)
class Question:
    kind: str | None
    days: DateRange | None
    words: list[str]  # Every one of these must match.


def understand(text: str, asked_on: date) -> Question | None:
    """Returns None when there is nothing to search for, so we must ask for more detail."""
    dates = find_dates(text, asked_on)
    if len(dates) > 1:
        # "Yesterday or last week?" We would have to guess which one.
        return None
    rest = normalise(DATE_PHRASE.sub(" ", text))
    kind = KIND.search(rest)
    if kind is not None:
        # Only the first one is the type. In "did I promise to decide", "decide" is the topic.
        rest = f"{rest[: kind.start()]} {rest[kind.end() :]}"
    words = [word for word in dict.fromkeys(rest.split()) if word not in IGNORED]
    if kind is None and not dates and not words:
        return None
    return Question(
        kind=kind.lastgroup if kind else None, days=dates[0][1] if dates else None, words=words
    )
