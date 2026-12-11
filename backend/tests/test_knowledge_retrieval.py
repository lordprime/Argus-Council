"""The knowledge retrieval pipeline: RM3 expansion, RRF, near-duplicate removal, MMR, the SQL
prefilter for large scopes, and what knowledge_search shows agents."""

import math

import pytest

from argus.db.models import KnowledgeBase
from argus.knowledge import retrieval, service
from argus.knowledge.bm25 import CorpusStats, Doc, rank, score_all
from argus.knowledge.text import term_counts
from argus.tools.base import ToolCallContext
from argus.tools.knowledge import KnowledgeSearch
from tests import test_limit_extension as limits
from tests.test_knowledge import _kb, _upload
from tests.test_limit_extension import QUIET, FakeLLM, make_ctx, reply

db, run_row = limits.db, limits.run_row  # fixtures

CORPUS = {
    1: "Solar panels convert sunlight into electricity using photovoltaic cells.",
    2: "Photovoltaic cells in solar panels generate electricity from sunlight; inverters convert DC to AC.",
    3: "Photovoltaic cells in solar panels generate electricity from sunlight; inverters convert DC to AC power.",
    4: "Wind turbines generate electricity from moving air.",
    5: "Inverters convert direct current from photovoltaic arrays to alternating current for the grid.",
    6: "Cats purr and sleep most of the day.",
}


def _docs(corpus=CORPUS):
    out = []
    for ref, text in corpus.items():
        counts, length = term_counts(text)
        out.append(Doc(ref, counts, length))
    return out


# ------------------------------------------------------------------ BM25
def test_bm25_with_whole_corpus_stats_scores_a_subset_like_the_full_scan():
    docs = _docs()
    full = score_all({"solar": 1.0, "electricity": 1.0}, docs)
    subset = [d for d in docs if "solar" in d.terms or "electricity" in d.terms]
    stats = CorpusStats(len(docs), sum(d.length for d in docs) / len(docs))
    assert [
        (round(s, 12), r) for s, _, r in score_all({"solar": 1.0, "electricity": 1.0}, subset, stats)
    ] == [(round(s, 12), r) for s, _, r in full]
    # A weighted query with every weight 1 is the plain query.
    assert rank(["solar", "electricity"], docs, 10) == [(round(s, 4), r) for s, _, r in full]


# ------------------------------------------------------------------ RM3
def test_rm3_interpolates_the_query_with_the_feedback_terms():
    docs = {d.ref: d for d in _docs()}
    feedback = [(2.0, docs[1]), (1.0, docs[2])]
    weights = retrieval.rm3_weights(["solar"], feedback, fb_terms=4, original_weight=0.5)
    assert math.isclose(sum(weights.values()), 1.0)
    assert weights["solar"] >= 0.5  # lambda * P(w|Q) plus its own feedback mass
    added = [t for t in weights if t != "solar"]
    # Terms of both feedback chunks are the most probable; equal ones break alphabetically.
    assert added == ["cells", "convert", "electricity", "panels"] and "cats" not in weights
    # Deterministic, and the allow filter only limits added terms.
    assert retrieval.rm3_weights(["solar"], feedback, fb_terms=4) == retrieval.rm3_weights(
        ["solar"], feedback, fb_terms=4
    )
    only_short = retrieval.rm3_weights(["solar"], feedback, allow=lambda t: len(t) <= 5)
    assert "solar" in only_short and all(len(t) <= 5 for t in only_short)
    assert retrieval.rm3_weights(["solar"], []) == {}
    assert retrieval.rm3_weights([], feedback) == {}


# ------------------------------------------------------------------ RRF
def test_reciprocal_rank_fusion_uses_k_60():
    fused = retrieval.rrf([["a", "b", "c"], ["c", "a"]])
    assert math.isclose(fused["a"], 1 / 61 + 1 / 62)
    assert math.isclose(fused["c"], 1 / 63 + 1 / 61)
    assert math.isclose(fused["b"], 1 / 62)
    assert sorted(fused, key=lambda r: -fused[r]) == ["a", "c", "b"]


# ------------------------------------------------------------------ near duplicates
def test_simhash_is_stable_and_near_duplicates_are_dropped():
    docs = {d.ref: d for d in _docs()}
    assert retrieval.simhash(docs[1].terms) == retrieval.simhash(dict(docs[1].terms))
    assert retrieval.hamming(0b1011, 0b0001) == 2
    assert retrieval.is_near_duplicate(docs[2], docs[3])  # one extra word
    assert not retrieval.is_near_duplicate(docs[1], docs[4])
    hits = [retrieval.Hit(r) for r in (2, 3, 1, 4)]
    kept, removed = retrieval.dedupe(hits, docs)
    assert [h.ref for h in kept] == [2, 1, 4] and removed == 1
    assert kept[0].near_duplicates == [3]
    # A limit stops the walk once enough distinct hits are kept.
    kept, _ = retrieval.dedupe([retrieval.Hit(r) for r in (1, 4, 6)], docs, limit=2)
    assert [h.ref for h in kept] == [1, 4]


# ------------------------------------------------------------------ MMR
def test_mmr_trades_relevance_for_novelty():
    docs = {
        "a": Doc("a", {"x": 1, "y": 1, "z": 1}, 3),
        "b": Doc("b", {"x": 1, "y": 1, "z": 1, "w": 1}, 4),
        "c": Doc("c", {"q": 1, "r": 1}, 2),
    }
    hits = [
        retrieval.Hit("a", bm25=1.0, rrf=0.03),
        retrieval.Hit("b", bm25=0.95, rrf=0.029),
        retrieval.Hit("c", bm25=0.7, rrf=0.02),
    ]
    assert [h.ref for h in retrieval.mmr(hits, docs, 3, lam=0.7)] == ["a", "c", "b"]
    assert [h.ref for h in retrieval.mmr(hits, docs, 3, lam=1.0)] == ["a", "b", "c"]  # pure relevance
    assert retrieval.mmr(hits, docs, 0) == [] and retrieval.mmr([], docs, 3) == []
    picked = retrieval.mmr(hits, docs, 1)
    assert picked[0].mmr == pytest.approx(0.7)


# ------------------------------------------------------------------ whole pipeline
def test_retrieve_on_a_fixed_corpus():
    docs = _docs()
    found = retrieval.retrieve(["solar", "electricity"], docs, k=5)
    refs = [h.ref for h in found.hits]
    assert refs[0] == 1
    assert 3 not in refs and found.duplicates_removed == 1  # the near-copy of chunk 2
    assert 6 not in refs  # nothing in common with the query or its expansion
    by_ref = {h.ref: h for h in found.hits}
    assert by_ref[2].near_duplicates == [3]
    # Chunk 5 shares no query term: it is found through the expansion, ranked after direct matches.
    assert by_ref[5].matched_by == ["expansion"] and by_ref[5].bm25 == 0
    assert refs.index(5) > max(refs.index(r) for r in (1, 2, 4))
    assert set(by_ref[5].expansion_terms) <= set(found.expansion)
    assert by_ref[1].provenance()["ranks"]["query"] == 1
    assert by_ref[1].scores()["mmr"] is not None
    # The same input gives the same output.
    again = retrieval.retrieve(["solar", "electricity"], _docs(), k=5)
    assert [(h.ref, h.scores()) for h in again.hits] == [(h.ref, h.scores()) for h in found.hits]


def test_with_every_stage_off_the_pipeline_is_plain_bm25():
    docs = _docs()
    found = retrieval.retrieve(
        ["solar", "electricity"], docs, k=10, expand=False, dedup=False, diversify=False
    )
    assert [(round(h.bm25, 4), h.ref) for h in found.hits] == rank(["solar", "electricity"], docs, 10)
    assert found.expansion == {} and all(h.matched_by == ["query"] for h in found.hits)
    assert retrieval.retrieve(["absent"], docs).hits == []


# ------------------------------------------------------------------ service: scan and prefilter
async def _seed(db, owner_id, corpus=CORPUS):
    async with db.sessionmaker() as s:
        kb = KnowledgeBase(owner_id=owner_id, name="energy")
        s.add(kb)
        await s.flush()
        for ref, text in corpus.items():
            await service.ingest_text(s, kb, title=f"doc{ref}", text=text)
        await s.commit()
        return kb.id


def _comparable(found):
    return [(r["chunk_id"], r["score"], r["scores"], r["provenance"]) for r in found["results"]], found[
        "pipeline"
    ]["expansion_terms"]


async def test_prefiltered_search_ranks_exactly_like_the_full_scan(db, run_row):
    kb_id = await _seed(db, run_row.owner_id)
    async with db.sessionmaker() as s:
        for kw in ({}, {"expand": True, "dedup": True, "diversify": True}):
            scan = await service.search(s, [kb_id], "solar electricity", 8, prefilter_min_chunks=None, **kw)
            filtered = await service.search(s, [kb_id], "solar electricity", 8, prefilter_min_chunks=0, **kw)
            assert filtered["pipeline"]["prefiltered"] and not scan["pipeline"]["prefiltered"]
            assert _comparable(filtered) == _comparable(scan) and scan["results"]
        # Defaults stay plain BM25: only chunks containing a query term, best first.
        plain = await service.search(s, [kb_id], "solar electricity", 8)
        assert all(r["provenance"]["matched_by"] == ["query"] for r in plain["results"])
        assert plain["pipeline"]["expanded"] is False
        full = await service.search(
            s, [kb_id], "solar electricity", 8, expand=True, dedup=True, diversify=True
        )
        assert any(r["provenance"]["matched_by"] == ["expansion"] for r in full["results"])
        assert full["pipeline"]["duplicates_removed"] == 1
        # A term outside ASCII cannot be prefiltered with LIKE: the scope is scanned instead.
        accents = await service.search(s, [kb_id], "électricité solar", 8, prefilter_min_chunks=0)
        assert accents["pipeline"]["prefiltered"] is False and accents["results"]


async def test_prefilter_reports_truncation_and_respects_the_scope(db, run_row, monkeypatch):
    kb_id = await _seed(db, run_row.owner_id)
    monkeypatch.setattr(service, "MAX_SEARCH_CHUNKS", 2)
    async with db.sessionmaker() as s:
        found = await service.search(s, [kb_id], "electricity", 8, prefilter_min_chunks=0)
        assert found["truncated"] is True and len(found["results"]) <= 2
        assert (await service.search(s, [], "electricity", 8))["results"] == []


# ------------------------------------------------------------------ the agent tool
async def test_knowledge_search_tool_shows_scores_and_provenance(db, run_row):
    await _seed(db, run_row.owner_id)
    ctx, _ = make_ctx(db, run_row, QUIET, FakeLLM(lambda req: reply("ok")))
    tctx = ToolCallContext(ctx, "m1", "Ada", "researcher", None, "c1")
    out = await KnowledgeSearch().invoke({"query": "solar electricity"}, tctx)
    assert not out.is_error
    assert "via expansion" in out.content  # chunk 5 matched only expansion terms
    first = out.data["results"][0]
    assert first["filename"] == "doc1.txt" and first["provenance"]["matched_by"] == ["query", "expansion"]
    assert {"bm25", "bm25_expanded", "rrf", "mmr"} <= set(first["scores"])
    assert out.data["pipeline"]["expanded"] and out.data["pipeline"]["duplicates_removed"] == 1
    exact = await KnowledgeSearch().invoke(
        {"query": "solar electricity", "expand": False, "diversify": False}, tctx
    )
    assert "via expansion" not in exact.content and len(exact.data["results"]) == 4
    # The default and the cap on hits.
    assert KnowledgeSearch.Args(query="q").k == retrieval.DEFAULT_K
    assert KnowledgeSearch().parse({"query": "q", "k": retrieval.MAX_K + 1}) is None


async def test_search_api_takes_the_pipeline_switches(client, auth):
    kb = await _kb(client, auth)
    await _upload(client, auth, kb["id"], "a.md", "Dendrites grow on lithium anodes inside cells.")
    await _upload(client, auth, kb["id"], "b.md", "Lithium anodes and solid electrolytes resist growth.")
    await _upload(client, auth, kb["id"], "c.md", "Solid electrolytes are not flammable.")
    url = f"/api/v1/knowledge-bases/{kb['id']}/search"
    plain = (await client.get(url, headers=auth, params={"q": "dendrites"})).json()
    assert [r["filename"] for r in plain["results"]] == ["a.md"]
    full = (
        await client.get(
            url,
            headers=auth,
            params={"q": "dendrites", "expand": "true", "dedup": "true", "diversify": "true"},
        )
    ).json()
    names = [r["filename"] for r in full["results"]]
    assert names[0] == "a.md" and "b.md" in names
    assert full["results"][0]["provenance"]["ranks"]["query"] == 1
