"""
Consulting Mode Expense API
Handles business expenses for consulting/auto business mode (separate from finance expenses)
"""

from datetime import date, datetime
from typing import Optional, List, Dict, Any
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import (
    ConsultingExpense, ConsultingLedgerTxn, ConsultingAggregate,
    Direction, Collector, Finance
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/expenses", tags=["consulting-expenses"])
logger = logging.getLogger("routes.consulting.expense")


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class ExpenseAddIn(BaseModel):
    finance_id: int
    expense: int
    expense_type: str
    txn_date: date
    collector: str  # "office" | "owner" | "both"
    office_amount: Optional[int] = None
    owner_amount: Optional[int] = None
    note: Optional[str] = None


class ExpenseEditIn(BaseModel):
    expense: int
    expense_type: str
    txn_date: date
    collector: str  # "office" | "owner" | "both"
    office_amount: Optional[int] = None
    owner_amount: Optional[int] = None
    note: Optional[str] = None


class ExpenseOut(BaseModel):
    id: int
    finance_id: int
    expense: int
    expense_type: str
    txn_date: date
    collector: str
    office_amount: int
    owner_amount: int
    note: Optional[str] = None


# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

def _to_collector_enum(s: str) -> Collector:
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector value")


def _validate_expense_split(collector: str, amt: int,
                            office_amount: Optional[int], owner_amount: Optional[int]) -> tuple:
    if collector == "office":
        return int(amt), 0
    if collector == "owner":
        return 0, int(amt)
    # both
    if office_amount is None or owner_amount is None:
        raise HTTPException(status_code=400, detail="Provide office_amount and owner_amount for collector=both")
    o, w = int(office_amount), int(owner_amount)
    if o + w != int(amt):
        raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal expense")
    return o, w


def _record_consulting_expense(
    finance_id: int,
    expense_id: int,
    amount: int,
    txn_date: date,
    note: Optional[str],
    db: Session
) -> int:
    """
    Record a consulting expense in the ledger (money OUT).
    Returns: txn_id
    """
    # Create ledger entry
    txn = ConsultingLedgerTxn(
        finance_id=finance_id,
        txn_date=txn_date,
        direction=Direction.OUT,
        amount=amount,
        source="consulting_expense",
        ref_id=expense_id,
        ref_type="consulting_expense",
        note=note,
    )
    db.add(txn)
    db.flush()

    # Update aggregate (negative delta since money goes OUT)
    ConsultingLedgerService.apply_delta(finance_id, -amount, 'expense', db, f"consulting_expense: {amount}")

    return txn.txn_id


def _revert_consulting_expense(
    finance_id: int,
    expense_id: int,
    amount: int,
    db: Session
) -> None:
    """
    Revert a consulting expense (for edit/delete operations).
    """
    # Delete ledger entries for this expense
    db.query(ConsultingLedgerTxn).filter(
        ConsultingLedgerTxn.finance_id == finance_id,
        ConsultingLedgerTxn.ref_id == expense_id,
        ConsultingLedgerTxn.ref_type == "consulting_expense",
        ConsultingLedgerTxn.source == "consulting_expense"
    ).delete(synchronize_session=False)

    # Revert aggregate (add back the amount that was deducted)
    ConsultingLedgerService.apply_delta(finance_id, amount, 'expense', db, f"revert_consulting_expense: {amount}")

    # Also reduce total_expenses
    aggregate = db.query(ConsultingAggregate).filter(
        ConsultingAggregate.finance_id == finance_id
    ).with_for_update().first()
    if aggregate:
        aggregate.total_expenses -= amount


# ─────────────────────────────────────────────
#                     ADD
# ─────────────────────────────────────────────

@router.post("/add")
def add_expense(payload: ExpenseAddIn, db: Session = Depends(get_db)):
    """Add a new expense for consulting mode"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING EXPENSE: add request finance_id=%s finance_name=%s type=%s amount=%s",
            payload.finance_id, finance_name, payload.expense_type, payload.expense
        )

        amt = int(payload.expense)
        if amt <= 0:
            raise HTTPException(status_code=400, detail="Expense amount must be > 0")

        office_amt, owner_amt = _validate_expense_split(
            payload.collector, amt, payload.office_amount, payload.owner_amount
        )
        collector_enum = _to_collector_enum(payload.collector)

        # Create expense record
        exp = ConsultingExpense(
            finance_id=payload.finance_id,
            expense=amt,
            expense_type=payload.expense_type,
            txn_date=payload.txn_date,
            collector=collector_enum,
            office_amount=office_amt,
            owner_amount=owner_amt,
            note=payload.note,
        )
        db.add(exp)
        db.flush()  # Get the ID

        # Record in ledger and update aggregate
        _record_consulting_expense(
            finance_id=payload.finance_id,
            expense_id=exp.id,
            amount=amt,
            txn_date=payload.txn_date,
            note=payload.expense_type,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Expense added successfully",
            "data": {
                "expense": {
                    "id": exp.id,
                    "finance_id": exp.finance_id,
                    "expense": exp.expense,
                    "expense_type": exp.expense_type,
                    "txn_date": str(exp.txn_date),
                    "collector": payload.collector,
                    "office_amount": office_amt,
                    "owner_amount": owner_amt,
                    "note": exp.note
                }
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error adding consulting expense: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     EDIT
# ─────────────────────────────────────────────

@router.put("/edit")
def edit_expense(
    expense_id: int = Query(...),
    payload: ExpenseEditIn = None,
    db: Session = Depends(get_db)
):
    """Edit an existing consulting expense"""
    try:
        exp = db.get(ConsultingExpense, expense_id)
        if not exp:
            raise HTTPException(status_code=404, detail="Expense not found")

        finance_id = exp.finance_id

        amt = int(payload.expense)
        if amt <= 0:
            raise HTTPException(status_code=400, detail="Expense amount must be > 0")

        office_amt, owner_amt = _validate_expense_split(
            payload.collector, amt, payload.office_amount, payload.owner_amount
        )
        collector_enum = _to_collector_enum(payload.collector)

        # Get old values for reverting
        old_amount = int(exp.expense or 0)

        # Revert the old transaction
        _revert_consulting_expense(
            finance_id=finance_id,
            expense_id=expense_id,
            amount=old_amount,
            db=db
        )

        # Update the record
        exp.expense = amt
        exp.expense_type = payload.expense_type
        exp.txn_date = payload.txn_date
        exp.collector = collector_enum
        exp.office_amount = office_amt
        exp.owner_amount = owner_amt
        exp.note = payload.note

        # Record the new transaction
        _record_consulting_expense(
            finance_id=finance_id,
            expense_id=expense_id,
            amount=amt,
            txn_date=payload.txn_date,
            note=payload.expense_type,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Expense updated successfully",
            "data": {
                "expense": {
                    "id": exp.id,
                    "finance_id": exp.finance_id,
                    "expense": exp.expense,
                    "expense_type": exp.expense_type,
                    "txn_date": str(exp.txn_date),
                    "collector": payload.collector,
                    "office_amount": office_amt,
                    "owner_amount": owner_amt,
                    "note": exp.note
                }
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error editing consulting expense: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                    DELETE
# ─────────────────────────────────────────────

@router.delete("/delete")
def delete_expense(
    expense_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Delete a consulting expense"""
    try:
        exp = db.get(ConsultingExpense, expense_id)
        if not exp:
            raise HTTPException(status_code=404, detail="Expense not found")

        finance_id = exp.finance_id
        old_amount = int(exp.expense or 0)

        # Revert the transaction
        _revert_consulting_expense(
            finance_id=finance_id,
            expense_id=expense_id,
            amount=old_amount,
            db=db
        )

        # Delete the expense record
        db.delete(exp)
        db.commit()

        return {
            "status": 200,
            "message": f"Expense {expense_id} deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error deleting consulting expense: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     VIEW/LIST
# ─────────────────────────────────────────────

@router.get("/view")
def view_expenses(
    finance_id: int = Query(...),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    """List all consulting expenses for a finance with optional date filtering"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING EXPENSE: view request finance_id=%s finance_name=%s",
            finance_id, finance_name
        )

        q = db.query(ConsultingExpense).filter(ConsultingExpense.finance_id == finance_id)

        if date_from:
            q = q.filter(ConsultingExpense.txn_date >= date_from)
        if date_to:
            q = q.filter(ConsultingExpense.txn_date <= date_to)

        q = q.order_by(ConsultingExpense.txn_date.desc(), ConsultingExpense.id.desc())
        items: List[ConsultingExpense] = q.all()

        out = [
            {
                "id": e.id,
                "finance_id": e.finance_id,
                "expense": int(e.expense or 0),
                "expense_type": e.expense_type,
                "txn_date": str(e.txn_date),
                "collector": e.collector.value if e.collector else "office",
                "office_amount": int(e.office_amount or 0),
                "owner_amount": int(e.owner_amount or 0),
                "note": e.note
            }
            for e in items
        ]

        # Calculate totals
        total_exp = sum(int(e.expense or 0) for e in items)
        total_off = sum(int(e.office_amount or 0) for e in items)
        total_own = sum(int(e.owner_amount or 0) for e in items)

        return {
            "status": 200,
            "data": {
                "items": out,
                "summary": {
                    "count": len(items),
                    "total_expense": total_exp,
                    "total_office": total_off,
                    "total_owner": total_own
                }
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error listing consulting expenses: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#              SUGGESTIONS
# ─────────────────────────────────────────────

@router.get("/suggestions")
def get_expense_suggestions(
    finance_id: int = Query(...),
    search: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Get expense type suggestions based on previously entered expense types"""
    try:
        suggestions = (
            db.query(ConsultingExpense.expense_type)
            .filter(
                ConsultingExpense.finance_id == finance_id,
                ConsultingExpense.expense_type.ilike(f"{search}%")
            )
            .distinct()
            .order_by(ConsultingExpense.expense_type)
            .limit(10)
            .all()
        )

        suggestion_list = [suggestion[0] for suggestion in suggestions]

        return {
            "status": 200,
            "data": {
                "suggestions": suggestion_list
            }
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
