"""Agent tools for knowledge-base search and council-scoped long-term memory.

Which knowledge bases a run may search: the council snapshot's ``knowledge_base_ids`` (ids or names)
when present, otherwise every knowledge base the run's owner has. Knowledge bases the user linked to
the run (``Run.knowledge_base_ids``) and the owner's research library are always included. The scope
is cached per run; linking knowledge mid-run drops the cache (``SCOPE_KEY``). Memory is scoped to the
run's council (or to the owner's council-less memory for ad-hoc runs); its ranking is in
``argus.knowledge.memory``. Each member's short-term scratchpad tools are in ``argus.tools.memory``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from argus.core.errors import ArgusError
from argus.db.models import KnowledgeBase, Run
from argus.knowledge import retrieval, service
from argus.tools.base import StrList, Tool, ToolCallContext, ToolResult
from argus.tools.memory import scratchpad_tools

SCOPE_KEY = "knowledge_scope"
_SCOPE_KEY = SCOPE_KEY


async def _scope(ctx: ToolCallContext) -> dict[str, Any]:
    """Resolve (once per run) the council id and the knowledge bases this run may read."""
    cached = ctx.run.extra.get(_SCOPE_KEY)
    if cached is not None:
        return cached
    async with ctx.run.sessionmaker() as s:
        run = await s.get(Run, ctx.run.run_id)
        snapshot = (run.council_snapshot or {}) if run else {}
        council_id = run.council_id if run else None
        linked = {str(i) for i in (run.knowledge_base_ids or [])} if run else set()
        kbs = list(
            (
                await s.execute(select(KnowledgeBase).where(KnowledgeBase.owner_id == ctx.run.owner_id))
            ).scalars()
        )
    allowed = snapshot.get("knowledge_base_ids")
    if isinstance(allowed, list):
        wanted = {str(a) for a in allowed} | linked
        kbs = [k for k in kbs if str(k.id) in wanted or k.name in wanted or k.kind == "library"]
    if ctx.run.kind != "user":  # only what the protocol linked: the rest changes with the owner's work
        kbs = [k for k in kbs if str(k.id) in linked]
    scope = {"council_id": council_id, "kbs": {k.name: k.id for k in kbs}}
    ctx.run.extra[_SCOPE_KEY] = scope
    return scope


def _no_memory(ctx: ToolCallContext, scope: dict[str, Any]) -> bool:
    """A lab run without a council of its own: its memory would be the owner's council-less notes."""
    return ctx.run.kind != "user" and scope["council_id"] is None


def _kb_name(name: str, kbs: dict[str, uuid.UUID]) -> str | None:
    """The in-scope knowledge base ``name`` refers to, ignoring case and surrounding or repeated
    whitespace."""
    if name in kbs:
        return name
    want = " ".join(name.split()).casefold()
    return next((k for k in kbs if " ".join(k.split()).casefold() == want), None)


class KnowledgeSearch(Tool):
    name = "knowledge_search"
    parallel_safe = True
    description = (
        "Search the user's uploaded knowledge bases (documents) for passages relevant to a query. "
        "Returns ranked passages with citations [knowledge base/document#chunk]; cite them when used. "
        "The query is expanded with related terms from the best passages, near-duplicates are "
        "dropped and the results are diversified; passages found only through the expansion are "
        "marked 'via expansion'. Set expand=false for exact-term matching."
    )

    class Args(BaseModel):
        query: str = Field(min_length=1, max_length=500)
        k: int = Field(default=retrieval.DEFAULT_K, ge=1, le=retrieval.MAX_K)
        knowledge_bases: StrList | None = Field(
            default=None, max_length=20, description="Restrict to these knowledge base names"
        )
        expand: bool = Field(default=True, description="Add related terms from the best passages (RM3)")
        diversify: bool = Field(default=True, description="Drop near-duplicates and diversify (MMR)")

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        scope = await _scope(ctx)
        kbs: dict[str, uuid.UUID] = scope["kbs"]
        if not kbs:
            return ToolResult.error("No knowledge bases are available to this run")
        if args.knowledge_bases:
            named = {n: _kb_name(n, kbs) for n in args.knowledge_bases}
            unknown = [n for n, k in named.items() if k is None]
            if unknown:
                return ToolResult.error(
                    f"Unknown or not permitted knowledge base(s): {', '.join(unknown)}. "
                    f"Available: {', '.join(sorted(kbs))}"
                )
            ids = list(dict.fromkeys(kbs[k] for k in named.values() if k is not None))
        else:
            ids = list(kbs.values())
        async with ctx.run.sessionmaker() as s:
            found = await service.search(
                s,
                ids,
                args.query,
                args.k,
                expand=args.expand,
                dedup=args.diversify,
                diversify=args.diversify,
            )
        results = found["results"]
        if not results:
            return ToolResult(
                f"No passages matched '{args.query}' in: {', '.join(sorted(kbs))}",
                data={"results": [], "terms": found["terms"]},
            )
        lines = []
        sources = ctx.run.sources
        for i, r in enumerate(results, 1):
            # Library and URL documents cite their original page; uploads cite the knowledge base.
            url = r.get("source_url") or f"kb://{r['kb_name']}/{r['filename']}#chunk-{r['chunk_index']}"
            source = sources.get(url)
            if source is None:
                source = {
                    "source_id": f"src_{len(sources) + 1}",
                    "n": len(sources) + 1,
                    "url": url,
                    "title": f"{r.get('title') or r['filename']} ({r['kb_name']}, chunk {r['chunk_index']})",
                    "retrieved_at": datetime.now(UTC).isoformat(),
                }
                sources[url] = source
                await ctx.run.sink.emit(
                    "citation.added",
                    {**source, "snippet": r["snippet"][:280], "claim_refs": []},
                    step_id=ctx.step_id,
                )
            prov = r.get("provenance") or {}
            via = (
                f", via expansion: {', '.join(prov.get('expansion_terms') or [])}"
                if prov.get("matched_by") == ["expansion"]
                else ""
            )
            lines.append(
                f"[{i}] [Source {source['n']}] {r['citation']} (score {r['score']}{via})\n{r['text']}"
            )
        keys = ("kb_name", "kb_id", "document_id", "filename", "chunk_index", "score", "scores", "provenance")
        citations = [{k: r[k] for k in keys if k in r} for r in results]
        return ToolResult(
            "\n\n".join(lines),
            data={"results": citations, "terms": found["terms"], "pipeline": found.get("pipeline", {})},
        )


class KnowledgeRead(Tool):
    name = "knowledge_read"
    parallel_safe = True
    description = (
        "Read a whole document from the user's knowledge bases in order, by file name or document id "
        "(as knowledge_search cites it; 'knowledge base/file name' works too). Spreadsheets (CSV, "
        "XLSX) come back row by row with every column labelled: read them in full before computing "
        "totals, ranges or comparisons. Long documents are paged: pass the returned `next` as `start` "
        "to continue."
    )

    class Args(BaseModel):
        document: str = Field(min_length=1, max_length=300, description="File name or document id")
        knowledge_base: str | None = Field(default=None, max_length=200, description="Knowledge base name")
        start: int = Field(default=0, ge=0, le=100_000, description="Chunk to start from")
        max_chars: int = Field(default=20_000, ge=1_000, le=60_000)

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        kbs: dict[str, uuid.UUID] = (await _scope(ctx))["kbs"]
        every = list(kbs.values())
        ids = every
        if args.knowledge_base is not None:
            name = _kb_name(args.knowledge_base, kbs)
            if name is None:
                return ToolResult.error(
                    f"Unknown or not permitted knowledge base: {args.knowledge_base}. "
                    f"Available: {', '.join(sorted(kbs))}"
                )
            ids = [kbs[name]]
        async with ctx.run.sessionmaker() as s:
            doc = await service.read_document(
                s, ids, args.document, start=args.start, max_chars=args.max_chars
            )
            if doc is None and len(ids) < len(every):
                # Named the wrong knowledge base: the document may still be in another one in scope.
                doc = await service.read_document(
                    s, every, args.document, start=args.start, max_chars=args.max_chars
                )
            suggestions = [] if doc is not None else await service.suggest_documents(s, ids, args.document)
        if doc is None:
            where = ", ".join(sorted(kbs)) or "no knowledge bases"
            hint = (
                "Did you mean one of these? (pass the file name as `document`):\n"
                + "\n".join(f"- {name}" for name in suggestions)
                if suggestions
                else "Those knowledge bases have no documents."
            )
            return ToolResult.error(f"No document '{args.document}' in: {where}. {hint}")
        url = doc["source_url"] or f"kb://{doc['kb_name']}/{doc['filename']}"
        sources = ctx.run.sources
        source = sources.get(url)
        if source is None:
            source = {
                "source_id": f"src_{len(sources) + 1}",
                "n": len(sources) + 1,
                "url": url,
                "title": f"{doc['title'] or doc['filename']} ({doc['kb_name']})",
                "retrieved_at": datetime.now(UTC).isoformat(),
            }
            sources[url] = source
            snip = doc["text"][:280]
            await ctx.run.sink.emit(
                "citation.added", {**source, "snippet": snip, "claim_refs": []}, step_id=ctx.step_id
            )
        more = (
            f"\n\n[chunks {doc['start']}-{doc['next'] - 1} of {doc['chunk_count']}; "
            f"continue with start={doc['next']}]"
            if doc["next"] is not None
            else ""
        )
        header = f"[Source {source['n']}] {doc['kb_name']}/{doc['filename']} ({doc['content_type']})\n\n"
        return ToolResult(
            header + doc["text"] + more,
            data={k: doc[k] for k in ("document_id", "filename", "kb_name", "start", "next", "chunk_count")},
        )


MemoryKind = Literal["episodic", "semantic", "procedural"]
RECALL_CHARS = 8_000  # one recall, all notes together (LoCoMo: a few notes beat many)


class MemoryWrite(Tool):
    name = "memory_write"
    description = (
        "Save a durable note to this council's long-term memory so future runs can recall it. "
        "kind: semantic (a fact, the default), episodic (what happened) or procedural (how to do "
        "something). Use a short `key` to update an existing note instead of duplicating it, "
        "`supersedes` with a note id when this note corrects or contradicts that one, `importance` "
        "(0 to 1) for how much it matters, and `expires_in_days` for notes that go stale."
    )

    class Args(BaseModel):
        text: str = Field(min_length=1, max_length=service.MAX_MEMORY_TEXT)
        key: str = Field(default="", max_length=120)
        tags: StrList = Field(default_factory=list, max_length=20)
        kind: MemoryKind | None = Field(default=None, description="Default semantic; kept on update")
        importance: float | None = Field(default=None, ge=0, le=1)
        expires_in_days: float | None = Field(default=None, gt=0, le=3650)
        supersedes: str | None = Field(default=None, max_length=64, description="Id of a note this replaces")

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        scope = await _scope(ctx)
        if _no_memory(ctx, scope):
            return ToolResult.error("This council has no long-term memory.")
        now = datetime.now(UTC)
        supersedes = None
        if args.supersedes:
            try:
                supersedes = uuid.UUID(args.supersedes.strip())
            except ValueError:
                return ToolResult.error(f"supersedes must be a memory id, not '{args.supersedes}'")
        try:
            async with ctx.run.sessionmaker() as s:
                item = await service.write_memory(
                    s,
                    owner_id=ctx.run.owner_id,
                    council_id=scope["council_id"],
                    text=args.text,
                    key=args.key,
                    tags=args.tags,
                    run_id=ctx.run.run_id,
                    created_by=ctx.member_name,
                    kind=args.kind,
                    importance=args.importance,
                    expires_at=now + timedelta(days=args.expires_in_days) if args.expires_in_days else None,
                    author_role=ctx.role,
                    supersedes=supersedes,
                    now=now,
                )
                await s.commit()
                item_id, kind = str(item.id), item.kind
        except ArgusError as exc:
            return ToolResult.error(exc.message)
        return ToolResult(
            f"Saved memory {item_id} ({kind})"
            + (f" (key '{args.key}')" if args.key else "")
            + (f", superseding {supersedes}" if supersedes else ""),
            data={"memory_id": item_id, "key": args.key, "kind": kind},
        )


class MemorySearch(Tool):
    name = "memory_search"
    parallel_safe = True
    description = (
        "Recall notes from this council's long-term memory (saved in earlier runs), ranked by "
        "relevance, recency, importance and use. Restrict with `kinds`. An empty query returns the "
        "most recent notes."
    )

    class Args(BaseModel):
        query: str = Field(default="", max_length=500)
        k: int = Field(default=5, ge=1, le=20)
        kinds: list[MemoryKind] | None = Field(default=None, max_length=3)

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        scope = await _scope(ctx)
        if _no_memory(ctx, scope):
            return ToolResult.error("This council has no long-term memory.")
        async with ctx.run.sessionmaker() as s:
            ranked = await service.search_memory(
                s,
                owner_id=ctx.run.owner_id,
                council_id=scope["council_id"],
                query=args.query,
                k=args.k,
                kinds=args.kinds,
                touch=True,
            )
            await s.commit()
        if not ranked:
            return ToolResult("No matching memories.", data={"items": []})
        lines: list[str] = []
        used = 0
        for _score, m in ranked:
            when = m.updated_at.date().isoformat() if m.updated_at else "?"
            label = f"[memory {m.id} {m.kind} {when}" + (f" key={m.key}" if m.key else "") + "]"
            tags = f" tags: {', '.join(m.tags)}" if m.tags else ""
            body = m.text
            room = RECALL_CHARS - used
            if lines and room < 200:
                break
            if len(body) > room:
                body = body[: max(room - 1, 0)].rstrip() + "…"
            used += len(body)
            lines.append(f"{label}{tags}\n{body}")
        return ToolResult(
            "\n\n".join(lines),
            data={
                "items": [
                    {"id": str(m.id), "key": m.key, "kind": m.kind, "score": score}
                    for score, m in ranked[: len(lines)]
                ]
            },
        )


def knowledge_tools() -> list[Tool]:
    return [KnowledgeSearch(), KnowledgeRead(), MemoryWrite(), MemorySearch(), *scratchpad_tools()]
