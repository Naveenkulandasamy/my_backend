from datetime import date, datetime
from typing import Optional, Dict, Any, List, Tuple
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import (
    LedgerTxn, RollupDaily, Direction, Collector, PayMode,
    Investment, Finance
)
from services.amount_in_hand_service import AmountInHandService

router = APIRouter(prefix="/investments", tags=["investments"])
logger = logging.getLogger("routes.owner.investments")

# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class InvestmentAddIn(BaseModel):
    finance_id: int
    type: str                       # "invest" | "withdraw"
    investor: str                   # "owner" | "partner" (reporting label)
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

class AddInvestmentResponse(BaseModel):
    status: int
    message: str # {"investment": InvestmentOut, "txn_group": int}

class InvestmentEditIn(BaseModel):
    type: str                       # "invest" | "withdraw"
    investor: str                   # "owner" | "partner"
    amount: int
    txn_date: date
    pay_mode: Optional[str] = None
    note: Optional[str] = None

class EditInvestmentResponse(BaseModel):
    status: int
    message:str

class DeleteInvestmentResponse(BaseModel):
    status: int
    message:str

class InvestmentListResponse(BaseModel):
    status: int
    message: Optional[str] = None

# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

_NUM_FIELDS = (
    "loans","dc","principal","interest","penalty","expense",
    "profit","amount_in_hand","office","owner","due",
    "new_cust","closed_cust","vehicle_bought","vehicle_sold","vehicle_expense"
)

def _zero_out_nulls(r: RollupDaily):
    for f in _NUM_FIELDS:
        if getattr(r, f, None) is None:
            setattr(r, f, 0)

def _latest_rollup_row(db: Session, finance_id: int) -> Optional[RollupDaily]:
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )

def get_latest_rollup_for_finance(db: Session, finance_id: int) -> Optional[RollupDaily]:
    """Get the latest rollup row for this finance_id"""
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )

def should_carry_forward_balances(db: Session, finance_id: int, roll_date: date) -> bool:
    """
    Determine if we should carry forward balances for this date.
    True if: today OR latest date for this finance
    False if: historical date (not latest)
    """
    if roll_date == date.today():
        return True

    latest_rollup = get_latest_rollup_for_finance(db, finance_id)
    if latest_rollup is None:
        return True  # No previous data, this becomes the latest

    return roll_date >= latest_rollup.roll_date

def _ensure_rollup(db: Session, finance_id: int, roll_date: date) -> RollupDaily:
    """
    Create row if missing.
    • If roll_date == today OR latest date for finance: carry forward amount_in_hand, office, owner from latest prior day.
    • Else (historical date): create with ALL zeros (NO carry-forward).
    Prevent duplicate INSERTs within the same transaction.
    """
    # guard for in-transaction duplicates
    try:
        for obj in getattr(db, "new", set()):
            if isinstance(obj, RollupDaily) and obj.finance_id == finance_id and obj.roll_date == roll_date:
                _zero_out_nulls(obj)
                return obj
    except Exception:
        pass

    row = db.get(RollupDaily, (finance_id, roll_date))
    if row:
        _zero_out_nulls(row)
        return row

    should_carry_forward = should_carry_forward_balances(db, finance_id, roll_date)
    if should_carry_forward:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        prev_amt    = int(prev.amount_in_hand) if prev and prev.amount_in_hand is not None else 0
        prev_office = int(prev.office)         if prev and prev.office is not None         else 0
        prev_owner  = int(prev.owner)          if prev and prev.owner is not None          else 0
    else:
        prev_amt = prev_office = prev_owner = 0

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=prev_amt, office=prev_office, owner=prev_owner, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row

def _apply_investment_no_propagation(
    db: Session, finance_id: int, on_date: date, delta_amt: int
) -> Tuple[int, int]:
    """
    Apply investment change - HYBRID APPROACH:
    - PRESERVE: No specific business rollup fields for investments (profit unchanged)
    - CHANGED: Use AmountInHandService for amount_in_hand/office tracking (not rollup)
    Returns (aih_delta, office_delta) both == d.
    """
    d = int(delta_amt or 0)

    # PRESERVE: No specific business rollup fields to update for investments
    # Investments don't affect profit, expense, or other business metrics
    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)
    # No business fields to update for investments

    # CHANGED: Use AmountInHandService for amount_in_hand tracking (not rollup.amount_in_hand/office)
    office_delta = d    # Investment money goes to office
    owner_delta = 0     # Owner balance unchanged
    AmountInHandService.apply_transaction_delta(
        finance_id=finance_id,
        delta_office=office_delta,
        delta_owner=owner_delta,
        db=db,
        source_description=f"Investment: {d}"
    )

    return d, d

def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode")

# Ledger helpers (source="investment" or "investment_withdrawn")

def _find_investment_ledger_rows_by_ref(db: Session, finance_id: int, inv_id: int) -> List[LedgerTxn]:
    return (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == inv_id,
            LedgerTxn.source.in_(["investment", "investment_withdrawn"]),
        )
        .order_by(LedgerTxn.txn_id.asc())
        .all()
    )

def _summarize_investment_ledger_rows(rows: List[LedgerTxn]) -> Tuple[int, Optional[date], Optional[int]]:
    """
    Returns: (total_amt, txn_date, txn_group)
    """
    if not rows:
        return 0, None, None
    total = int(sum(int(r.amount or 0) for r in rows))
    txn_date = rows[0].txn_date
    txn_group = rows[0].txn_group
    return total, txn_date, txn_group

# ─────────────────────────────────────────────
#                     ADD
# ─────────────────────────────────────────────

@router.post("/add", response_model=AddInvestmentResponse)
def add_investment(payload: InvestmentAddIn, db: Session = Depends(get_db)):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("INVESTMENTS: add request finance_id=%s finance_name=%s", payload.finance_id, finance_name)

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        pm = _to_paymode_enum(payload.pay_mode)

        # Determine direction and source based on type
        is_withdraw = (payload.type == "withdraw")
        direction = Direction.OUT if is_withdraw else Direction.IN
        source = "investment_withdrawn" if is_withdraw else "investment"
        delta_amount = -int(payload.amount) if is_withdraw else int(payload.amount)

        inv = Investment(
            finance_id = payload.finance_id,
            type       = payload.type,       # "invest" | "withdraw"
            investor   = payload.investor,   # "owner" | "partner" (reporting)
            amount     = int(payload.amount),
            txn_date   = payload.txn_date,
            note       = payload.note,
            collector  = Collector.office,   # investment always goes to OFFICE bucket
            pay_mode   = pm,
        )
        db.add(inv)
        db.flush()  # get inv.id

        # Ledger row (IN for invest, OUT for withdraw)
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id   = payload.finance_id,
            txn_group    = txn_group,
            txn_date     = payload.txn_date,
            created_at   = datetime.now(),
            direction    = direction,
            amount       = int(payload.amount),
            source       = source,
            ref_id       = inv.id,
            customer_id  = None,
            note         = payload.investor,
            collector    = Collector.office,
            pay_mode     = pm,
            office_amount= int(payload.amount) if not is_withdraw else 0,
            owner_amount = 0 if not is_withdraw else int(payload.amount),
        ))

        # Apply rollup changes - use hybrid approach like other functions
        aih_d, off_d = _apply_investment_no_propagation(
            db, payload.finance_id, payload.txn_date, delta_amount
        )

        db.commit()
        return AddInvestmentResponse(
            status=200,
            message="Investment added successfully",
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        print("exc is",exc)
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")

# ─────────────────────────────────────────────
#                     EDIT
# ─────────────────────────────────────────────

@router.put("/edit/{investment_id}")
async def edit_investment(
    investment_id: int,
    payload: InvestmentEditIn,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        inv = db.get(Investment, investment_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Investment not found")

        # Verify user has access to this investment's finance_id

        finance_id = int(inv.finance_id)

        # Get old data
        old_rows = _find_investment_ledger_rows_by_ref(db, finance_id, investment_id)
        o_amt, o_dt, o_group = _summarize_investment_ledger_rows(old_rows)
        o_type = inv.type or "invest"

        if o_amt == 0:
            # Fall back to record (legacy)
            o_amt = int(inv.amount or 0)
            o_dt  = inv.txn_date

        # Determine old delta (positive for invest, negative for withdraw)
        old_is_withdraw = (o_type == "withdraw")
        old_delta = -o_amt if old_is_withdraw else o_amt

        # New data
        n_amt = int(payload.amount)
        if n_amt <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")
        n_dt  = payload.txn_date
        n_type = payload.type
        pm    = _to_paymode_enum(payload.pay_mode)

        # Determine new delta (positive for invest, negative for withdraw)
        new_is_withdraw = (n_type == "withdraw")
        new_delta = -n_amt if new_is_withdraw else n_amt

        # Revert old transaction
        if o_amt != 0 and o_dt is not None:
            _apply_investment_no_propagation(db, finance_id, o_dt, -old_delta)

        # Apply new transaction
        _apply_investment_no_propagation(db, finance_id, n_dt, new_delta)

        # Update the Investment record
        inv.type      = n_type
        inv.investor  = payload.investor
        inv.amount    = n_amt
        inv.txn_date  = n_dt
        inv.note      = payload.note
        inv.collector = Collector.office
        inv.pay_mode  = pm
        db.add(inv)

        # Delete old ledger rows and create new one
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == investment_id,
                LedgerTxn.source.in_(["investment", "investment_withdrawn"]),
            ).delete(synchronize_session=False)

        # Determine direction and source for new ledger entry
        direction = Direction.OUT if new_is_withdraw else Direction.IN
        source = "investment_withdrawn" if new_is_withdraw else "investment"

        new_group = int(o_group or int(datetime.now().strftime("%Y%m%d%H%M%S")))
        db.add(LedgerTxn(
            finance_id   = finance_id,
            txn_group    = new_group,
            txn_date     = n_dt,
            created_at   = datetime.now(),
            direction    = direction,
            amount       = n_amt,
            source       = source,
            ref_id       = investment_id,
            customer_id  = None,
            note         = payload.investor,
            collector    = Collector.office,
            pay_mode     = pm,
            office_amount= n_amt if not new_is_withdraw else 0,
            owner_amount = 0 if not new_is_withdraw else n_amt,
        ))

        db.commit()
        return EditInvestmentResponse(
            status=200,
            message="Investment edited successfully",
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")

# ─────────────────────────────────────────────
#                    DELETE
# ─────────────────────────────────────────────

@router.delete("/delete")
async def delete_investment(
    investment_id: int,
    finance_id: int = Query(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    try:
        inv = db.get(Investment, investment_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Investment not found")

        # Verify user has access to this investment's finance_id

        if int(inv.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        old_rows = _find_investment_ledger_rows_by_ref(db, finance_id, investment_id)
        o_amt, o_dt, _ = _summarize_investment_ledger_rows(old_rows)
        o_type = inv.type or "invest"

        if o_amt == 0:
            o_amt = int(inv.amount or 0)
            o_dt  = inv.txn_date

        # Determine delta to revert (positive for invest, negative for withdraw)
        is_withdraw = (o_type == "withdraw")
        delta = -o_amt if is_withdraw else o_amt

        # Revert the transaction
        if o_amt != 0 and o_dt is not None:
            _apply_investment_no_propagation(db, finance_id, o_dt, -delta)

        # Delete ledger rows (both investment and investment_withdrawn)
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == investment_id,
                LedgerTxn.source.in_(["investment", "investment_withdrawn"]),
            ).delete(synchronize_session=False)

        # delete the investment
        db.delete(inv)

        db.commit()
        return DeleteInvestmentResponse(
            status=200,
            message="Investment deleted successfully",
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")

# ─────────────────────────────────────────────
#                     VIEW
# ─────────────────────────────────────────────

@router.get("/list")
def list_investments(
    finance_id: int = Query(...),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("INVESTMENTS: list request finance_id=%s finance_name=%s", finance_id, finance_name)

        q = db.query(Investment).filter(Investment.finance_id == finance_id)
        if date_from:
            q = q.filter(Investment.txn_date >= date_from)
        if date_to:
            q = q.filter(Investment.txn_date <= date_to)
        q = q.order_by(Investment.txn_date.desc(), Investment.id.desc())
        items: List[Investment] = q.all()

        out = [
            InvestmentOut(
                id=i.id, finance_id=i.finance_id, type=i.type or "invest",
                investor=i.investor, amount=int(i.amount or 0),
                txn_date=i.txn_date, note=i.note
            ).dict()
            for i in items
        ]

        # Calculate separate totals for invest and withdraw
        total_invested = sum(int(i.amount or 0) for i in items if (i.type or "invest") == "invest")
        total_withdrawn = sum(int(i.amount or 0) for i in items if i.type == "withdraw")
        total = sum(int(i.amount or 0) for i in items)

        return {
            "status": 200,
            "data": {
                "items": out,
                "summary": {
                    "count": len(out),
                    "total_amount": total,
                    "total_invested": total_invested,
                    "total_withdrawn": total_withdrawn
                }
            }
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")
