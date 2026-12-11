"""Knowledge bases (documents + BM25 search) and long-term memory items."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, File, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import Text, and_, cast, func, or_, select

from argus.api.deps import CurrentPrincipal, DbDep, SettingsDep, write_scope
from argus.core.errors import ArgusError, Conflict, NotFound
from argus.db.base import utcnow
from argus.db.models import Council, KnowledgeBase, KnowledgeDocument, MemoryItem
from argus.knowledge import memory, service
from argus.knowledge.service import MAX_FILE_BYTES, MAX_TEXT_CHARS, LimitExceeded
from argus.tools.web import FetchBlocked, default_client, default_resolver, fetch_raw, readable

router = APIRouter(tags=["knowledge"], dependencies=[write_scope("knowledge:write")])


class KnowledgeBaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


class KnowledgeBasePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class TextDocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    source_url: str | None = Field(default=None, max_length=2000)


class UrlDocumentIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=300)


MemoryKind = Literal["episodic", "semantic", "procedural"]
# Stored tags are trimmed to 40 characters (argus.knowledge.memory); longer ones are still accepted.
_Tag = Annotated[str, Field(max_length=200)]


class MemoryIn(BaseModel):
    text: str = Field(min_length=1, max_length=service.MAX_MEMORY_TEXT)
    key: str = Field(default="", max_length=120)
    tags: list[_Tag] = Field(default_factory=list, max_length=20)
    council_id: uuid.UUID | None = None
    kind: MemoryKind | None = None  # semantic for a new note; an update by key keeps the old kind
    importance: float | None = Field(default=None, ge=0, le=1)
    expires_at: datetime | None = None
    supersedes: uuid.UUID | None = None  # a note of the same scope this one replaces


class MemoryPatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=service.MAX_MEMORY_TEXT)
    tags: list[_Tag] | None = Field(default=None, max_length=20)
    kind: MemoryKind | None = None
    importance: float | None = Field(default=None, ge=0, le=1)
    expires_at: datetime | None = None  # null clears the expiry
    current: bool | None = None  # true makes a superseded note current again


def _kb_out(kb: KnowledgeBase, stats: dict[str, int]) -> dict:
    return {
        "id": str(kb.id),
        "name": kb.name,
        "description": kb.description,
        "kind": kb.kind,
        "document_count": stats.get("document_count", 0),
        "chunk_count": stats.get("chunk_count", 0),
        "max_chunks": service.MAX_LIBRARY_CHUNKS if kb.kind == "library" else service.MAX_KB_CHUNKS,
        "created_at": kb.created_at.isoformat(),
        "updated_at": kb.updated_at.isoformat(),
    }


def _doc_out(d: KnowledgeDocument) -> dict:
    return {
        "id": str(d.id),
        "kb_id": str(d.kb_id),
        "filename": d.filename,
        "content_type": d.content_type,
        "size": d.size,
        "sha256": d.sha256,
        "chunk_count": d.chunk_count,
        "title": d.title,
        "origin": d.origin,
        "source_url": d.source_url,
        "run_id": str(d.run_id) if d.run_id else None,
        "created_at": d.created_at.isoformat(),
        "updated_at": d.updated_at.isoformat(),
    }


async def _owned_kb(db, owner_id: uuid.UUID, kb_id: uuid.UUID) -> KnowledgeBase:
    kb = await db.get(KnowledgeBase, kb_id)
    if kb is None or kb.owner_id != owner_id:
        raise NotFound("Knowledge base not found")
    return kb


async def _name_taken(db, owner_id: uuid.UUID, name: str, exclude: uuid.UUID | None = None) -> bool:
    q = select(KnowledgeBase.id).where(KnowledgeBase.owner_id == owner_id, KnowledgeBase.name == name)
    if exclude is not None:
        q = q.where(KnowledgeBase.id != exclude)
    return (await db.execute(q)).first() is not None


# ------------------------------------------------------------------ knowledge bases
@router.get("/knowledge-bases")
async def list_kbs(principal: CurrentPrincipal, db: DbDep) -> dict:
    await service.library_kb(db, principal.id)  # always listed, even before anything is captured
    kbs = list(
        (
            await db.execute(
                select(KnowledgeBase)
                .where(KnowledgeBase.owner_id == principal.id)
                .order_by(KnowledgeBase.name)
            )
        ).scalars()
    )
    kbs.sort(key=lambda k: k.kind != "library")  # the research library first, then by name
    stats = await service.kb_stats(db, [k.id for k in kbs])
    return {"knowledge_bases": [_kb_out(k, stats[k.id]) for k in kbs]}


@router.post("/knowledge-bases", status_code=status.HTTP_201_CREATED)
async def create_kb(data: KnowledgeBaseIn, principal: CurrentPrincipal, db: DbDep) -> dict:
    name = data.name.strip()
    if await _name_taken(db, principal.id, name):
        raise Conflict(f"You already have a knowledge base named '{name}'")
    count = len(
        (await db.execute(select(KnowledgeBase.id).where(KnowledgeBase.owner_id == principal.id))).all()
    )
    if count >= service.MAX_KBS_PER_OWNER:
        raise LimitExceeded(f"At most {service.MAX_KBS_PER_OWNER} knowledge bases per account")
    kb = KnowledgeBase(owner_id=principal.id, name=name, description=data.description)
    db.add(kb)
    await db.flush()
    await db.refresh(kb)
    return _kb_out(kb, {})


_EXPAND = "Add RM3 pseudo-relevance-feedback terms and fuse both rankings (RRF)"
_DEDUP = "Drop near-duplicate passages"
_DIVERSIFY = "Re-rank for diversity (MMR, lambda 0.7)"


@router.get("/knowledge-bases/search")
async def search_all(
    principal: CurrentPrincipal,
    db: DbDep,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    k: Annotated[int, Query(ge=1, le=service.MAX_K)] = 10,
    kb: Annotated[list[uuid.UUID] | None, Query()] = None,
    expand: Annotated[bool, Query(description=_EXPAND)] = False,
    dedup: Annotated[bool, Query(description=_DEDUP)] = False,
    diversify: Annotated[bool, Query(description=_DIVERSIFY)] = False,
) -> dict:
    """Search across the caller's knowledge bases, optionally filtered by ``kb`` ids."""
    q_ids = select(KnowledgeBase.id).where(KnowledgeBase.owner_id == principal.id)
    if kb:
        q_ids = q_ids.where(KnowledgeBase.id.in_(kb))
    ids = [r[0] for r in await db.execute(q_ids)]
    return await service.search(db, ids, q, k, expand=expand, dedup=dedup, diversify=diversify)


@router.get("/knowledge-bases/{kb_id}")
async def get_kb(kb_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> dict:
    kb = await _owned_kb(db, principal.id, kb_id)
    stats = await service.kb_stats(db, [kb.id])
    return _kb_out(kb, stats[kb.id])


@router.patch("/knowledge-bases/{kb_id}")
async def update_kb(
    kb_id: uuid.UUID, data: KnowledgeBasePatch, principal: CurrentPrincipal, db: DbDep
) -> dict:
    kb = await _owned_kb(db, principal.id, kb_id)
    if data.name is not None:
        name = data.name.strip()
        if await _name_taken(db, principal.id, name, exclude=kb.id):
            raise Conflict(f"You already have a knowledge base named '{name}'")
        kb.name = name
    if data.description is not None:
        kb.description = data.description
    await db.flush()
    await db.refresh(kb)
    stats = await service.kb_stats(db, [kb.id])
    return _kb_out(kb, stats[kb.id])


@router.delete("/knowledge-bases/{kb_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb(kb_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> Response:
    kb = await _owned_kb(db, principal.id, kb_id)
    await db.delete(kb)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ documents
@router.get("/knowledge-bases/{kb_id}/documents")
async def list_documents(kb_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> dict:
    kb = await _owned_kb(db, principal.id, kb_id)
    docs = (
        await db.execute(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.kb_id == kb.id)
            .order_by(KnowledgeDocument.created_at.desc())
        )
    ).scalars()
    return {"documents": [_doc_out(d) for d in docs]}


@router.post("/knowledge-bases/{kb_id}/documents", status_code=status.HTTP_201_CREATED)
async def upload_document(
    kb_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, file: UploadFile = File(...)
) -> dict:
    kb = await _owned_kb(db, principal.id, kb_id)
    data = await file.read(MAX_FILE_BYTES + 1)
    doc = await service.ingest(db, kb, file.filename or "", file.content_type, data)
    await db.refresh(doc)
    return _doc_out(doc)


@router.post("/knowledge-bases/{kb_id}/documents/text", status_code=status.HTTP_201_CREATED)
async def add_text_document(
    kb_id: uuid.UUID, data: TextDocumentIn, principal: CurrentPrincipal, db: DbDep
) -> dict:
    """Add pasted text (notes, an abstract, an article) as a document."""
    kb = await _owned_kb(db, principal.id, kb_id)
    doc = await service.ingest_text(db, kb, title=data.title, text=data.text, source_url=data.source_url)
    await db.refresh(doc)
    return _doc_out(doc)


@router.post("/knowledge-bases/{kb_id}/documents/url", status_code=status.HTTP_201_CREATED)
async def add_url_document(
    kb_id: uuid.UUID, data: UrlDocumentIn, principal: CurrentPrincipal, db: DbDep, settings: SettingsDep
) -> dict:
    """Fetch a web page or text document (same SSRF checks as the agents' web_fetch) and add it."""
    kb = await _owned_kb(db, principal.id, kb_id)
    allow_private = settings.web_fetch_allow_private_urls
    try:
        async with default_client(allow_private) as client:
            final_url, ctype, raw = await fetch_raw(
                data.url.strip(),
                allow_domains=["*"],
                block_private=not allow_private,
                client=client,
                resolver=default_resolver,
            )
    except FetchBlocked as exc:
        raise ArgusError(f"Could not fetch that URL: {exc}") from exc
    except httpx.HTTPError as exc:
        raise ArgusError(f"Could not fetch that URL: {type(exc).__name__}") from exc
    title, text = readable(raw, ctype)
    doc = await service.ingest_text(
        db, kb, title=data.title or title or final_url, text=text, origin="url", source_url=final_url
    )
    await db.refresh(doc)
    return _doc_out(doc)


@router.delete("/knowledge-bases/{kb_id}/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    kb_id: uuid.UUID, doc_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep
) -> Response:
    kb = await _owned_kb(db, principal.id, kb_id)
    doc = await db.get(KnowledgeDocument, doc_id)
    if doc is None or doc.kb_id != kb.id:
        raise NotFound("Document not found")
    await db.delete(doc)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/knowledge-bases/{kb_id}/search")
async def search_kb(
    kb_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    k: Annotated[int, Query(ge=1, le=service.MAX_K)] = 10,
    expand: Annotated[bool, Query(description=_EXPAND)] = False,
    dedup: Annotated[bool, Query(description=_DEDUP)] = False,
    diversify: Annotated[bool, Query(description=_DIVERSIFY)] = False,
) -> dict:
    kb = await _owned_kb(db, principal.id, kb_id)
    return await service.search(db, [kb.id], q, k, expand=expand, dedup=dedup, diversify=diversify)


# ------------------------------------------------------------------ memory
@router.get("/memory")
async def list_memory(
    principal: CurrentPrincipal,
    db: DbDep,
    council_id: uuid.UUID | None = None,
    scope: Annotated[str, Query(pattern="^(all|council|global)$")] = "all",
    q: Annotated[str, Query(max_length=500)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    kind: Annotated[list[MemoryKind] | None, Query()] = None,
    active: bool = False,
    before: Annotated[
        datetime | None, Query(description="Cursor: items last updated before this (unranked listings only)")
    ] = None,
    before_id: Annotated[
        uuid.UUID | None,
        Query(
            description="Cursor tie-breaker: with `before`, also the items updated at exactly `before` whose "
            "id sorts below this (pass `next_before` and `next_before_id` from a page)"
        ),
    ] = None,
) -> dict:
    """List memory items. ``council_id`` narrows to one council; ``scope=global`` to council-less items.
    ``kind`` (repeatable) keeps those kinds; ``active`` hides expired and superseded notes. A query
    within one scope is ranked as agents recall (argus.knowledge.memory), without counting as a recall.
    Unranked listings are newest first; a full page carries ``next_before``/``next_before_id``."""
    now = utcnow()
    if q.strip() and (council_id or scope == "global"):
        ranked = await service.search_memory(
            db,
            owner_id=principal.id,
            council_id=council_id,
            query=q,
            k=min(limit, service.MAX_K),
            kinds=kind,
            now=now,
        )
        return {"items": [{**service.memory_out(m, now), "score": s} for s, m in ranked]}
    stmt = select(MemoryItem).where(MemoryItem.owner_id == principal.id)
    if council_id is not None:
        stmt = stmt.where(MemoryItem.council_id == council_id)
    elif scope == "global":
        stmt = stmt.where(MemoryItem.council_id.is_(None))
    elif scope == "council":
        stmt = stmt.where(MemoryItem.council_id.is_not(None))
    if kind:
        stmt = stmt.where(MemoryItem.kind.in_(kind))
    if active:
        stmt = stmt.where(MemoryItem.superseded_by.is_(None))
    if q.strip():
        # Filter in SQL, before the limit: filtering the newest ``limit`` rows afterwards hid every
        # older match.
        needle = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(
            or_(
                func.lower(MemoryItem.key).like(needle, escape="\\"),
                func.lower(MemoryItem.text).like(needle, escape="\\"),
                func.lower(cast(MemoryItem.tags, Text)).like(needle, escape="\\"),
            )
        )
    if before is not None and before_id is not None:
        # Keyset on (updated_at, id): items sharing a timestamp across a page boundary are neither
        # skipped nor repeated.
        stmt = stmt.where(
            or_(
                MemoryItem.updated_at < before,
                and_(MemoryItem.updated_at == before, MemoryItem.id < before_id),
            )
        )
    elif before is not None:
        stmt = stmt.where(MemoryItem.updated_at < before)
    page = list(
        (
            await db.execute(stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc()).limit(limit))
        ).scalars()
    )
    rows = [m for m in page if not memory.is_expired(m, now)] if active else page
    body: dict = {"items": [service.memory_out(m, now) for m in rows]}
    if len(page) == limit:
        # A full page (counted before expired notes are hidden) may have more after it.
        body["next_before"] = page[-1].updated_at.isoformat()
        body["next_before_id"] = str(page[-1].id)
    return body


@router.post("/memory", status_code=status.HTTP_201_CREATED)
async def create_memory(data: MemoryIn, principal: CurrentPrincipal, db: DbDep) -> dict:
    if data.council_id is not None:
        council = await db.get(Council, data.council_id)
        if council is None or council.owner_id != principal.id:
            raise NotFound("Council not found")
    item = await service.write_memory(
        db,
        owner_id=principal.id,
        council_id=data.council_id,
        text=data.text,
        key=data.key,
        tags=data.tags,
        created_by="user",
        kind=data.kind,
        importance=data.importance,
        expires_at=data.expires_at,
        supersedes=data.supersedes,
    )
    await db.refresh(item)
    return service.memory_out(item)


@router.patch("/memory/{item_id}")
async def update_memory(
    item_id: uuid.UUID, data: MemoryPatch, principal: CurrentPrincipal, db: DbDep
) -> dict:
    item = await db.get(MemoryItem, item_id)
    if item is None or item.owner_id != principal.id:
        raise NotFound("Memory item not found")
    fields = data.model_fields_set
    if data.text is not None:
        item.text = data.text.strip()
        if not item.text:
            raise ArgusError("Memory text is required")
    if data.tags is not None:
        item.tags = sorted({t.strip().lower()[:40] for t in data.tags if t.strip()})[:20]
    if data.kind is not None:
        item.kind = data.kind
    if data.importance is not None:
        item.importance = data.importance
    if "expires_at" in fields:
        item.expires_at = memory.aware(data.expires_at)
    if data.current:
        item.superseded_by = None
    await db.flush()
    await db.refresh(item)
    return service.memory_out(item)


@router.delete("/memory/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(item_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> Response:
    item = await db.get(MemoryItem, item_id)
    if item is None or item.owner_id != principal.id:
        raise NotFound("Memory item not found")
    await db.delete(item)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
