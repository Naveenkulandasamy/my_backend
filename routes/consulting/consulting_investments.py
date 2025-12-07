"""
Consulting Mode Investment API
Handles investments and withdrawals for consulting business
"""

from datetime import date, datetime
from typing import Optional, List
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import (
    ConsultingInvestment, ConsultingLedgerTxn,
    Direction, PayMode, Finance
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/investments", tags=["consulting-investments"])
logger = logging.getLogger("routes.consulting.investments")


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class InvestmentAddIn(BaseModel):
    finance_id: int
    type: str  # "invest" | "withdraw"
    investor: str  # "owner" | "partner" or custom name
    amount: int
    txn_date: date
    pay_mode: Optional[str] = None
    note: Optional[str] = None


class InvestmentEditIn(BaseModel):
    type: str  # "invest" | "withdraw"
    investor: str
    amount: int
    txn_date: date
    pay_mode: Optional[str] = None
    note: Optional[str] = None


class InvestmentOut(BaseModel):
    id: int
    finance_id: int
    type: str
    investor: str
    amount: int
    txn_date: date
    note: Optional[str] = None
    pay_mode: Optional[str] = None


# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode")


# ─────────────────────────────────────────────
#                     ADD
# ─────────────────────────────────────────────

@router.post("/add")
def add_investment(payload: InvestmentAddIn, db: Session = Depends(get_db)):
    """Add a new investment or withdrawal for consulting mode"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING INVESTMENTS: add request finance_id=%s finance_name=%s type=%s amount=%s",
            payload.finance_id, finance_name, payload.type, payload.amount
        )

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        if payload.type not in ["invest", "withdraw"]:
            raise HTTPException(status_code=400, detail="Type must be 'invest' or 'withdraw'")

        pm = _to_paymode_enum(payload.pay_mode)

        # Create investment record
        inv = ConsultingInvestment(
            finance_id=payload.finance_id,
            type=payload.type,
            investor=payload.investor,
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            note=payload.note,
            pay_mode=pm,
        )
        db.add(inv)
        db.flush()  # Get the ID

        # Record in ledger and update aggregate
        ConsultingLedgerService.record_investment(
            finance_id=payload.finance_id,
            investment_id=inv.id,
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            inv_type=payload.type,
            note=payload.investor,
            pay_mode=pm,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Investment added successfully",
            "data": {
                "id": inv.id,
                "type": payload.type,
                "amount": payload.amount
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error adding consulting investment: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     EDIT
# ─────────────────────────────────────────────

@router.put("/edit/{investment_id}")
def edit_investment(
    investment_id: int,
    payload: InvestmentEditIn,
    db: Session = Depends(get_db)
):
    """Edit an existing investment or withdrawal"""
    try:
        inv = db.get(ConsultingInvestment, investment_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Investment not found")

        finance_id = inv.finance_id

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        if payload.type not in ["invest", "withdraw"]:
            raise HTTPException(status_code=400, detail="Type must be 'invest' or 'withdraw'")

        pm = _to_paymode_enum(payload.pay_mode)

        # Get old values for reverting
        old_amount = int(inv.amount or 0)
        old_type = inv.type or "invest"

        # Revert the old transaction
        ConsultingLedgerService.revert_investment(
            finance_id=finance_id,
            investment_id=investment_id,
            amount=old_amount,
            inv_type=old_type,
            db=db
        )

        # Update the record
        inv.type = payload.type
        inv.investor = payload.investor
        inv.amount = int(payload.amount)
        inv.txn_date = payload.txn_date
        inv.note = payload.note
        inv.pay_mode = pm

        # Record the new transaction
        ConsultingLedgerService.record_investment(
            finance_id=finance_id,
            investment_id=investment_id,
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            inv_type=payload.type,
            note=payload.investor,
            pay_mode=pm,
            db=db
        )

        db.commit()

        return {
            "status": 200,
            "message": "Investment updated successfully",
            "data": {
                "id": inv.id,
                "type": payload.type,
                "amount": payload.amount
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error editing consulting investment: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                    DELETE
# ─────────────────────────────────────────────

@router.delete("/delete")
def delete_investment(
    investment_id: int = Query(...),
    finance_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Delete an investment or withdrawal"""
    try:
        inv = db.get(ConsultingInvestment, investment_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Investment not found")

        if int(inv.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        # Get old values for reverting
        old_amount = int(inv.amount or 0)
        old_type = inv.type or "invest"

        # Revert the transaction
        ConsultingLedgerService.revert_investment(
            finance_id=finance_id,
            investment_id=investment_id,
            amount=old_amount,
            inv_type=old_type,
            db=db
        )

        # Delete the investment record
        db.delete(inv)
        db.commit()

        return {
            "status": 200,
            "message": "Investment deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error deleting consulting investment: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                     LIST
# ─────────────────────────────────────────────

@router.get("/list")
def list_investments(
    finance_id: int = Query(...),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    """List all investments for a finance with optional date filtering"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING INVESTMENTS: list request finance_id=%s finance_name=%s",
            finance_id, finance_name
        )

        q = db.query(ConsultingInvestment).filter(ConsultingInvestment.finance_id == finance_id)

        if date_from:
            q = q.filter(ConsultingInvestment.txn_date >= date_from)
        if date_to:
            q = q.filter(ConsultingInvestment.txn_date <= date_to)

        q = q.order_by(ConsultingInvestment.txn_date.desc(), ConsultingInvestment.id.desc())
        items: List[ConsultingInvestment] = q.all()

        out = [
            {
                "id": i.id,
                "finance_id": i.finance_id,
                "type": i.type or "invest",
                "investor": i.investor,
                "amount": int(i.amount or 0),
                "txn_date": str(i.txn_date),
                "note": i.note,
                "pay_mode": i.pay_mode.value if i.pay_mode else "cash"
            }
            for i in items
        ]

        # Calculate totals
        total_invested = sum(int(i.amount or 0) for i in items if (i.type or "invest") == "invest")
        total_withdrawn = sum(int(i.amount or 0) for i in items if i.type == "withdraw")

        # Get current amount in hand
        amount_in_hand = ConsultingLedgerService.get_amount_in_hand(finance_id, db)

        return {
            "status": 200,
            "data": {
                "items": out,
                "summary": {
                    "count": len(out),
                    "total_invested": total_invested,
                    "total_withdrawn": total_withdrawn,
                    "net_investment": total_invested - total_withdrawn,
                    "amount_in_hand": amount_in_hand
                }
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error listing consulting investments: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#              GET SINGLE
# ─────────────────────────────────────────────

@router.get("/get/{investment_id}")
def get_investment(
    investment_id: int,
    finance_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Get a single investment by ID"""
    try:
        inv = db.get(ConsultingInvestment, investment_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Investment not found")

        if int(inv.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        return {
            "status": 200,
            "data": {
                "id": inv.id,
                "finance_id": inv.finance_id,
                "type": inv.type or "invest",
                "investor": inv.investor,
                "amount": int(inv.amount or 0),
                "txn_date": str(inv.txn_date),
                "note": inv.note,
                "pay_mode": inv.pay_mode.value if inv.pay_mode else "cash"
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error getting consulting investment: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")
