"""
Consulting Mode Ledger API
View all transactions for consulting business (vehicles bought, sold, expenses, investments)
"""

from __future__ import annotations
from datetime import date
from typing import Optional, List, Union, Any
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, or_, desc, select, func
from sqlalchemy.orm import Session

from database import get_db
from models import (
    ConsultingLedgerTxn as CLT,
    ConsultingVehicle as CV,
    ConsultingInvestment,
    VehicleExpense,
    ConsultingBrokerCommission,
    ConsultingBroker,
    Direction,
    Finance,
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/ledger", tags=["consulting-ledger"])
logger = logging.getLogger("routes.consulting.ledger")


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class LedgerRow(BaseModel):
    txn_id: int
    txn_date: date
    direction: str  # "in" or "out"
    amount: int
    source: str  # vehicle_bought, vehicle_sold, expense, investment, withdrawal, broker_commission
    ref_id: Optional[int] = None
    ref_type: Optional[str] = None
    note: Optional[str] = None
    pay_mode: Optional[str] = None
    # Additional info based on source
    vehicle_num: Optional[str] = None
    vehicle_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    dealer_name: Optional[str] = None
    broker_name: Optional[str] = None
    investor: Optional[str] = None
    expense_type: Optional[str] = None


class LedgerPage(BaseModel):
    items: List[LedgerRow]
    has_next: bool
    next_cursor: Optional[str] = None
    amount_in_hand: int
    total_invested: int
    total_withdrawn: int
    total_bought: int
    total_sold: int
    total_expenses: int


class LedgerSummary(BaseModel):
    amount_in_hand: int
    total_invested: int
    total_withdrawn: int
    total_bought: int
    total_sold: int
    total_expenses: int
    net_profit: int  # total_sold - total_bought - total_expenses


# ─────────────────────────────────────────────
#              Helper Functions
# ─────────────────────────────────────────────

def _enum_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    return str(getattr(v, "value", v))


def _encode_cursor(txn_date: date, txn_id: int) -> str:
    return f"{txn_date.isoformat()}|{txn_id}"


def _decode_cursor(cursor_str: Optional[str]) -> tuple:
    if not cursor_str:
        return None, None
    try:
        date_str, id_str = cursor_str.split("|")
        return date.fromisoformat(date_str), int(id_str)
    except (ValueError, AttributeError):
        return None, None


def _get_vehicle_info(db: Session, vehicle_id: int) -> dict:
    """Get vehicle information"""
    vehicle = db.get(CV, vehicle_id)
    if vehicle:
        return {
            "vehicle_num": vehicle.vehicle_num,
            "vehicle_name": vehicle.vehicle_name,
            "vehicle_model": vehicle.vehicle_model,
            "dealer_name": vehicle.dealer_name,
        }
    return {}


def _get_expense_info(db: Session, expense_id: int) -> dict:
    """Get expense information including vehicle details"""
    expense = db.get(VehicleExpense, expense_id)
    if expense:
        result = {
            "expense_type": expense.expense_type,
            "workshop_name": expense.workshop_name,
        }
        # Also get vehicle info for the expense
        if expense.vehicle_id:
            vehicle = db.get(CV, expense.vehicle_id)
            if vehicle:
                result["vehicle_num"] = vehicle.vehicle_num
                result["vehicle_name"] = vehicle.vehicle_name
                result["vehicle_model"] = vehicle.vehicle_model
        return result
    return {}


def _get_investment_info(db: Session, investment_id: int) -> dict:
    """Get investment information"""
    inv = db.get(ConsultingInvestment, investment_id)
    if inv:
        return {
            "investor": inv.investor,
            "inv_type": inv.type,
        }
    return {}


def _get_commission_info(db: Session, commission_id: int) -> dict:
    """Get broker commission info including broker name and vehicle details"""
    commission = db.get(ConsultingBrokerCommission, commission_id)
    if commission:
        result = {}
        # Get broker name
        if commission.broker_id:
            broker = db.get(ConsultingBroker, commission.broker_id)
            if broker:
                result["broker_name"] = broker.broker_name
        # Get vehicle info
        if commission.vehicle_id:
            vehicle = db.get(CV, commission.vehicle_id)
            if vehicle:
                result["vehicle_num"] = vehicle.vehicle_num
                result["vehicle_name"] = vehicle.vehicle_name
                result["vehicle_model"] = vehicle.vehicle_model
        return result
    return {}


def _build_ledger_row(txn: CLT, db: Session) -> LedgerRow:
    """Build a LedgerRow from a transaction"""
    row = LedgerRow(
        txn_id=txn.txn_id,
        txn_date=txn.txn_date,
        direction=_enum_str(txn.direction) or "out",
        amount=int(txn.amount or 0),
        source=txn.source or "",
        ref_id=txn.ref_id,
        ref_type=txn.ref_type,
        note=txn.note,
        pay_mode=_enum_str(txn.pay_mode),
    )

    # Add additional info based on source
    if txn.ref_type == "vehicle" and txn.ref_id:
        vehicle_info = _get_vehicle_info(db, txn.ref_id)
        row.vehicle_num = vehicle_info.get("vehicle_num")
        row.vehicle_name = vehicle_info.get("vehicle_name")
        row.vehicle_model = vehicle_info.get("vehicle_model")
        row.dealer_name = vehicle_info.get("dealer_name")
    elif txn.ref_type == "expense" and txn.ref_id:
        expense_info = _get_expense_info(db, txn.ref_id)
        row.expense_type = expense_info.get("expense_type")
        # Also add vehicle info for expense entries
        row.vehicle_num = expense_info.get("vehicle_num")
        row.vehicle_name = expense_info.get("vehicle_name")
        row.vehicle_model = expense_info.get("vehicle_model")
    elif txn.ref_type == "investment" and txn.ref_id:
        inv_info = _get_investment_info(db, txn.ref_id)
        row.investor = inv_info.get("investor")
    elif txn.ref_type == "commission" and txn.ref_id:
        # Get broker commission info (broker name + vehicle details)
        commission_info = _get_commission_info(db, txn.ref_id)
        row.broker_name = commission_info.get("broker_name")
        row.vehicle_num = commission_info.get("vehicle_num")
        row.vehicle_name = commission_info.get("vehicle_name")
        row.vehicle_model = commission_info.get("vehicle_model")

    return row


# ─────────────────────────────────────────────
#              Main Ledger Endpoint
# ─────────────────────────────────────────────

@router.get("/get_ledger")
async def get_ledger(
    finance_id: int = Query(...),
    start: Optional[date] = Query(None),
    end: Optional[date] = Query(None),
    cursor: Optional[str] = Query(None, description="Encoded cursor: date|id"),
    q: Optional[str] = Query(None, description="Search vehicle number or name"),
    kind: Optional[str] = Query(None, description="vehicle | expense | investment | all"),
    page_size: int = Query(20, le=100),
    db: Session = Depends(get_db),
):
    """
    Get ledger transactions for consulting mode with pagination.

    Filters:
    - kind: "vehicle" (bought/sold), "expense", "investment", or "all" (default)
    - start/end: date range filter
    - q: search by vehicle number/name
    """
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info(
            "CONSULTING LEDGER: request finance_id=%s finance_name=%s kind=%s",
            finance_id, finance_name, kind
        )

        # Get current balance summary
        balance = ConsultingLedgerService.get_current_balance(finance_id, db)
        amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses = balance

        # Decode cursor
        cursor_date, cursor_id = _decode_cursor(cursor)

        # Base query
        base = select(CLT).where(CLT.finance_id == finance_id)

        # Apply date filters
        if start and end:
            base = base.where(CLT.txn_date.between(start, end))
        elif start:
            base = base.where(CLT.txn_date >= start)
        elif end:
            base = base.where(CLT.txn_date <= end)

        # Apply kind filter
        if kind == "vehicle":
            base = base.where(CLT.source.in_(["vehicle_bought", "vehicle_sold"]))
        elif kind == "expense":
            base = base.where(CLT.source == "expense")
        elif kind == "investment":
            base = base.where(CLT.source.in_(["investment", "withdrawal"]))

        # Apply search filter - search by vehicle number OR brand (with space normalization)
        if q and len(q) >= 2:
            # Remove all spaces from search query for comparison
            search_clean = q.replace(" ", "").replace("-", "").upper()
            search_original = q.strip().upper()

            # Get vehicle IDs that match the search (vehicle_num with spaces removed OR vehicle_model/brand)
            from sqlalchemy import func as sqlfunc
            matching_vehicle_ids = db.execute(
                select(CV.id).where(
                    CV.finance_id == finance_id,
                    or_(
                        # Match vehicle number (spaces/dashes removed)
                        sqlfunc.upper(sqlfunc.replace(sqlfunc.replace(CV.vehicle_num, " ", ""), "-", "")).like(f"%{search_clean}%"),
                        # Match vehicle brand/model (case insensitive)
                        sqlfunc.upper(CV.vehicle_model).like(f"%{search_original}%")
                    )
                )
            ).scalars().all()

            if matching_vehicle_ids:
                # Also get expense IDs linked to these vehicles
                matching_expense_ids = db.execute(
                    select(VehicleExpense.id).where(VehicleExpense.vehicle_id.in_(matching_vehicle_ids))
                ).scalars().all()

                # Filter ledger entries that reference these vehicles OR their expenses
                if matching_expense_ids:
                    base = base.where(
                        or_(
                            and_(CLT.ref_type == "vehicle", CLT.ref_id.in_(matching_vehicle_ids)),
                            and_(CLT.ref_type == "expense", CLT.ref_id.in_(matching_expense_ids))
                        )
                    )
                else:
                    # Only vehicle entries, no expenses
                    base = base.where(
                        and_(CLT.ref_type == "vehicle", CLT.ref_id.in_(matching_vehicle_ids))
                    )
            else:
                # No matching vehicles, return empty result
                base = base.where(CLT.txn_id == -1)  # Will match nothing

        # Apply cursor pagination
        if cursor_date and cursor_id:
            base = base.where(
                or_(
                    CLT.txn_date < cursor_date,
                    and_(CLT.txn_date == cursor_date, CLT.txn_id < cursor_id),
                )
            )

        # Order and limit
        base = base.order_by(desc(CLT.txn_date), desc(CLT.txn_id))
        rows = db.execute(base.limit(page_size + 1)).scalars().all()

        # Build response items
        items = [_build_ledger_row(txn, db) for txn in rows[:page_size]]
        has_next = len(rows) > page_size

        next_cursor = None
        if has_next and items:
            last_item = items[-1]
            next_cursor = _encode_cursor(last_item.txn_date, last_item.txn_id)

        return {
            "status": 200,
            "data": LedgerPage(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                total_invested=total_invested,
                total_withdrawn=total_withdrawn,
                total_bought=total_bought,
                total_sold=total_sold,
                total_expenses=total_expenses,
            )
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error getting consulting ledger: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#              Summary Endpoint
# ─────────────────────────────────────────────

@router.get("/summary")
async def get_ledger_summary(
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Get summary of consulting ledger (current balance and totals)"""
    try:
        balance = ConsultingLedgerService.get_current_balance(finance_id, db)
        amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses = balance

        # Calculate net profit
        net_profit = total_sold - total_bought - total_expenses

        return {
            "status": 200,
            "data": LedgerSummary(
                amount_in_hand=amount_in_hand,
                total_invested=total_invested,
                total_withdrawn=total_withdrawn,
                total_bought=total_bought,
                total_sold=total_sold,
                total_expenses=total_expenses,
                net_profit=net_profit,
            )
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error getting consulting ledger summary: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#           Transaction Details
# ─────────────────────────────────────────────

@router.get("/transaction/{txn_id}")
async def get_transaction_details(
    txn_id: int,
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Get details of a specific transaction"""
    try:
        txn = db.get(CLT, txn_id)
        if not txn:
            raise HTTPException(status_code=404, detail="Transaction not found")

        if int(txn.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        row = _build_ledger_row(txn, db)

        # Get additional details based on ref_type
        extra_details = {}
        if txn.ref_type == "vehicle" and txn.ref_id:
            vehicle = db.get(CV, txn.ref_id)
            if vehicle:
                extra_details["vehicle"] = {
                    "id": vehicle.id,
                    "vehicle_num": vehicle.vehicle_num,
                    "vehicle_name": vehicle.vehicle_name,
                    "vehicle_model": vehicle.vehicle_model,
                    "buy_price": int(vehicle.buy_price or 0),
                    "sold_price": int(vehicle.sold_price or 0) if vehicle.sold_price else None,
                    "status": vehicle.status,
                    "dealer_name": vehicle.dealer_name,
                }
        elif txn.ref_type == "expense" and txn.ref_id:
            expense = db.get(VehicleExpense, txn.ref_id)
            if expense:
                extra_details["expense"] = {
                    "id": expense.id,
                    "vehicle_id": expense.vehicle_id,
                    "expense_type": expense.expense_type,
                    "amount": int(expense.amount or 0),
                    "expense_date": str(expense.expense_date),
                    "workshop_name": expense.workshop_name,
                    "is_settled": expense.is_settled,
                    "note": expense.note,
                }
        elif txn.ref_type == "investment" and txn.ref_id:
            inv = db.get(ConsultingInvestment, txn.ref_id)
            if inv:
                extra_details["investment"] = {
                    "id": inv.id,
                    "type": inv.type,
                    "investor": inv.investor,
                    "amount": int(inv.amount or 0),
                    "txn_date": str(inv.txn_date),
                    "note": inv.note,
                }

        return {
            "status": 200,
            "data": {
                "transaction": row.dict(),
                "details": extra_details
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error getting transaction details: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#           Recalculate (Admin/Debug)
# ─────────────────────────────────────────────

@router.post("/recalculate")
async def recalculate_ledger(
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """
    Recalculate the consulting aggregate from ledger transactions.
    Use this to fix any discrepancies.
    """
    try:
        balance = ConsultingLedgerService.recalculate_from_ledger(finance_id, db)
        db.commit()

        amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses = balance

        return {
            "status": 200,
            "message": "Ledger recalculated successfully",
            "data": {
                "amount_in_hand": amount_in_hand,
                "total_invested": total_invested,
                "total_withdrawn": total_withdrawn,
                "total_bought": total_bought,
                "total_sold": total_sold,
                "total_expenses": total_expenses,
                "net_profit": total_sold - total_bought - total_expenses
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error recalculating consulting ledger: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#        Update Amount In Hand (Manual)
# ─────────────────────────────────────────────

class UpdateAmountInHandPayload(BaseModel):
    finance_id: int
    amount_in_hand: int


@router.post("/update-inhand")
async def update_amount_in_hand(
    payload: UpdateAmountInHandPayload,
    db: Session = Depends(get_db),
):
    """
    Update the amount in hand for consulting mode.
    Creates a ledger adjustment transaction for audit trail.
    """
    try:
        result = ConsultingLedgerService.set_manual_balance(
            finance_id=payload.finance_id,
            new_amount=payload.amount_in_hand,
            reason="Manual balance update via ledger",
            db=db
        )
        db.commit()

        # Get updated balance
        balance = ConsultingLedgerService.get_current_balance(payload.finance_id, db)
        amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses = balance

        return {
            "status": 200,
            "message": result.get("message", "Balance updated"),
            "data": {
                "amount_in_hand": amount_in_hand,
                "total_invested": total_invested,
                "total_withdrawn": total_withdrawn,
                "total_bought": total_bought,
                "total_sold": total_sold,
                "total_expenses": total_expenses,
                "adjustment_status": result.get("status"),
                "adjustment_details": result.get("adjustment", {})
            }
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error(f"Error updating consulting amount in hand: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")
