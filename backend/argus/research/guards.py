"""What makes the Lab's record unchangeable: a frozen protocol, its deviations and the anchors.

Postgres refuses the change itself (triggers, also in migration 0030). The same rule in code covers
SQLite and gives a readable error everywhere; it sees ORM writes and ``session.execute`` of update and
delete statements, not raw SQL text.

Erasing a whole account is the one way out, because a person's right to erasure outranks the record:
``allow_account_erasure`` opens it for one transaction. The anchors outside this database remain.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import DDL, Connection, and_, event, exists, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session, object_session

from argus.core.errors import Conflict
from argus.research.tables import LabAnchor, LabDeviation, LabProtocol, LabStudy

ERASURE = "argus.lab_erase"  # a setting local to one transaction; "account" opens deletes

# Kept word for word in migration 0030 (tests/research/test_lab_tables.py compares them).
FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION argus_lab_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('argus.lab_erase', true) = 'account' THEN
    RETURN OLD;
  END IF;
  IF TG_TABLE_NAME = 'lab_protocols' THEN
    IF OLD.frozen_at IS NULL THEN
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'a frozen protocol cannot be changed or deleted; record a deviation'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END $$
"""
DROP_FUNCTION_SQL = "DROP FUNCTION IF EXISTS argus_lab_immutable()"
GUARDED_TABLES = ("lab_protocols", "lab_deviations", "lab_anchors")


def trigger_sql(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION argus_lab_immutable()"
    )


def _postgres(sql: str) -> Any:
    return DDL(sql.replace("%", "%%")).execute_if(dialect="postgresql")


for _model in (LabProtocol, LabDeviation, LabAnchor):
    event.listen(_model.__table__, "after_create", _postgres(FUNCTION_SQL))
    event.listen(_model.__table__, "after_create", _postgres(trigger_sql(_model.__tablename__)))


class RecordLocked(Conflict):
    code = "lab_record_locked"


FROZEN = "This protocol is frozen. Record a deviation, or continue in a new version"
STUDY_LOCKED = "This study has a frozen protocol or an outside anchor, so its record is kept"


async def allow_account_erasure(s: AsyncSession) -> None:
    """Let the rest of this transaction delete locked rows (account erasure only)."""
    if s.get_bind().dialect.name == "postgresql":
        await s.execute(text("SELECT set_config(:name, 'account', true)"), {"name": ERASURE})


# ---------------------------------------------------------------- the same rule in code
def _study_locked() -> Any:
    """Whether the LabStudy row at hand has something that may not go."""
    return or_(
        exists().where(LabProtocol.study_id == LabStudy.id, LabProtocol.frozen_at.is_not(None)),
        exists().where(LabAnchor.study_id == LabStudy.id),
    )


def _was_frozen(conn: Connection, protocol: LabProtocol) -> bool:
    """As stored, not as the object now says: the freeze itself is allowed, undoing it is not."""
    q = select(LabProtocol.frozen_at).where(LabProtocol.id == protocol.id)
    return conn.execute(q).scalar() is not None


@event.listens_for(LabProtocol, "before_update")
def _protocol_update(_mapper: Any, conn: Connection, target: LabProtocol) -> None:
    session = object_session(target)
    if (session is None or session.is_modified(target)) and _was_frozen(conn, target):
        raise RecordLocked(FROZEN)


@event.listens_for(LabProtocol, "before_delete")
def _protocol_delete(_mapper: Any, conn: Connection, target: LabProtocol) -> None:
    if _was_frozen(conn, target):
        raise RecordLocked(FROZEN)


@event.listens_for(LabStudy, "before_delete")
def _study_delete(_mapper: Any, conn: Connection, target: LabStudy) -> None:
    if conn.execute(select(LabStudy.id).where(LabStudy.id == target.id, _study_locked())).first():
        raise RecordLocked(STUDY_LOCKED)


def _append_only(_mapper: Any, _conn: Connection, target: Any) -> None:
    session = object_session(target)
    if session is None or target in session.deleted or session.is_modified(target):
        raise RecordLocked(f"{target.__tablename__} is append-only")


for _model in (LabDeviation, LabAnchor):
    event.listen(_model, "before_update", _append_only)
    event.listen(_model, "before_delete", _append_only)


@event.listens_for(Session, "do_orm_execute")
def _bulk(state: ORMExecuteState) -> None:
    """``update()`` and ``delete()`` statements, which skip the events above."""
    stmt: Any = state.statement
    if not (getattr(stmt, "is_update", False) or getattr(stmt, "is_delete", False)):
        return
    table = getattr(stmt.table, "name", "")
    if table not in (*GUARDED_TABLES, "lab_studies") or (table == "lab_studies" and stmt.is_update):
        return
    # One lookup of the rows the statement would touch, before it touches them.
    column, locked, message = {
        "lab_protocols": (LabProtocol.id, LabProtocol.frozen_at.is_not(None), FROZEN),
        "lab_studies": (LabStudy.id, _study_locked(), STUDY_LOCKED),
        "lab_deviations": (LabDeviation.id, None, f"{table} is append-only"),
        "lab_anchors": (LabAnchor.id, None, f"{table} is append-only"),
    }[table]
    parts = [c for c in (stmt.whereclause, locked) if c is not None]
    q = select(column).limit(1)
    values: Any = state.parameters
    if isinstance(values, list):  # one row per entry, named by primary key: any locked row refuses
        parts, values = [c for c in (locked,) if c is not None], None
    q = q.where(and_(*parts)) if parts else q
    if state.session.connection().execute(q, values or {}).first():
        raise RecordLocked(message)
