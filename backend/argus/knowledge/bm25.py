"""Pure-Python Okapi BM25 over pre-tokenised documents.

Scoring follows Robertson and Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond"
(Foundations and Trends in Information Retrieval 3(4), 2009)::

    B(d)      = (1 - b) + b * |d| / avgdl
    w(t, d)   = idf(t) * tf(t, d) * (k1 + 1) / (tf(t, d) + k1 * B(d))
    score(d)  = sum over query terms t of  qw(t) * w(t, d)

with the non-negative ("Lucene") IDF ``idf(t) = log(1 + (N - n_t + 0.5) / (n_t + 0.5))``, which
Kamphuis et al. (ECIR 2020) found scores no differently from the other common variants. ``qw(t)``
is 1 for a plain query and the term's weight for an expanded (RM3) query.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

K1 = 1.5
B = 0.75


@dataclass
class Doc:
    ref: Any
    terms: dict[str, int]
    length: int


@dataclass(frozen=True)
class CorpusStats:
    """Collection size and average length, for when ``docs`` is only a candidate subset.

    A prefilter that loads only the chunks containing a query term still scores them exactly as a
    full scan would, provided ``n_docs`` and ``avgdl`` describe the whole collection: document
    frequencies are exact on such a subset, since every chunk holding a term is in it."""

    n_docs: int
    avgdl: float


def score_all(
    weights: Mapping[str, float], docs: Sequence[Doc], stats: CorpusStats | None = None
) -> list[tuple[float, int, Any]]:
    """Unrounded ``(score, position, ref)`` for every document matching a weighted term, best first;
    ties keep the order of ``docs``."""
    q = {t: w for t, w in weights.items() if w > 0}
    if not q or not docs:
        return []
    if stats is None:
        n = len(docs)
        avgdl = (sum(d.length for d in docs) / n) or 1.0
    else:
        n = max(stats.n_docs, 1)
        avgdl = stats.avgdl or 1.0
    df = {t: sum(1 for d in docs if t in d.terms) for t in q}
    idf = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * q[t] for t in q if df[t]}
    if not idf:
        return []
    scored: list[tuple[float, int, Any]] = []
    for i, d in enumerate(docs):
        score = 0.0
        norm = K1 * (1 - B + B * d.length / avgdl)
        for t, w in idf.items():
            tf = d.terms.get(t, 0)
            if tf:
                score += w * tf * (K1 + 1) / (tf + norm)
        if score > 0:
            scored.append((score, i, d.ref))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return scored


def rank(
    query_terms: Sequence[str], docs: Sequence[Doc], k: int, stats: CorpusStats | None = None
) -> list[tuple[float, Any]]:
    """Return up to ``k`` ``(score, ref)`` pairs, best first; documents matching no term are dropped."""
    weights = dict.fromkeys(query_terms, 1.0)
    return [(round(s, 4), ref) for s, _, ref in score_all(weights, docs, stats)[:k]]
