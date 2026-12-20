"""Undo for anything the assistant changed by itself.

The assistant saves tasks, memories, goals, core evidence… at once ("Do it, show Undo"). To make every one of those reversible
without writing an inverse for each of ~30 commands, the change is *recorded* while it runs: rows the command created, the old
values of rows it changed, and full copies of rows it deleted. Undo puts those back. Audit rows, domain events, telemetry and the
proposal itself are kept: undoing an action does not erase the record that it happened.
"""
from __future__ import annotations

import contextlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterator

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.infrastructure.db import Base

# Never removed or rewound by an undo: they are history, not the change itself.
_KEEP = {"action_audits", "domain_events", "runtime_telemetry", "command_proposals", "messages", "conversations"}
_SKIP_COLUMNS = {"embedding"}  # vectors are rebuilt; storing 768 floats per row in the undo log is waste


def _enc(v: Any) -> Any:
    if isinstance(v, datetime):
        return {"__dt__": v.isoformat()}
    if isinstance(v, date):
        return {"__d__": v.isoformat()}
    if isinstance(v, Decimal):
        return {"__dec__": str(v)}
    if isinstance(v, (list, tuple)):
        return [_enc(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _enc(x) for k, x in v.items()}
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


def _dec(v: Any) -> Any:
    if isinstance(v, dict):
        if set(v) == {"__dt__"}:
            return datetime.fromisoformat(v["__dt__"])
        if set(v) == {"__d__"}:
            return date.fromisoformat(v["__d__"])
        if set(v) == {"__dec__"}:
            return Decimal(v["__dec__"])
        return {k: _dec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_dec(x) for x in v]
    return v


def _table(obj: Any) -> str | None:
    t = getattr(obj, "__table__", None)
    return None if t is None else str(t.name)


def _pk(obj: Any) -> dict[str, Any]:
    st = inspect(obj)
    return {c.key: _enc(getattr(obj, c.key)) for c in st.mapper.primary_key}


def _columns(obj: Any) -> list[str]:
    return [a.key for a in inspect(obj).mapper.column_attrs if a.key not in _SKIP_COLUMNS]


class ChangeLog:
    """What one assistant action changed. `as_json()` is stored with the proposal; `undo()` reverses it."""

    def __init__(self) -> None:
        self._created: list[Any] = []
        self._created_ids: set[int] = set()
        self.updated: dict[tuple[str, str], dict[str, Any]] = {}  # (table, pk json) -> {"pk":…, "old": {col: value}}
        self.deleted: list[dict[str, Any]] = []

    # --- recording -------------------------------------------------------------------------------------------------
    def _before_flush(self, session: Session, _ctx: Any, _inst: Any) -> None:
        for obj in list(session.new):
            t = _table(obj)
            if t and t not in _KEEP and id(obj) not in self._created_ids:
                self._created_ids.add(id(obj))
                self._created.append(obj)
        for obj in list(session.dirty):
            t = _table(obj)
            if not t or t in _KEEP or id(obj) in self._created_ids or not session.is_modified(obj, include_collections=False):
                continue
            st = inspect(obj)
            key = (t, repr(sorted(_pk(obj).items())))
            entry = self.updated.setdefault(key, {"table": t, "pk": _pk(obj), "old": {}})
            for col in _columns(obj):
                hist = st.attrs[col].history
                if hist.has_changes() and col not in entry["old"]:
                    entry["old"][col] = _enc(hist.deleted[0] if hist.deleted else None)
        for obj in list(session.deleted):
            t = _table(obj)
            if t and t not in _KEEP and id(obj) not in self._created_ids:
                self.deleted.append({"table": t, "row": {c: _enc(getattr(obj, c)) for c in _columns(obj)}})

    def as_json(self) -> dict[str, Any]:
        created = []
        for obj in self._created:
            st = inspect(obj)
            if st.persistent or st.detached:  # really inserted (not expunged before flush)
                created.append({"table": _table(obj), "pk": _pk(obj)})
        return {
            "created": created,
            "updated": [e for e in self.updated.values() if e["old"]],
            "deleted": self.deleted,
        }

    @property
    def empty(self) -> bool:
        j = self.as_json()
        return not (j["created"] or j["updated"] or j["deleted"])


@contextlib.contextmanager
def record_changes(db: Session) -> Iterator[ChangeLog]:
    log = ChangeLog()
    event.listen(db, "before_flush", log._before_flush)
    try:
        yield log
        db.flush()  # make sure the last changes went through the listener
    finally:
        event.remove(db, "before_flush", log._before_flush)


def _model_for(table: str) -> Any:
    for m in Base.registry.mappers:
        cls = m.class_
        if getattr(cls, "__tablename__", None) == table:
            return cls
    raise LookupError(table)


def undo(db: Session, log: dict[str, Any]) -> dict[str, int]:
    """Reverse a recorded change. Rows edited since are rewound to their values before the assistant's action."""
    counts = {"removed": 0, "restored": 0, "recreated": 0}
    for e in reversed(log.get("updated") or []):
        cls = _model_for(e["table"])
        obj = db.get(cls, {k: _dec(v) for k, v in e["pk"].items()})
        if obj is None:
            continue
        for col, val in e["old"].items():
            setattr(obj, col, _dec(val))
        counts["restored"] += 1
    db.flush()
    for e in reversed(log.get("created") or []):
        cls = _model_for(e["table"])
        obj = db.get(cls, {k: _dec(v) for k, v in e["pk"].items()})
        if obj is not None:
            db.delete(obj)
            counts["removed"] += 1
            db.flush()
    for e in log.get("deleted") or []:
        cls = _model_for(e["table"])
        db.add(cls(**{k: _dec(v) for k, v in e["row"].items()}))
        counts["recreated"] += 1
    db.flush()
    return counts
