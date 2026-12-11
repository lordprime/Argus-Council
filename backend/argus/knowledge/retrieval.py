"""Knowledge retrieval pipeline over BM25: query expansion, rank fusion, near-duplicate removal
and diversification. Pure Python and deterministic; no embeddings or external services.

The stages, in order (``retrieve`` runs them all; ``argus.knowledge.service.search`` runs them
around its database reads):

1. **BM25** on the raw query (``argus.knowledge.bm25``; Robertson and Zaragoza 2009).
2. **RM3 pseudo-relevance feedback.** The top ``RM3_FEEDBACK_DOCS`` chunks of step 1 are taken as
   relevant, and the relevance model (Lavrenko and Croft, SIGIR 2001; the RM3 interpolation of
   Abdul-Jaleel et al., UMass at TREC 2004) estimates which other terms they share::

       P(w|R)  ~  sum over feedback docs D of  P(D|Q) * P(w|D)
       P(D|Q)  =  bm25(D) / sum of bm25 over the feedback docs
       P(w|D)  =  tf(w, D) / |D|
       P'(w)   =  lambda * P(w|Q) + (1 - lambda) * P(w|R)

   keeping the ``RM3_FEEDBACK_TERMS`` most probable terms of ``P(w|R)`` and ``lambda =
   RM3_ORIGINAL_WEIGHT`` (10 documents, 10 terms, 0.5: the Anserini/Pyserini example settings).
   The expanded query ``P'`` is scored with BM25 again, each term weighted by ``P'(w)``.
3. **Reciprocal Rank Fusion** of the two rankings (Cormack, Clarke and Buettcher, SIGIR 2009)::

       RRF(d) = sum over rankings r of  1 / (k + rank_r(d)),   k = 60

   over the top ``FUSION_DEPTH`` of each. RRF needs no score normalisation, and a chunk that
   matches the raw query also matches the expanded one, so it stays ahead of chunks found only
   through expansion terms.
4. **Near-duplicate removal.** A 64-bit SimHash (Charikar, STOC 2002) of each chunk's term counts;
   a chunk within ``NEAR_DUP_HAMMING`` bits of a better-ranked one (the threshold Manku, Jain and
   Das Sarma used for web pages, WWW 2007) that also shares at least ``NEAR_DUP_JACCARD`` of its
   terms, or that shares ``NEAR_DUP_JACCARD_ALONE`` of its terms whatever the hash says (a short
   chunk's SimHash is noisy), is dropped and counted against the one kept.
5. **Maximal Marginal Relevance** (Carbonell and Goldstein, SIGIR 1998)::

       MMR = argmax over D in R \\ S of
             [ lambda * Sim1(D, Q) - (1 - lambda) * max over D' in S of Sim2(D, D') ]

   with ``Sim1`` the chunk's BM25 scores under both queries scaled to [0, 1] (``relevance``),
   ``Sim2`` the Jaccard overlap of term sets and ``lambda = MMR_LAMBDA`` (0.7, the paper's
   setting for a focused search). MMR picks from the best ``MMR_POOL_FACTOR * k`` fused chunks.

The default of ``DEFAULT_K`` hits (``MAX_K`` at most for agents) follows Liu et al., "Lost in the
Middle" (TACL 2024): models use evidence in the middle of a long context poorly, and going from 20
to 50 retrieved passages added about 1 point, so a few diverse, well-ranked passages beat many.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from argus.knowledge.bm25 import CorpusStats, Doc, score_all

RRF_K = 60
RM3_FEEDBACK_DOCS = 10
RM3_FEEDBACK_TERMS = 10
RM3_ORIGINAL_WEIGHT = 0.5
FUSION_DEPTH = 150
MMR_LAMBDA = 0.7
SIMHASH_BITS = 64
NEAR_DUP_HAMMING = 3
NEAR_DUP_JACCARD = 0.5
# Short chunks have noisy SimHashes: this much term overlap alone marks a near-duplicate.
NEAR_DUP_JACCARD_ALONE = 0.85
DEFAULT_K = 8
MAX_K = 20
# MMR picks from this many distinct candidates per hit wanted (and at least MMR_MIN_POOL).
MMR_POOL_FACTOR = 4
MMR_MIN_POOL = 40


@dataclass
class Hit:
    """One retrieved chunk, with every score that placed it and how it was found."""

    ref: Any
    bm25: float = 0.0  # raw-query BM25 (0 when only expansion terms matched)
    bm25_expanded: float = 0.0
    rank_query: int | None = None  # 1-based ranks in each list, None when absent
    rank_expanded: int | None = None
    rrf: float = 0.0
    mmr: float | None = None
    matched_terms: list[str] = field(default_factory=list)
    expansion_terms: list[str] = field(default_factory=list)
    near_duplicates: list[Any] = field(default_factory=list)

    @property
    def matched_by(self) -> list[str]:
        return [
            label
            for label, rank in (("query", self.rank_query), ("expansion", self.rank_expanded))
            if rank is not None
        ]

    def scores(self) -> dict[str, float | None]:
        return {
            "bm25": round(self.bm25, 4),
            "bm25_expanded": round(self.bm25_expanded, 4),
            "rrf": round(self.rrf, 6),
            "mmr": None if self.mmr is None else round(self.mmr, 6),
        }

    def provenance(self) -> dict[str, Any]:
        return {
            "matched_by": self.matched_by,
            "ranks": {"query": self.rank_query, "expansion": self.rank_expanded},
            "matched_terms": self.matched_terms,
            "expansion_terms": self.expansion_terms,
            "near_duplicates": len(self.near_duplicates),
        }


@dataclass
class Retrieval:
    hits: list[Hit]
    # The terms RM3 added (not in the query) with their weights in the expanded query.
    expansion: dict[str, float] = field(default_factory=dict)
    candidates: int = 0  # chunks fused before deduplication and diversification
    duplicates_removed: int = 0


# ------------------------------------------------------------------ RM3
def rm3_weights(
    query_terms: Sequence[str],
    feedback: Sequence[tuple[float, Doc]],
    *,
    fb_terms: int = RM3_FEEDBACK_TERMS,
    original_weight: float = RM3_ORIGINAL_WEIGHT,
    allow: Callable[[str], bool] | None = None,
) -> dict[str, float]:
    """The RM3 expanded query ``P'(w)`` (see the module docstring) from ``(bm25, doc)`` feedback.

    Returns ``{}`` when there is no usable feedback. ``allow`` filters candidate expansion terms
    (the original query terms are always kept). Ties between equally probable terms break
    alphabetically, so the expansion is deterministic."""
    query = list(dict.fromkeys(query_terms))
    total = sum(s for s, d in feedback if s > 0 and d.length > 0)
    if not query or total <= 0:
        return {}
    relevance: dict[str, float] = {}
    for score, doc in feedback:
        if score <= 0 or doc.length <= 0:
            continue
        p_doc = score / total
        for term, tf in doc.terms.items():
            if tf > 0:
                relevance[term] = relevance.get(term, 0.0) + p_doc * tf / doc.length
    top = sorted(
        ((p, t) for t, p in relevance.items() if t in query or allow is None or allow(t)),
        key=lambda pt: (-pt[0], pt[1]),
    )[: max(fb_terms, 0)]
    mass = sum(p for p, _ in top)
    p_rel = {t: p / mass for p, t in top} if mass > 0 else {}
    p_query = 1.0 / len(query)
    lam = min(max(original_weight, 0.0), 1.0)
    weights = {t: lam * p_query for t in query}
    for t, p in p_rel.items():
        weights[t] = weights.get(t, 0.0) + (1 - lam) * p
    return weights


# ------------------------------------------------------------------ fusion
def rrf(rankings: Sequence[Sequence[Any]], k: int = RRF_K) -> dict[Any, float]:
    """Reciprocal Rank Fusion: ``sum 1 / (k + rank)`` with 1-based ranks (Cormack et al. 2009)."""
    fused: dict[Any, float] = {}
    for ranking in rankings:
        for rank, ref in enumerate(ranking, start=1):
            fused[ref] = fused.get(ref, 0.0) + 1.0 / (k + rank)
    return fused


# ------------------------------------------------------------------ near duplicates
def _term_hash(term: str) -> int:
    # A stable hash: Python's ``hash`` of a str changes between processes.
    return int.from_bytes(hashlib.blake2b(term.encode(), digest_size=8).digest(), "big")


def simhash(terms: Mapping[str, int], bits: int = SIMHASH_BITS) -> int:
    """Charikar's SimHash of a bag of terms, each weighted by its count."""
    acc = [0] * bits
    total = 0
    for term, count in terms.items():
        if count <= 0:
            continue
        total += count
        h = _term_hash(term) & ((1 << bits) - 1)
        while h:  # add ``count`` to every set bit; unset bits are handled through ``total``
            low = h & -h
            acc[low.bit_length() - 1] += count
            h ^= low
    # Bit b is set when its weighted vote ``sum(set) - sum(unset) = 2 * acc[b] - total`` is positive.
    return sum(1 << b for b in range(bits) if 2 * acc[b] > total)


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def jaccard(a: set[str] | frozenset[str], b: set[str] | frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def is_near_duplicate(a: Doc, b: Doc) -> bool:
    return _near(a.terms, simhash(a.terms), frozenset(a.terms), b.terms, simhash(b.terms), frozenset(b.terms))


def _near(
    a: Mapping[str, int],
    sig_a: int,
    keys_a: frozenset[str],
    b: Mapping[str, int],
    sig_b: int,
    keys_b: frozenset[str],
) -> bool:
    if a == b:
        return True
    overlap = jaccard(keys_a, keys_b)
    if overlap >= NEAR_DUP_JACCARD_ALONE:
        return True
    return overlap >= NEAR_DUP_JACCARD and hamming(sig_a, sig_b) <= NEAR_DUP_HAMMING


def dedupe(hits: Sequence[Hit], docs: Mapping[Any, Doc], limit: int | None = None) -> tuple[list[Hit], int]:
    """Keep the first of each group of near-duplicates, in the order given, stopping once ``limit``
    distinct hits are kept. Returns the kept hits and how many were dropped."""
    kept: list[tuple[Hit, Doc, int, frozenset[str]]] = []
    removed = 0
    for hit in hits:
        if limit is not None and len(kept) >= limit:
            break
        doc = docs[hit.ref]
        sig = simhash(doc.terms)
        keys = frozenset(doc.terms)
        twin = next((k for k in kept if _near(doc.terms, sig, keys, k[1].terms, k[2], k[3])), None)
        if twin is None:
            kept.append((hit, doc, sig, keys))
        else:
            twin[0].near_duplicates.append(hit.ref)
            removed += 1
    return [k[0] for k in kept], removed


# ------------------------------------------------------------------ diversification
def relevance(hits: Sequence[Hit]) -> list[float]:
    """MMR's ``Sim1`` for each hit: the mean of its BM25 scores under the raw and the expanded
    query, each divided by the best score of that query in ``hits`` (so in [0, 1]).

    RRF decides which chunks compete and breaks ties, but it is rank-based and nearly flat at the
    top (1/61 against 1/62), so it says little about *how much* more relevant one chunk is: used as
    ``Sim1`` it would let a weak match beat a strong one on diversity alone."""
    tops = [max(h.bm25 for h in hits), max(h.bm25_expanded for h in hits)]
    used = [i for i, t in enumerate(tops) if t > 0]
    if not used:
        return [0.0] * len(hits)
    out = []
    for h in hits:
        scores = (h.bm25, h.bm25_expanded)
        out.append(sum(scores[i] / tops[i] for i in used) / len(used))
    return out


def mmr(hits: Sequence[Hit], docs: Mapping[Any, Doc], k: int, lam: float = MMR_LAMBDA) -> list[Hit]:
    """Greedy MMR selection of ``k`` hits (``relevance`` as ``Sim1``, term-set Jaccard as ``Sim2``)."""
    if not hits or k <= 0:
        return []
    pool = list(hits)
    rel = relevance(pool)
    keys = [frozenset(docs[h.ref].terms) for h in pool]
    # Each candidate's largest similarity to anything chosen so far, updated as picks are made.
    redundancy = [0.0] * len(pool)
    alive = list(range(len(pool)))
    chosen: list[Hit] = []
    while alive and len(chosen) < k:
        best, best_score = alive[0], float("-inf")
        for i in alive:
            score = lam * rel[i] - (1 - lam) * redundancy[i]
            if score > best_score:  # strict: ties keep the fused order
                best, best_score = i, score
        alive.remove(best)
        pick = pool[best]
        pick.mmr = best_score
        chosen.append(pick)
        for i in alive:
            redundancy[i] = max(redundancy[i], jaccard(keys[i], keys[best]))
    return chosen


# ------------------------------------------------------------------ pipeline
def fuse(
    query_terms: Sequence[str],
    raw: Sequence[tuple[float, int, Any]],
    expanded: Sequence[tuple[float, int, Any]],
    docs: Mapping[Any, Doc],
    k: int,
    *,
    expansion: Mapping[str, float] | None = None,
    dedup: bool = True,
    diversify: bool = True,
    depth: int = FUSION_DEPTH,
) -> Retrieval:
    """Fuse the raw and expanded rankings (``score_all`` output), then dedupe and diversify to ``k``."""
    raw, expanded = list(raw)[:depth], list(expanded)[:depth]
    query = list(dict.fromkeys(query_terms))
    added = {t: w for t, w in (expansion or {}).items() if t not in query}
    hits: dict[Any, Hit] = {}
    for rank, (score, _, ref) in enumerate(raw, start=1):
        hits[ref] = Hit(ref, bm25=score, rank_query=rank)
    for rank, (score, _, ref) in enumerate(expanded, start=1):
        hit = hits.setdefault(ref, Hit(ref))
        hit.bm25_expanded, hit.rank_expanded = score, rank
    lists = [[ref for _, _, ref in raw]] + ([[ref for _, _, ref in expanded]] if expanded else [])
    for ref, score in rrf(lists).items():
        hits[ref].rrf = score
    first_seen = {ref: i for i, ref in enumerate(dict.fromkeys(r for lst in lists for r in lst))}
    ordered = sorted(hits.values(), key=lambda h: (-h.rrf, first_seen[h.ref]))
    for h in ordered:
        terms = docs[h.ref].terms
        h.matched_terms = [t for t in query if terms.get(t)]
        h.expansion_terms = [t for t in added if terms.get(t)]
    candidates = len(ordered)
    pool = max(k * MMR_POOL_FACTOR, MMR_MIN_POOL) if diversify else k
    removed = 0
    if dedup:
        ordered, removed = dedupe(ordered, docs, limit=pool)
    chosen = mmr(ordered[:pool], docs, k) if diversify else ordered[:k]
    return Retrieval(hits=chosen, expansion=added, candidates=candidates, duplicates_removed=removed)


def retrieve(
    query_terms: Sequence[str],
    docs: Sequence[Doc],
    k: int = DEFAULT_K,
    *,
    stats: CorpusStats | None = None,
    expand: bool = True,
    dedup: bool = True,
    diversify: bool = True,
) -> Retrieval:
    """The whole pipeline over documents already in memory."""
    by_ref = {d.ref: d for d in docs}
    weights = dict.fromkeys(query_terms, 1.0)
    raw = score_all(weights, docs, stats)
    expansion: dict[str, float] = {}
    expanded: list[tuple[float, int, Any]] = []
    if expand and raw:
        feedback = [(s, by_ref[ref]) for s, _, ref in raw[:RM3_FEEDBACK_DOCS]]
        expansion = rm3_weights(query_terms, feedback)
        if expansion:
            expanded = score_all(expansion, docs, stats)
    return fuse(query_terms, raw, expanded, by_ref, k, expansion=expansion, dedup=dedup, diversify=diversify)
