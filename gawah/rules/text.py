"""Splits what was said into sentences and finds decisions and intentions."""

import hashlib
import re
import unicodedata
from dataclasses import dataclass

# The full stop in "Dr. Rao" does not end a sentence.
NOT_A_TITLE = "".join(rf"(?<!\b{title}\.)" for title in ("dr", "mr", "mrs", "ms", "prof", "st"))
# \u0964 is the Hindi full stop.
SENTENCE_END = re.compile(rf"(?<=[.!?\u0964]){NOT_A_TITLE}\s+|\n+", re.IGNORECASE)
SHORT_FORMS = {"i'll": "i will", "i'm": "i am", "i've": "i have"}
SHORT_FORM = re.compile(r"\b(?:i'll|i'm|i've)\b")
STARTS = {
    "DECISION": ("i decided", "i have decided"),
    "INTENTION": ("i will", "i am going to", "i promised", "i have promised"),
}


@dataclass(frozen=True)
class Sentence:
    quote: str  # Exactly what was said. This is what we show.
    normalised: str  # Only for comparing and matching.
    kind: str | None

    @property
    def normalised_hash(self) -> bytes:
        """What the database indexes. A long sentence would not fit in an index."""
        return hashlib.sha256(self.normalised.encode()).digest()


def normalise(text: str) -> str:
    """Two sentences that differ only in capitals, punctuation or spacing become equal."""
    text = unicodedata.normalize("NFKC", text).lower().replace("\u2019", "'")
    # Cf means invisible characters, such as the ones that change text direction.
    text = "".join(letter for letter in text if unicodedata.category(letter) != "Cf")
    text = SHORT_FORM.sub(lambda found: SHORT_FORMS[found[0]], text).replace("'", "")
    # Keep letters, marks and numbers. Hindi vowel signs are marks.
    kept = (letter if unicodedata.category(letter)[0] in "LMN" else " " for letter in text)
    return " ".join("".join(kept).split())


def _kind(normalised: str) -> str | None:
    for kind, starts in STARTS.items():
        # The added space stops "i will" from matching "i willingly".
        if any(f"{normalised} ".startswith(f"{start} ") for start in starts):
            return kind
    return None


def split_sentences(text: str) -> list[Sentence]:
    sentences: list[Sentence] = []
    for part in SENTENCE_END.split(text):
        normalised = normalise(part)
        if normalised:
            sentences.append(Sentence(part.strip(), normalised, _kind(normalised)))
    return sentences
