"""
Consulting Mode Deposit API
Handles deposits for consulting/auto business mode (separate from finance deposits)
"""

from datetime import date, datetime
from typing import Optional, List, Dict, Any
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func, extract

from database import get_db
from models import (
    ConsultingDeposit, ConsultingDepositInterest, ConsultingDepositStatus,
    ConsultingLedgerTxn, ConsultingAggregate,
    Direction, PayMode, Finance
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/deposits", tags=["consulting-deposits"])
logger = logging.getLogger("routes.consulting.deposit")


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class DepositAddIn(BaseModel):
    finance_id: int
    dp_name: str
    kind: str  # 'get' | 'give'
    amount: int
    interest_amount: Optional[int] = 0
    start_date: date
    frequency: str  # 'monthly' | 'yearly'
    pay_mode: Optional[str] = None
    note: Optional[str] = None


class DepositEditIn(BaseModel):
    dp_name: str
    amount: int
    interest_amount: Optional[int] = 0
    frequency: str
    start_date: date


class InterestAddIn(BaseModel):
    amount: int
    txn_date: date
    pay_mode: Optional[str] = None
    note: Optional[str] = None


class InterestEditIn(BaseModel):
    amount: int
    txn_date: date
    pay_mode: Optional[str] = None
    note: Optional[str] = None


# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode value")


def _record_deposit_in_ledger(
    finance_id: int,
    deposit_id: int,
    amount: int,
    txn_date: date,
    kind: str,
    note: Optional[str],
    db: Session
) -> int:
    """
    Record a consulting deposit in the ledger.
    kind='get': money received (IN), kind='give': money given (OUT)
    Returns: txn_id
    """
    direction = Direction.IN if kind == 'get' else Direction.OUT
    delta = amount if kind == 'get' else -amount

    txn = ConsultingLedgerTxn(
        finance_id=finance_id,
        txn_date=txn_date,
        direction=direction,
        amount=amount,
        source="consulting_deposit",
        ref_id=deposit_id,
        ref_type="consulting_deposit",
        note=note,
    )
    db.add(txn)
    db.flush()

    # Update aggregate
    ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit', db, f"consulting_deposit: {amount}")

    return txn.txn_id


def _revert_deposit_in_ledger(
    finance_id: int,
    deposit_id: int,
    amount: int,
    kind: str,
    db: Session
) -> None:
    """
    Revert a consulting deposit (for edit/delete operations).
    """
    # Delete ledger entries
    db.query(ConsultingLedgerTxn).filter(
        ConsultingLedgerTxn.finance_id == finance_id,
        ConsultingLedgerTxn.ref_id == deposit_id,
        ConsultingLedgerTxn.ref_type == "consulting_deposit",
        ConsultingLedgerTxn.source == "consulting_deposit"
    ).delete(synchronize_session=False)

    # Revert aggregate (opposite of original)
    delta = -amount if kind == 'get' else amount
    ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit', db, f"revert_consulting_deposit: {amount}")


def _record_interest_in_ledger(
    finance_id: int,
    interest_id: int,
    deposit_kind: str,
    amount: int,
    txn_date: date,
    note: Optional[str],
    db: Session
) -> int:
    """
    Record interest payment in ledger.
    For 'give' deposits: interest received (IN)
    For 'get' deposits: interest paid (OUT)
    """
    direction = Direction.IN if deposit_kind == 'give' else Direction.OUT
    delta = amount if deposit_kind == 'give' else -amount

    txn = ConsultingLedgerTxn(
        finance_id=finance_id,
        txn_date=txn_date,
        direction=direction,
        amount=amount,
        source="consulting_deposit_interest",
        ref_id=interest_id,
        ref_type="consulting_deposit_interest",
        note=note,
    )
    db.add(txn)
    db.flush()

    ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit_interest', db, f"deposit_interest: {amount}")

    return txn.txn_id


def _revert_interest_in_ledger(
    finance_id: int,
    interest_id: int,
    deposit_kind: str,
    amount: int,
    db: Session
) -> None:
    """
    Revert interest payment (for edit/delete).
    """
    db.query(ConsultingLedgerTxn).filter(
        ConsultingLedgerTxn.finance_id == finance_id,
        ConsultingLedgerTxn.ref_id == interest_id,
        ConsultingLedgerTxn.ref_type == "consulting_deposit_interest",
        ConsultingLedgerTxn.source == "consulting_deposit_interest"
    ).delete(synchronize_session=False)

    # Revert aggregate (opposite of original)
    delta = -amount if deposit_kind == 'give' else amount
    ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit_interest', db, f"revert_deposit_interest: {amount}")


def _revert_close_in_ledger(
    finance_id: int,
    deposit_id: int,
    amount: int,
    kind: str,
    db: Session
) -> None:
    """
    Remove the closing ledger entry and revert aggregates (used when deleting a closed deposit).
    """
    db.query(ConsultingLedgerTxn).filter(
        ConsultingLedgerTxn.finance_id == finance_id,
        ConsultingLedgerTxn.ref_id == deposit_id,
        ConsultingLedgerTxn.ref_type == "consulting_deposit_closed",
        ConsultingLedgerTxn.source == "consulting_deposit_closed"
    ).delete(synchronize_session=False)

    # Opposite of what close_deposit applied
    delta = amount if kind == 'get' else -amount
    ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit_closed', db, f"revert_consulting_deposit_closed: {amount}")


# ─────────────────────────────────────────────
#                     ADD
# ─────────────────────────────────────────────

@router.post("/add")
def add_deposit(payload: DepositAddIn, db: Session = Depends(get_db)):
    """Add a new deposit for consulting mode"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING DEPOSIT: add request finance_id=%s finance_name=%s kind=%s amount=%s",
            payload.finance_id, finance_name, payload.kind, payload.amount
        )

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")
        if payload.kind not in ("get", "give"):
            raise HTTPException(status_code=400, detail="Invalid kind")
        if payload.frequency not in ("monthly", "yearly"):
            raise HTTPException(status_code=400, detail="Invalid frequency")

        # Create deposit record
        dep = ConsultingDeposit(
            finance_id=payload.finance_id,
            dp_name=payload.dp_name.strip(),
            kind=payload.kind,
            amount=int(payload.amount),
            interest_amount=int(payload.interest_amount or 0),
            start_date=payload.start_date,
            frequency=payload.frequency,
            status=ConsultingDepositStatus.active,
            note=payload.note,
        )
        db.add(dep)
        db.flush()

        # Record in ledger
        _record_deposit_in_ledger(
            finance_id=payload.finance_id,
            deposit_id=dep.id,
            amount=int(payload.amount),
            txn_date=payload.start_date,
            kind=payload.kind,
            note=payload.dp_name,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Deposit added successfully",
            "data": {
                "id": dep.id,
                "dp_name": dep.dp_name,
                "kind": dep.kind,
                "amount": dep.amount
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error adding consulting deposit: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     EDIT
# ─────────────────────────────────────────────

@router.put("/edit/{deposit_id}")
def edit_deposit(
    deposit_id: int,
    payload: DepositEditIn,
    db: Session = Depends(get_db)
):
    """Edit an existing consulting deposit"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        finance_id = dep.finance_id

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")
        if payload.frequency not in ("monthly", "yearly"):
            raise HTTPException(status_code=400, detail="Invalid frequency")

        # Get old values
        old_amount = int(dep.amount or 0)
        old_kind = dep.kind

        # Revert old transaction
        _revert_deposit_in_ledger(
            finance_id=finance_id,
            deposit_id=deposit_id,
            amount=old_amount,
            kind=old_kind,
            db=db
        )

        # Update the record
        dep.dp_name = payload.dp_name.strip()
        dep.amount = int(payload.amount)
        dep.interest_amount = int(payload.interest_amount or 0)
        dep.frequency = payload.frequency
        dep.start_date = payload.start_date

        # Record new transaction
        _record_deposit_in_ledger(
            finance_id=finance_id,
            deposit_id=deposit_id,
            amount=int(payload.amount),
            txn_date=payload.start_date,
            kind=dep.kind,  # Keep original kind
            note=payload.dp_name,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Deposit updated successfully",
            "data": {
                "id": dep.id,
                "dp_name": dep.dp_name,
                "amount": dep.amount
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error editing consulting deposit: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                    DELETE
# ─────────────────────────────────────────────

@router.delete("/delete")
def delete_deposit(
    deposit_id: int = Query(...),
    finance_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Delete a consulting deposit"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")
        if int(dep.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        old_amount = int(dep.amount or 0)
        old_kind = dep.kind

        # Get all interest entries before deleting
        interests = (
            db.query(ConsultingDepositInterest)
            .filter(ConsultingDepositInterest.deposit_id == deposit_id)
            .all()
        )

        # Revert all interest effects
        for interest in interests:
            _revert_interest_in_ledger(
                finance_id=finance_id,
                interest_id=interest.id,
                deposit_kind=old_kind,
                amount=int(interest.amount or 0),
                db=db
            )

        # Revert closure transaction if deposit was closed
        if dep.status == ConsultingDepositStatus.closed:
            _revert_close_in_ledger(
                finance_id=finance_id,
                deposit_id=deposit_id,
                amount=old_amount,
                kind=old_kind,
                db=db
            )

        # Revert deposit principal
        _revert_deposit_in_ledger(
            finance_id=finance_id,
            deposit_id=deposit_id,
            amount=old_amount,
            kind=old_kind,
            db=db
        )

        # Delete interests and deposit
        db.query(ConsultingDepositInterest).filter(
            ConsultingDepositInterest.deposit_id == deposit_id
        ).delete(synchronize_session=False)
        db.delete(dep)

        db.commit()

        return {
            "status": 200,
            "message": f"Deposit {deposit_id} deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error deleting consulting deposit: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     LIST
# ─────────────────────────────────────────────

@router.get("/list")
def list_deposits(
    finance_id: int = Query(...),
    q: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """List all consulting deposits for a finance"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING DEPOSIT: list request finance_id=%s finance_name=%s",
            finance_id, finance_name
        )

        query = db.query(ConsultingDeposit).filter(ConsultingDeposit.finance_id == finance_id)
        if q:
            query = query.filter(ConsultingDeposit.dp_name.ilike(f"%{q}%"))
        if status in ("active", "closed"):
            query = query.filter(ConsultingDeposit.status == ConsultingDepositStatus(status))

        items = query.order_by(ConsultingDeposit.start_date.desc(), ConsultingDeposit.id.desc()).all()

        out = [
            {
                "id": d.id,
                "finance_id": d.finance_id,
                "dp_name": d.dp_name,
                "kind": d.kind,
                "amount": int(d.amount or 0),
                "interest_amount": int(d.interest_amount or 0),
                "start_date": str(d.start_date),
                "frequency": d.frequency,
                "status": d.status.value,
                "note": d.note,
            }
            for d in items
        ]

        return {
            "status": 200,
            "data": {
                "items": out,
                "count": len(out)
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error listing consulting deposits: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                  DETAILS
# ─────────────────────────────────────────────

@router.get("/details/{deposit_id}")
def deposit_details(
    deposit_id: int,
    db: Session = Depends(get_db)
):
    """Get deposit details including interest history"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        interests = (
            db.query(ConsultingDepositInterest)
            .filter(ConsultingDepositInterest.deposit_id == deposit_id)
            .order_by(ConsultingDepositInterest.txn_date.desc(), ConsultingDepositInterest.id.desc())
            .all()
        )

        return {
            "status": 200,
            "data": {
                "deposit": {
                    "id": dep.id,
                    "finance_id": dep.finance_id,
                    "dp_name": dep.dp_name,
                    "kind": dep.kind,
                    "amount": int(dep.amount or 0),
                    "interest_amount": int(dep.interest_amount or 0),
                    "start_date": str(dep.start_date),
                    "frequency": dep.frequency,
                    "status": dep.status.value,
                    "last_interest_date": str(dep.last_interest_date) if dep.last_interest_date else None,
                },
                "interests": [
                    {
                        "id": i.id,
                        "amount": int(i.amount or 0),
                        "txn_date": str(i.txn_date),
                        "note": i.note,
                    }
                    for i in interests
                ],
            },
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error getting consulting deposit details: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                  INTEREST
# ─────────────────────────────────────────────

@router.post("/{deposit_id}/interest/add")
def add_interest(
    deposit_id: int,
    payload: InterestAddIn,
    db: Session = Depends(get_db)
):
    """Add interest payment for a consulting deposit"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        pm = _to_paymode_enum(payload.pay_mode)

        interest = ConsultingDepositInterest(
            deposit_id=deposit_id,
            finance_id=int(dep.finance_id),
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            pay_mode=pm,
            note=payload.note,
        )
        db.add(interest)
        db.flush()

        # Record in ledger
        _record_interest_in_ledger(
            finance_id=dep.finance_id,
            interest_id=interest.id,
            deposit_kind=dep.kind,
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            note=dep.dp_name,
            db=db
        )

        # Update last interest date
        dep.last_interest_date = payload.txn_date

        db.commit()

        return {
            "status": 200,
            "message": "Interest added successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error adding consulting deposit interest: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.put("/{deposit_id}/interest/edit/{interest_id}")
def edit_interest(
    deposit_id: int,
    interest_id: int,
    payload: InterestEditIn,
    db: Session = Depends(get_db)
):
    """Edit interest payment"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        interest = db.get(ConsultingDepositInterest, interest_id)
        if not interest or interest.deposit_id != deposit_id:
            raise HTTPException(status_code=404, detail="Interest not found")

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        # Revert old
        _revert_interest_in_ledger(
            finance_id=dep.finance_id,
            interest_id=interest_id,
            deposit_kind=dep.kind,
            amount=int(interest.amount or 0),
            db=db
        )

        # Update record
        interest.amount = int(payload.amount)
        interest.txn_date = payload.txn_date
        interest.pay_mode = _to_paymode_enum(payload.pay_mode)
        interest.note = payload.note

        # Record new
        _record_interest_in_ledger(
            finance_id=dep.finance_id,
            interest_id=interest_id,
            deposit_kind=dep.kind,
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            note=dep.dp_name,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Interest updated successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error editing consulting deposit interest: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.delete("/{deposit_id}/interest/delete")
def delete_interest(
    deposit_id: int,
    interest_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Delete interest payment"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        interest = db.get(ConsultingDepositInterest, interest_id)
        if not interest or interest.deposit_id != deposit_id:
            raise HTTPException(status_code=404, detail="Interest not found")

        # Revert ledger
        _revert_interest_in_ledger(
            finance_id=dep.finance_id,
            interest_id=interest_id,
            deposit_kind=dep.kind,
            amount=int(interest.amount or 0),
            db=db
        )

        db.delete(interest)
        db.commit()

        return {
            "status": 200,
            "message": "Interest deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error deleting consulting deposit interest: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                  CLOSE
# ─────────────────────────────────────────────

@router.post("/{deposit_id}/close")
def close_deposit(
    deposit_id: int,
    db: Session = Depends(get_db)
):
    """Close a consulting deposit"""
    try:
        dep = db.get(ConsultingDeposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        if dep.status == ConsultingDepositStatus.closed:
            raise HTTPException(status_code=400, detail="Deposit already closed")

        finance_id = int(dep.finance_id)
        amount = int(dep.amount or 0)
        today = date.today()

        # For 'get' deposits: we received money, now we return it (OUT)
        # For 'give' deposits: we gave money, now we get it back (IN)
        direction = Direction.OUT if dep.kind == 'get' else Direction.IN
        delta = -amount if dep.kind == 'get' else amount

        # Create ledger transaction for closure
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=today,
            direction=direction,
            amount=amount,
            source="consulting_deposit_closed",
            ref_id=deposit_id,
            ref_type="consulting_deposit_closed",
            note=f"Closed: {dep.dp_name}",
        )
        db.add(txn)

        ConsultingLedgerService.apply_delta(finance_id, delta, 'deposit_closed', db, f"deposit_closed: {amount}")

        # Update status
        dep.status = ConsultingDepositStatus.closed

        db.commit()

        return {
            "status": 200,
            "message": "Deposit closed successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error closing consulting deposit: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                 UPCOMING
# ─────────────────────────────────────────────

@router.get("/upcoming")
def upcoming_deposits(
    finance_id: int = Query(...),
    limit: int = Query(6, le=100),
    db: Session = Depends(get_db)
):
    """
    Get upcoming interest commitments for consulting deposits.
    Shows deposits that need interest payments based on their frequency.
    """
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING DEPOSIT: upcoming request finance_id=%s finance_name=%s limit=%s",
            finance_id, finance_name, limit
        )

        from dateutil.relativedelta import relativedelta

        today = date.today()

        # Get all active deposits with interest_amount > 0
        deposits = db.query(ConsultingDeposit).filter(
            ConsultingDeposit.finance_id == finance_id,
            ConsultingDeposit.status == ConsultingDepositStatus.active,
            ConsultingDeposit.interest_amount > 0
        ).all()

        upcoming_items = []

        for dep in deposits:
            # Calculate next due date based on start_date and frequency
            start = dep.start_date
            last_interest = dep.last_interest_date or start

            if dep.frequency == "monthly":
                # Next due is the next month from last interest date
                next_due = last_interest + relativedelta(months=1)
                # Make sure day matches start_date day if possible
                try:
                    next_due = next_due.replace(day=start.day)
                except ValueError:
                    # Handle months with fewer days
                    pass
            elif dep.frequency == "yearly":
                next_due = last_interest + relativedelta(years=1)
                try:
                    next_due = next_due.replace(month=start.month, day=start.day)
                except ValueError:
                    pass
            else:
                next_due = last_interest + relativedelta(months=1)

            # If next_due is in the past, calculate the actual next due
            while next_due < today:
                if dep.frequency == "monthly":
                    next_due = next_due + relativedelta(months=1)
                else:
                    next_due = next_due + relativedelta(years=1)

            upcoming_items.append({
                "id": dep.id,
                "dp_name": dep.dp_name,
                "kind": dep.kind,
                "amount": int(dep.amount or 0),
                "interest_amount": int(dep.interest_amount or 0),
                "frequency": dep.frequency,
                "next_due_date": str(next_due),
                "start_date": str(dep.start_date),
                "last_interest_date": str(dep.last_interest_date) if dep.last_interest_date else None,
            })

        # Sort by next_due_date
        upcoming_items.sort(key=lambda x: x["next_due_date"])

        # Limit results
        upcoming_items = upcoming_items[:limit]

        return {
            "status": 200,
            "data": {
                "items": upcoming_items,
                "count": len(upcoming_items)
            }
        }
    except Exception as exc:
        logger.error(f"Error getting upcoming consulting deposits: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                  SUMMARY
# ─────────────────────────────────────────────

@router.get("/summary")
def deposit_summary(
    finance_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Get deposit summary statistics"""
    try:
        current_date = date.today()
        current_month = current_date.month
        current_year = current_date.year

        # Total deposits by kind
        total_received = db.query(func.sum(ConsultingDeposit.amount)).filter(
            ConsultingDeposit.finance_id == finance_id,
            ConsultingDeposit.status == ConsultingDepositStatus.active,
            ConsultingDeposit.kind == 'get'
        ).scalar() or 0

        total_given = db.query(func.sum(ConsultingDeposit.amount)).filter(
            ConsultingDeposit.finance_id == finance_id,
            ConsultingDeposit.status == ConsultingDepositStatus.active,
            ConsultingDeposit.kind == 'give'
        ).scalar() or 0

        # Total interest paid this month
        interest_this_month = db.query(func.sum(ConsultingDepositInterest.amount)).join(
            ConsultingDeposit, ConsultingDepositInterest.deposit_id == ConsultingDeposit.id
        ).filter(
            ConsultingDeposit.finance_id == finance_id,
            extract('month', ConsultingDepositInterest.txn_date) == current_month,
            extract('year', ConsultingDepositInterest.txn_date) == current_year
        ).scalar() or 0

        # Total interest paid overall
        total_interest = db.query(func.sum(ConsultingDepositInterest.amount)).join(
            ConsultingDeposit, ConsultingDepositInterest.deposit_id == ConsultingDeposit.id
        ).filter(
            ConsultingDeposit.finance_id == finance_id
        ).scalar() or 0

        # Calculate this month interest due (sum of interest_amount for active deposits due this month)
        from dateutil.relativedelta import relativedelta
        today = date.today()

        # Get active deposits with interest
        active_deposits = db.query(ConsultingDeposit).filter(
            ConsultingDeposit.finance_id == finance_id,
            ConsultingDeposit.status == ConsultingDepositStatus.active,
            ConsultingDeposit.interest_amount > 0
        ).all()

        this_month_due = 0
        for dep in active_deposits:
            start = dep.start_date
            last_interest = dep.last_interest_date or start

            # Calculate next due date
            if dep.frequency == "monthly":
                next_due = last_interest + relativedelta(months=1)
                try:
                    next_due = next_due.replace(day=start.day)
                except ValueError:
                    pass
            else:  # yearly
                next_due = last_interest + relativedelta(years=1)
                try:
                    next_due = next_due.replace(month=start.month, day=start.day)
                except ValueError:
                    pass

            # Adjust if in past
            while next_due < today:
                if dep.frequency == "monthly":
                    next_due = next_due + relativedelta(months=1)
                else:
                    next_due = next_due + relativedelta(years=1)

            # Check if due this month
            if next_due.month == current_month and next_due.year == current_year:
                this_month_due += int(dep.interest_amount or 0)

        return {
            "status": 200,
            "data": {
                "total_deposits": int(total_received) + int(total_given),
                "total_received_deposit": int(total_received),
                "total_given_deposit": int(total_given),
                "this_month_interest_due": int(this_month_due),
                "interest_paid_this_month": int(interest_this_month),
                "total_interest_paid": int(total_interest)
            }
        }
    except Exception as exc:
        logger.error(f"Error getting consulting deposit summary: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")
