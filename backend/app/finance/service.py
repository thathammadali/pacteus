"""Financial Responsibility domain service (integer minor units only)."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import FinancialGoal, FinancialTransaction
from app.permissions.service import record_audit


def record_transaction(
    db: Session,
    *,
    tx_type: str,
    amount_minor: int,
    currency: str = "PKR",
    category: str | None = None,
    description: str = "",
    occurred_at: datetime | None = None,
    operation: str = "record",
    corrected_transaction_id: str | None = None,
    needs_clarification: bool = False,
    provenance: str = "user_report",
    source_message_id: str | None = None,
    actor: str = "user",
) -> FinancialTransaction:
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool):
        raise TypeError("amount_minor must be an integer (never float)")
    if amount_minor < 0:
        raise ValueError("amount_minor cannot be negative")

    if operation == "correct" and corrected_transaction_id:
        old_tx = (
            db.query(FinancialTransaction)
            .filter(FinancialTransaction.id == corrected_transaction_id)
            .first()
        )
        if old_tx is not None:
            old_tx.is_superseded = True

    tx = FinancialTransaction(
        tx_type=tx_type,
        operation=operation,
        amount_minor=amount_minor,
        currency=currency,
        category=category,
        description=description,
        occurred_at=occurred_at or utc_now(),
        corrected_transaction_id=corrected_transaction_id,
        needs_clarification=needs_clarification,
        provenance=provenance,
        source_message_id=source_message_id,
    )
    db.add(tx)
    db.flush()
    record_audit(
        db,
        "finance.transaction_recorded",
        actor=actor,
        target=tx.id,
        allowed=True,
        details={"tx_type": tx_type, "amount_minor": amount_minor, "currency": currency, "operation": operation},
    )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="finance.transaction_reported",
            source=actor,
            subject_id=tx.id,
            payload={"tx_type": tx_type, "amount_minor": amount_minor, "currency": currency},
        ),
    )
    return tx


def list_transactions(db: Session, include_superseded: bool = False) -> list[FinancialTransaction]:
    q = db.query(FinancialTransaction)
    if not include_superseded:
        q = q.filter(FinancialTransaction.is_superseded.is_(False))
    return q.order_by(FinancialTransaction.occurred_at.desc()).all()


def get_weekly_review(db: Session, days: int = 7) -> dict[str, Any]:
    now = utc_now()
    cutoff = now - timedelta(days=days)
    rows = (
        db.query(FinancialTransaction)
        .filter(FinancialTransaction.is_superseded.is_(False))
        .order_by(FinancialTransaction.occurred_at.desc())
        .all()
    )

    by_currency: dict[str, dict[str, int]] = defaultdict(
        lambda: {"income_minor": 0, "expense_minor": 0, "net_minor": 0}
    )
    by_category: dict[str, int] = defaultdict(int)
    unclear_count = 0
    window_txs: list[FinancialTransaction] = []

    for tx in rows:
        occ = ensure_utc(tx.occurred_at) or now
        if occ < cutoff:
            continue
        window_txs.append(tx)
        if tx.tx_type == "unclear" or tx.needs_clarification:
            unclear_count += 1
            continue
        if tx.tx_type == "income":
            by_currency[tx.currency]["income_minor"] += tx.amount_minor
            by_currency[tx.currency]["net_minor"] += tx.amount_minor
        elif tx.tx_type == "expense":
            by_currency[tx.currency]["expense_minor"] += tx.amount_minor
            by_currency[tx.currency]["net_minor"] -= tx.amount_minor
            by_category[tx.category or "uncategorized"] += tx.amount_minor

    return {
        "window_days": days,
        "transaction_count": len(window_txs),
        "pending_clarification_count": unclear_count,
        "totals_by_currency": dict(by_currency),
        "expenses_by_category_minor": dict(by_category),
        "transactions": window_txs,
    }


def create_financial_goal(
    db: Session,
    *,
    title: str,
    target_amount_minor: int,
    currency: str = "PKR",
    target_date: datetime | None = None,
) -> FinancialGoal:
    fg = FinancialGoal(
        title=title,
        target_amount_minor=target_amount_minor,
        currency=currency,
        target_date=target_date,
    )
    db.add(fg)
    db.flush()
    return fg


def list_financial_goals(db: Session) -> list[FinancialGoal]:
    return db.query(FinancialGoal).order_by(FinancialGoal.created_at.desc()).all()
