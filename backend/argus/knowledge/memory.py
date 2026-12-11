"""Long-term agent memory: keyed writes, ranked recall with decay, usage and diversity.

Memory items are council-scoped notes (``MemoryItem``) of three kinds, after the CoALA taxonomy
(Sumers et al., 2023, arXiv:2309.02427): ``episodic`` (what happened in a run), ``semantic``
(facts) and ``procedural`` (how to do something; text only, never run).

Recall scores every live candidate of the scope (not expired, not superseded) for the query:

    rel = bm25(q, m) / max bm25 over the candidates      relevance, normalised to [0, 1]
    rec = 0.5 ** (age_hours / HALF_LIFE_HOURS[kind])      recency of the last write
    imp = importance                                      0..1, set by the writer
    use = log(1 + access_count) / log(1 + USE_SATURATION)  how often it was recalled, capped at 1

    score = W_REL * rel + W_REC * rec + W_IMP * imp + W_USE * use     (dropped when rel < REL_FLOOR)

The weighted sum of recency, importance and relevance is the retrieval function of Generative
Agents (Park et al., 2023, arXiv:2304.03442), with BM25 in place of embedding similarity; their
0.995-per-hour decay is a half-life of about 138 hours, close to the episodic default here.
Relevance is weighted highest because BM25 is noisier than dense similarity, and the floor keeps
recency or importance alone from surfacing an off-topic note. The usage term is the recall-count
reinforcement of MemoryBank (Zhong et al., 2023, arXiv:2305.10250) kept as a small separate term,
so frequently recalled notes are not also kept artificially fresh. The final pick is diversified
with Maximal Marginal Relevance (Carbonell and Goldstein, 1998) over token-set Jaccard similarity,
so a recall does not return several near-copies of one note.

Writes follow Mem0 (Chhikara et al., 2025, arXiv:2504.19413) in spirit, without the model call: a
note with the same key, or the same text, in the same scope updates the existing note rather than
adding a duplicate, and a note can supersede a contradicted one, which is kept but no longer
recalled (the invalidate-not-delete rule of Zep, Rasmussen et al., 2025, arXiv:2501.13956).
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError, NotFound
from argus.db.base import utcnow
from argus.db.models import MEMORY_KINDS, MemoryItem
from argus.knowledge.bm25 import Doc, rank
from argus.knowledge.text import term_counts, tokenize

MAX_MEMORY_TEXT = 4_000
MAX_MEMORY_PER_SCOPE = 2_000
MAX_K = 50
# Automatic run-end episodes kept per scope; the oldest go first.
MAX_EPISODES_PER_SCOPE = 500
EPISODE_IMPORTANCE = 0.4
EPISODE_AUTHOR = "council"
DEFAULT_IMPORTANCE = 0.5

# Scoring weights and limits (see the module docstring).
W_REL, W_REC, W_IMP, W_USE = 1.0, 0.4, 0.4, 0.2
REL_FLOOR = 0.15
USE_SATURATION = 20
MMR_LAMBDA = 0.7
# Hours for recency to halve, by kind. Procedural notes do not decay (None): how to do something
# stays true until it is superseded. Episodes fade in about a week (Generative Agents' ~138 h);
# facts last a season.
HALF_LIFE_HOURS: dict[str, float | None] = {"episodic": 168.0, "semantic": 2_160.0, "procedural": None}

_SENTENCE_END = re.compile(r"(?<=[.!?])\s")
_MD_LEAD = re.compile(r"^\s*(?:#{1,6}\s+|[-*+>]\s+|\d+[.)]\s+)")
_MD_MARKS = re.compile(r"[*_`]+")


class MemoryFull(ArgusError):
    status_code = 413
    code = "limit_exceeded"


# ------------------------------------------------------------------ helpers
def key_scope(owner_id: uuid.UUID, council_id: uuid.UUID | None, key: str) -> str:
    """The value of ``MemoryItem.key_scope``: unique per (owner, council, key), so the database
    refuses a second note with one key in one scope. Migration 0025 computes the same hash."""
    return hashlib.sha256(f"{owner_id}:{council_id or '-'}:{key}".encode()).hexdigest()


def aware(dt: datetime | None) -> datetime | None:
    """``dt`` as an aware UTC datetime (SQLite hands timestamps back without their zone)."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def is_expired(item: MemoryItem, now: datetime) -> bool:
    expires = aware(item.expires_at)
    return expires is not None and expires <= now


def headline(text: str, limit: int = 240) -> str:
    """A one-line gist of ``text``: its first line without Markdown furniture, followed (when that
    line is a heading) by the first sentence after it, cut to ``limit`` characters."""
    lines = []
    for raw in text.strip().splitlines():
        line = _MD_MARKS.sub("", _MD_LEAD.sub("", raw)).strip()
        if line:
            lines.append((raw.lstrip().startswith("#"), line))
        if len(lines) == 2:
            break
    if not lines:
        return ""
    heading, first = lines[0]
    if heading and len(lines) > 1:
        out = f"{first}: {_first_sentence(lines[1][1])}"
    else:
        out = first if heading else _first_sentence(first)
    out = " ".join(out.split())
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def _first_sentence(line: str) -> str:
    return _SENTENCE_END.split(line, maxsplit=1)[0].strip()


def _index_text(m: MemoryItem) -> str:
    return " ".join([m.key, m.text, *(m.tags or [])])


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# ------------------------------------------------------------------ scoring
@dataclass(frozen=True)
class Scored:
    item: Any
    score: float
    rel: float
    rec: float
    imp: float
    use: float
    tokens: frozenset[str]


def recency(item: Any, now: datetime) -> float:
    half_life = HALF_LIFE_HOURS.get(item.kind or "semantic", HALF_LIFE_HOURS["semantic"])
    if half_life is None:
        return 1.0
    written = aware(item.updated_at) or aware(item.created_at) or now
    age_h = max((now - written).total_seconds() / 3600.0, 0.0)
    return 0.5 ** (age_h / half_life)


def usage(access_count: int | None) -> float:
    return min(math.log1p(max(access_count or 0, 0)) / math.log1p(USE_SATURATION), 1.0)


def score_items(items: Sequence[Any], query_terms: Sequence[str], now: datetime) -> list[Scored]:
    """Score every item that matches the query at or above ``REL_FLOOR``, best first."""
    docs = []
    for i, m in enumerate(items):
        counts, length = term_counts(_index_text(m))
        docs.append(Doc(ref=i, terms=counts, length=length))
    ranked = rank(query_terms, docs, len(docs))
    if not ranked:
        return []
    top = ranked[0][0] or 1.0
    out = []
    for raw, i in ranked:
        rel = raw / top
        if rel < REL_FLOOR:
            continue
        m = items[i]
        rec, imp, use = recency(m, now), min(max(float(m.importance or 0.0), 0.0), 1.0), usage(m.access_count)
        score = W_REL * rel + W_REC * rec + W_IMP * imp + W_USE * use
        out.append(Scored(m, score, rel, rec, imp, use, frozenset(docs[i].terms)))
    # Stable: ties keep BM25 order, which keeps the newer note first.
    out.sort(key=lambda s: -s.score)
    return out


def mmr(candidates: Sequence[Scored], k: int, lam: float = MMR_LAMBDA) -> list[Scored]:
    """Maximal Marginal Relevance (Carbonell and Goldstein, 1998): pick ``k`` candidates, each
    maximising ``lam * score - (1 - lam) * max similarity to those already picked`` (score
    normalised to the best, similarity = Jaccard over token sets). Ties go to the earlier one."""
    if not candidates:
        return []
    best = max(c.score for c in candidates) or 1.0
    pool = list(candidates)
    picked: list[Scored] = []
    while pool and len(picked) < k:
        values = [
            lam * c.score / best - (1 - lam) * max((jaccard(c.tokens, p.tokens) for p in picked), default=0.0)
            for c in pool
        ]
        i = values.index(max(values))
        picked.append(pool.pop(i))
    return picked


def rank_items(
    items: Sequence[Any], query: str, k: int, now: datetime, *, lam: float = MMR_LAMBDA
) -> list[Scored]:
    terms = list(dict.fromkeys(tokenize(query)))
    if not terms:
        return []
    return mmr(score_items(items, terms, now), k, lam)


# ------------------------------------------------------------------ read
def memory_out(m: MemoryItem, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    expires = aware(m.expires_at)
    last = aware(m.last_accessed_at)
    return {
        "id": str(m.id),
        "council_id": str(m.council_id) if m.council_id else None,
        "key": m.key,
        "text": m.text,
        "tags": list(m.tags or []),
        "run_id": str(m.run_id) if m.run_id else None,
        "created_by": m.created_by,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
        "kind": m.kind or "semantic",
        "importance": m.importance if m.importance is not None else DEFAULT_IMPORTANCE,
        "access_count": m.access_count or 0,
        "last_accessed_at": last.isoformat() if last else None,
        "expires_at": expires.isoformat() if expires else None,
        "expired": expires is not None and expires <= now,
        "author_role": m.author_role,
        "superseded_by": str(m.superseded_by) if m.superseded_by else None,
    }


def scope_filter(owner_id: uuid.UUID, council_id: uuid.UUID | None) -> list[Any]:
    cond: list[Any] = [MemoryItem.owner_id == owner_id]
    cond.append(MemoryItem.council_id == council_id if council_id else MemoryItem.council_id.is_(None))
    return cond


async def live_items(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    council_id: uuid.UUID | None,
    now: datetime,
    kinds: Iterable[str] | None = None,
) -> list[MemoryItem]:
    """The scope's recallable notes (not superseded, not expired), newest first."""
    stmt = select(MemoryItem).where(*scope_filter(owner_id, council_id), MemoryItem.superseded_by.is_(None))
    wanted = [k for k in (kinds or ()) if k in MEMORY_KINDS]
    if wanted:
        stmt = stmt.where(MemoryItem.kind.in_(wanted))
    rows = (
        await db.execute(
            stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id).limit(MAX_MEMORY_PER_SCOPE)
        )
    ).scalars()
    # Expiry is compared here, not in SQL: SQLite keeps timestamps as text without their zone.
    return [m for m in rows if not is_expired(m, now)]


async def search_memory(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    council_id: uuid.UUID | None,
    query: str,
    k: int = 5,
    kinds: Iterable[str] | None = None,
    now: datetime | None = None,
    touch: bool = False,
) -> list[tuple[float, MemoryItem]]:
    """Recall up to ``k`` notes for ``query``, best first (scores as in the module docstring). An
    empty query returns the newest notes. ``touch`` counts the recall on each returned note
    (``access_count``, ``last_accessed_at``); the caller commits."""
    now = aware(now) or utcnow()
    k = max(1, min(k, MAX_K))
    rows = await live_items(db, owner_id=owner_id, council_id=council_id, now=now, kinds=kinds)
    if not tokenize(query):
        return [(0.0, m) for m in rows[:k]]
    picked = rank_items(rows, query, k, now)
    if touch and picked:
        await touch_items(db, [s.item.id for s in picked], now)
    return [(round(s.score, 4), s.item) for s in picked]


async def touch_items(db: AsyncSession, ids: Sequence[uuid.UUID], now: datetime) -> None:
    """Count one recall of each note, atomically in SQL so parallel recalls are all counted. The
    write time (``updated_at``) is kept: recency measures when a note was written, not read."""
    await db.execute(
        update(MemoryItem)
        .where(MemoryItem.id.in_(list(ids)))
        .values(
            access_count=MemoryItem.access_count + 1,
            last_accessed_at=now,
            updated_at=MemoryItem.updated_at,
        )
        .execution_options(synchronize_session=False)
    )


# ------------------------------------------------------------------ write
def _clean_tags(tags: Iterable[str]) -> list[str]:
    return sorted({t.strip().lower()[:40] for t in tags if t.strip()})[:20]


async def _count(db: AsyncSession, owner_id: uuid.UUID, council_id: uuid.UUID | None) -> int:
    stmt = select(func.count(MemoryItem.id)).where(*scope_filter(owner_id, council_id))
    return int((await db.execute(stmt)).scalar_one())


async def _free_space(
    db: AsyncSession, owner_id: uuid.UUID, council_id: uuid.UUID | None, now: datetime
) -> int:
    """How many notes the scope holds; when it is full, its expired notes are deleted first."""
    held = await _count(db, owner_id, council_id)
    if held < MAX_MEMORY_PER_SCOPE:
        return held
    rows = await db.execute(
        select(MemoryItem.id, MemoryItem.expires_at).where(
            *scope_filter(owner_id, council_id), MemoryItem.expires_at.is_not(None)
        )
    )
    expired = [i for i, expires in rows.all() if (aware(expires) or now) <= now]
    if not expired:
        return held
    await db.execute(delete(MemoryItem).where(MemoryItem.id.in_(expired)))
    return held - len(expired)


async def _insert_keyed(db: AsyncSession, scope: str, values: dict[str, Any]) -> MemoryItem:
    """Insert a keyed note unless the key is already taken in its scope, then return the scope's
    note with that key: this write's, or the one a concurrent write committed first."""
    dialect = db.get_bind().dialect.name
    if dialect in ("sqlite", "postgresql"):
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            from sqlalchemy.dialects.postgresql import insert
        await db.execute(
            insert(MemoryItem)
            .values(**values, key_scope=scope)
            .on_conflict_do_nothing(index_elements=["key_scope"])
        )
    else:  # pragma: no cover - only SQLite and PostgreSQL are supported
        db.add(MemoryItem(**values, key_scope=scope))
        await db.flush()
    item = (
        await db.execute(
            select(MemoryItem).where(MemoryItem.key_scope == scope).execution_options(populate_existing=True)
        )
    ).scalar_one()
    return item


async def write_memory(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    council_id: uuid.UUID | None,
    text: str,
    key: str = "",
    tags: Sequence[str] = (),
    run_id: uuid.UUID | None = None,
    created_by: str = "",
    kind: str | None = None,
    importance: float | None = None,
    expires_at: datetime | None = None,
    author_role: str | None = None,
    supersedes: uuid.UUID | None = None,
    now: datetime | None = None,
) -> MemoryItem:
    """Insert a note, or update the scope's note with the same non-empty ``key`` (or, without a
    key, the same text). Two concurrent writes of one key update one note: the key is unique in
    its scope in the database. An update keeps the note's kind, importance and expiry unless new
    ones are given. ``supersedes`` marks an older note of the scope as replaced by this one: it is
    kept, but no longer recalled. Caller commits."""
    now = aware(now) or utcnow()
    text = text.strip()
    if not text:
        raise ArgusError("Memory text is required")
    if len(text) > MAX_MEMORY_TEXT:
        raise MemoryFull(f"Memory text exceeds {MAX_MEMORY_TEXT} characters")
    if kind is not None and kind not in MEMORY_KINDS:
        raise ArgusError(f"Memory kind must be one of: {', '.join(MEMORY_KINDS)}")
    if importance is not None and not 0.0 <= importance <= 1.0:
        raise ArgusError("Memory importance must be between 0 and 1")
    key = key.strip()[:120]
    expires_at = aware(expires_at)
    old = None
    if supersedes is not None:
        old = (
            await db.execute(
                select(MemoryItem).where(*scope_filter(owner_id, council_id), MemoryItem.id == supersedes)
            )
        ).scalar_one_or_none()
        if old is None:
            raise NotFound("The memory to supersede was not found in this scope")
    scope = key_scope(owner_id, council_id, key) if key else None
    if scope is not None:
        item = (
            await db.execute(select(MemoryItem).where(MemoryItem.key_scope == scope))
        ).scalar_one_or_none()
    else:
        item = (
            await db.execute(
                select(MemoryItem)
                .where(
                    *scope_filter(owner_id, council_id),
                    MemoryItem.key == "",
                    MemoryItem.text == text,
                    MemoryItem.superseded_by.is_(None),
                )
                .order_by(MemoryItem.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    new = item is None
    if item is None:
        if await _free_space(db, owner_id, council_id, now) >= MAX_MEMORY_PER_SCOPE:
            raise MemoryFull(f"Memory is full ({MAX_MEMORY_PER_SCOPE} items); delete some first")
        values = {
            "id": uuid.uuid4(),
            "owner_id": owner_id,
            "council_id": council_id,
            "key": key,
            "text": text,
        }
        if scope is not None:
            item = await _insert_keyed(db, scope, values)
            new = item.id == values["id"]  # False: a concurrent write took the key first
        else:
            item = MemoryItem(**values)
            db.add(item)
    if new:
        item.created_at = now
        item.kind = kind or "semantic"
        item.importance = DEFAULT_IMPORTANCE if importance is None else float(importance)
        item.expires_at = expires_at
    else:
        item.kind = kind or item.kind or "semantic"
        if importance is not None:
            item.importance = float(importance)
        if expires_at is not None:
            item.expires_at = expires_at
    item.text = text
    item.tags = _clean_tags(tags)
    item.run_id = run_id
    item.created_by = created_by[:120]
    item.author_role = (author_role or "")[:40] or None
    item.superseded_by = None  # rewriting a note makes it current again
    item.updated_at = now
    await db.flush()
    if old is not None and old.id != item.id:
        old.superseded_by = item.id
        await db.flush()
    return item


async def record_episode(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    council_id: uuid.UUID | None,
    run_id: uuid.UUID,
    question: str,
    outcome: str,
    now: datetime | None = None,
) -> MemoryItem | None:
    """Remember one finished run as an episodic note: the question and the outcome's headline.

    Keyed by the run, so recording it twice updates one note. Like Reflexion's bounded memory of
    past trials (Shinn et al., 2023, arXiv:2303.11366), only the newest are kept: the scope holds at
    most ``MAX_EPISODES_PER_SCOPE`` automatic episodes (the oldest go first), and an episode never
    displaces a note someone wrote: with the scope full of those, nothing is recorded. Caller
    commits."""
    now = aware(now) or utcnow()
    gist = headline(outcome) or "no result"
    text = f'Run of {now.date().isoformat()}: asked "{" ".join(question.split())[:300]}". Outcome: {gist}'
    key = f"run:{run_id}"
    known = (
        await db.execute(
            select(MemoryItem.id).where(MemoryItem.key_scope == key_scope(owner_id, council_id, key))
        )
    ).first()
    if known is None:
        # Only automatic episodes are pruned to make room, oldest first.
        episodes = list(
            (
                await db.execute(
                    select(MemoryItem.id)
                    .where(
                        *scope_filter(owner_id, council_id),
                        MemoryItem.kind == "episodic",
                        MemoryItem.created_by == EPISODE_AUTHOR,
                    )
                    .order_by(MemoryItem.updated_at.desc(), MemoryItem.id)
                )
            ).scalars()
        )
        keep = min(MAX_EPISODES_PER_SCOPE - 1, len(episodes))
        after = await _free_space(db, owner_id, council_id, now) - (len(episodes) - keep)
        if after >= MAX_MEMORY_PER_SCOPE:
            keep -= after - MAX_MEMORY_PER_SCOPE + 1
            if keep < 0:
                return None
        doomed = episodes[keep:]
        if doomed:
            await db.execute(delete(MemoryItem).where(MemoryItem.id.in_(doomed)))
    return await write_memory(
        db,
        owner_id=owner_id,
        council_id=council_id,
        text=text[:MAX_MEMORY_TEXT],
        key=key,
        tags=["run"],
        run_id=run_id,
        created_by=EPISODE_AUTHOR,
        kind="episodic",
        importance=EPISODE_IMPORTANCE,
        now=now,
    )
