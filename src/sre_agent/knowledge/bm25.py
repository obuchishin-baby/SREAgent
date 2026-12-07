"""Deterministic Okapi BM25 over a prefiltered corpus."""

import re
from collections import Counter
from collections.abc import Callable, Sequence
from math import log1p

from .chunks import Chunk


TOKEN = re.compile(r"\w+(?:[.:-]\w+)*", re.UNICODE)
STOP_WORDS = frozenset(
    "a an and are as at be by can do for from has how i in is it of on or that the to was we what when where which with".split()
)


def tokenize(text: str) -> tuple[str, ...]:
    return tuple(token for token in TOKEN.findall(text.casefold()) if token not in STOP_WORDS)


def rank(
    chunks: Sequence[Chunk], query: str, check_deadline: Callable[[], None],
) -> list[tuple[Chunk, float]]:
    terms = set(tokenize(query))
    if not terms or not chunks:
        return []
    counters = []
    document_frequency: Counter[str] = Counter()
    for chunk in chunks:
        check_deadline()
        counts = Counter(tokenize(f"{chunk.title}\n{chunk.text}"))
        counters.append(counts)
        document_frequency.update(terms.intersection(counts))
    lengths = [counts.total() for counts in counters]
    average = sum(lengths) / len(chunks) or 1.0
    weights = {
        term: log1p((len(chunks) - frequency + 0.5) / (frequency + 0.5))
        for term, frequency in sorted(document_frequency.items())
    }
    k1, b = 1.2, 0.75
    matches = []
    for chunk, counts, length in zip(chunks, counters, lengths, strict=True):
        check_deadline()
        normalization = k1 * (1 - b + b * length / average)
        score = sum(
            weight * counts[term] * (k1 + 1) / (counts[term] + normalization)
            for term, weight in weights.items() if term in counts
        )
        if score > 0:
            matches.append((chunk, score))
    return sorted(matches, key=lambda match: (-match[1], match[0].ref.knowledge_ref))
