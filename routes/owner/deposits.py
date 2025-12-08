from datetime import date, datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from database import get_db
from models import (
    LedgerTxn, RollupDaily, Direction, Collector, PayMode,
    Deposit, DepositInterest, DepositStatus, Finance
)
from services.amount_in_hand_service import AmountInHandService
from fastapi import Request

router = APIRouter(prefix="/deposits", tags=["deposits"])
logger = logging.getLogger("routes.owner.deposits")

# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class DepositAddIn(BaseModel):
    finance_id: int
    dp_name: str
    kind: str                 # 'get' | 'give'
    amount: int
    interest_amount: Optional[int] = 0  # Interest amount per frequency
    start_date: date
    frequency: str            # 'monthly' | 'yearly'
    pay_mode: Optional[str] = None
    note: Optional[str] = None

class DepositOut(BaseModel):
    id: int
    finance_id: int
    dp_name: str
    kind: str
    amount: int
    interest_amount: Optional[int] = 0
    start_date: date
    frequency: str
    status: str
    note: Optional[str] = None

class AddDepositResponse(BaseModel):
    status: int
    message: str

class DepositEditIn(BaseModel):
    dp_name: str
    amount: int
    interest_amount: Optional[int] = 0
    frequency: str
    start_date: date

class EditDepositResponse(BaseModel):
    status: int
    message: str

class DeleteDepositResponse(BaseModel):
    status: int
    message: str

class DepositListResponse(BaseModel):
    status: int
    data: Dict[str, Any]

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


class CloseDepositResponse(BaseModel):
    status: int
    message: str


# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

_NUM_FIELDS = (
    "loans", "dc", "principal", "interest", "penalty",
    "expense", "profit", "amount_in_hand",
    "office", "owner", "due", "new_cust", "closed_cust",
    "vehicle_bought", "vehicle_sold", "vehicle_expense",
    "deposit", "deposit_interest", "deposit_interest_received",
)


def _zero_out_nulls(obj):
    for f in _NUM_FIELDS:
        if getattr(obj, f, None) is None:
            setattr(obj, f, 0)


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

    aih0 = off0 = own0 = 0
    should_carry_forward = should_carry_forward_balances(db, finance_id, roll_date)
    if should_carry_forward:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        if prev:
            aih0, off0, own0 = int(prev.amount_in_hand or 0), int(prev.office or 0), int(prev.owner or 0)

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=aih0, office=off0, owner=own0, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
        deposit=0, deposit_interest=0, deposit_interest_received=0,
    )
    db.add(row)
    return row


def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode value")


def _apply_deposit_change_no_propagation(
    db: Session, finance_id: int, on_date: date, amount: int, kind: str
) -> Tuple[int, int, int]:
    """
    Apply deposit principal movement - HYBRID APPROACH:
    - PRESERVE: Update rollup.deposit for business tracking
    - CHANGED: Use AmountInHandService for amount_in_hand/office/owner tracking (not rollup)

    For kind == 'get': deposit += amt (money received)
    For kind == 'give': deposit -= amt (money given)
    Returns deltas actually applied: (aih_delta, office_delta, owner_delta)
    """
    amt = int(amount or 0)

    # PRESERVE: Update rollup business logic for deposit tracking
    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)

    if kind == 'get':
        # PRESERVE: Business tracking for deposit received
        row.deposit += amt

        # CHANGED: Use AmountInHandService for amount_in_hand tracking (not rollup.amount_in_hand/office)
        office_delta = amt  # Money comes to office
        owner_delta = 0
        AmountInHandService.apply_transaction_delta(
            finance_id=finance_id,
            delta_office=office_delta,
            delta_owner=owner_delta,
            db=db,
            source_description=f"Deposit received: {amt}"
        )
        return amt, amt, 0
    else:  # kind == 'give'
        # PRESERVE: Business tracking for deposit given
        row.deposit -= amt

        # CHANGED: Use AmountInHandService for amount_in_hand tracking (not rollup.amount_in_hand/office)
        office_delta = -amt  # Money goes from office
        owner_delta = 0
        AmountInHandService.apply_transaction_delta(
            finance_id=finance_id,
            delta_office=office_delta,
            delta_owner=owner_delta,
            db=db,
            source_description=f"Deposit given: {amt}"
        )
        return -amt, -amt, 0


def _apply_deposit_interest_no_propagation(
    db: Session, finance_id: int, on_date: date, amount: int
) -> Tuple[int, int, int]:
    """
    Interest payment is an OUT flow - HYBRID APPROACH:
    - PRESERVE: Update rollup.deposit_interest for business tracking
    - CHANGED: Use AmountInHandService for amount_in_hand/office tracking (not rollup)
    Returns (aih_delta, office_delta, owner_delta)
    """
    amt = int(amount or 0)

    # PRESERVE: Update rollup business logic for deposit interest tracking
    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)
    row.deposit_interest += amt

    # CHANGED: Use AmountInHandService for amount_in_hand tracking (not rollup.amount_in_hand/office)
    office_delta = -amt  # Money goes out from office
    owner_delta = 0
    AmountInHandService.apply_transaction_delta(
        finance_id=finance_id,
        delta_office=office_delta,
        delta_owner=owner_delta,
        db=db,
        source_description=f"Deposit interest paid: {amt}"
    )
    return -amt, -amt, 0


def _apply_deposit_interest_received_no_propagation(
    db: Session, finance_id: int, on_date: date, amount: int
) -> Tuple[int, int, int]:
    """
    Interest received is an IN flow - HYBRID APPROACH:
    - PRESERVE: Update rollup.deposit_interest_received for business tracking
    - CHANGED: Use AmountInHandService for amount_in_hand/office tracking (not rollup)
    Returns (aih_delta, office_delta, owner_delta)
    """
    amt = int(amount or 0)

    # PRESERVE: Update rollup business logic for deposit interest received tracking
    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)
    row.deposit_interest_received += amt  # Use column for received interest

    # CHANGED: Use AmountInHandService for amount_in_hand tracking (not rollup.amount_in_hand/office)
    office_delta = amt  # Money comes in to office
    owner_delta = 0
    AmountInHandService.apply_transaction_delta(
        finance_id=finance_id,
        delta_office=office_delta,
        delta_owner=owner_delta,
        db=db,
        source_description=f"Deposit interest received: {amt}"
    )
    return amt, amt, 0


def _apply_deposit_interest_by_type(
    db: Session, finance_id: int, on_date: date, amount: int, deposit_type: str
) -> Tuple[int, int, int]:
    """
    Apply deposit interest based on deposit type:
    - 'give' type: Interest received (increases amount_in_hand)
    - 'get' type: Interest paid (decreases amount_in_hand)
    """
    if deposit_type == "give":
        return _apply_deposit_interest_received_no_propagation(db, finance_id, on_date, amount)
    else:
        return _apply_deposit_interest_no_propagation(db, finance_id, on_date, amount)


def _next_due_date(start: date, last: Optional[date], freq: str) -> date:
    base = (last or start)
    if freq == 'yearly':
        try:
            return base.replace(year=base.year + 1)
        except ValueError:
            # Handle Feb 29
            return base + timedelta(days=365)
    # monthly
    m = base.month + 1
    y = base.year + (1 if m > 12 else 0)
    m = 1 if m > 12 else m
    d = base.day
    # Slightly adjust rule per product: next day of month per spec (15 -> 16)
    d = min(d + 1, 28)  # cap to avoid invalid dates
    try:
        return date(y, m, d)
    except ValueError:
        return base + timedelta(days=31)


# ─────────────────────────────────────────────
#                     ADD
# ─────────────────────────────────────────────

@router.post("/add", response_model=AddDepositResponse)
def add_deposit(payload: DepositAddIn, db: Session = Depends(get_db)):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("DEPOSITS: add request finance_id=%s finance_name=%s", payload.finance_id, finance_name)

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")
        if payload.kind not in ("get", "give"):
            raise HTTPException(status_code=400, detail="Invalid kind")
        if payload.frequency not in ("monthly", "yearly"):
            raise HTTPException(status_code=400, detail="Invalid frequency")

        pm = _to_paymode_enum(payload.pay_mode)

        dep = Deposit(
            finance_id=payload.finance_id,
            dp_name=payload.dp_name.strip(),
            kind=payload.kind,
            amount=int(payload.amount),
            interest_amount=int(payload.interest_amount or 0),
            start_date=payload.start_date,
            frequency=payload.frequency,
            status=DepositStatus.active,
            note=payload.note,
        )
        db.add(dep)
        db.flush()

        # Ledger row
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id=payload.finance_id,
            txn_group=txn_group,
            txn_date=payload.start_date,
            created_at=datetime.now(),
            direction=Direction.IN if payload.kind == 'get' else Direction.OUT,
            amount=int(payload.amount),
            source="deposit received" if payload.kind == 'get' else "deposit given",
            ref_id=dep.id,
            customer_id=None,
            note=payload.dp_name,
            collector=Collector.office,
            pay_mode=pm,
            office_amount=int(payload.amount) if payload.kind == 'get' else 0,
            owner_amount=0 if payload.kind == 'get' else int(payload.amount),
        ))

        # Rollup for the day
        aih_d, off_d, own_d = _apply_deposit_change_no_propagation(
            db, payload.finance_id, payload.start_date, int(payload.amount), payload.kind
        )
        # REMOVED: No longer need propagation - AmountInHandService handles real-time balance directly

        db.commit()
        return AddDepositResponse(status=200, message="Deposit added successfully")
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        print("exc",exc)
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                   EDIT/DELETE
# ─────────────────────────────────────────────

@router.put("/edit/{deposit_id}", response_model=EditDepositResponse)
async def edit_deposit(
    deposit_id: int,
    payload: DepositEditIn,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id

        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")
        if payload.frequency not in ("monthly", "yearly"):
            raise HTTPException(status_code=400, detail="Invalid frequency")

        finance_id = int(dep.finance_id)

        # Find existing ledger transactions for this deposit
        rows = (
            db.query(LedgerTxn)
            .filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == deposit_id,
                or_(LedgerTxn.source == "deposit received", LedgerTxn.source == "deposit given"),
            )
            .all()
        )

        # Get old values from ledger if available, otherwise from deposit record
        if rows:
            o_amt = int(rows[0].amount or 0)
            o_dt = rows[0].txn_date
            o_kind = 'get' if rows[0].direction == Direction.IN else 'give'
            o_group = rows[0].txn_group
            pm = rows[0].pay_mode
        else:
            # Fallback to deposit record
            o_amt = int(dep.amount or 0)
            o_dt = dep.start_date
            o_kind = dep.kind
            o_group = None
            pm = PayMode.cash

        n_amt = int(payload.amount)
        n_dt = payload.start_date  # Use new start_date from payload
        n_kind = dep.kind      # Keep existing kind

        # Reverse old effect
        aih_d1, off_d1, own_d1 = _apply_deposit_change_no_propagation(db, finance_id, o_dt, o_amt, 'give' if o_kind == 'get' else 'get')
        # Apply new effect
        aih_d2, off_d2, own_d2 = _apply_deposit_change_no_propagation(db, finance_id, n_dt, n_amt, n_kind)

        # No manual propagation needed - AmountInHandService handles real-time balance

        # Delete old ledger transactions for this deposit
        if rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == deposit_id,
                or_(LedgerTxn.source == "deposit received", LedgerTxn.source == "deposit given"),
            ).delete(synchronize_session=False)

        # Create new ledger transaction with preserved or new txn_group
        new_group = int(o_group or int(datetime.now().strftime("%Y%m%d%H%M%S")))
        db.add(LedgerTxn(
            finance_id=finance_id,
            txn_group=new_group,
            txn_date=n_dt,
            created_at=datetime.now(),
            direction=Direction.IN if n_kind == 'get' else Direction.OUT,
            amount=int(n_amt),
            source="deposit received" if n_kind == 'get' else "deposit given",
            ref_id=deposit_id,
            customer_id=None,
            note=payload.dp_name,
            collector=Collector.office,
            pay_mode=pm,
            office_amount=int(n_amt) if n_kind == 'get' else 0,
            owner_amount=0 if n_kind == 'get' else int(n_amt),
        ))

        # Update record
        dep.dp_name = payload.dp_name.strip()
        dep.amount = n_amt
        dep.interest_amount = int(payload.interest_amount or 0)
        dep.frequency = payload.frequency
        dep.start_date = n_dt
        # Keep existing: kind, note
        db.add(dep)

        db.commit()
        return EditDepositResponse(status=200, message="Deposit edited successfully")
    except HTTPException:
        raise
    except Exception as exc:
        print("error is",exc)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.delete("/delete", response_model=DeleteDepositResponse)
def delete_deposit(deposit_id: int, finance_id: int = Query(...), db: Session = Depends(get_db)):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")
        if int(dep.finance_id) != int(finance_id):
            raise HTTPException(status_code=400, detail="Finance mismatch")

        # Read existing ledger transactions for this deposit
        deposit_ledger_rows = (
            db.query(LedgerTxn)
            .filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == deposit_id,
                or_(LedgerTxn.source == "deposit received", LedgerTxn.source == "deposit given"),
            )
            .all()
        )

        # Get deposit values from ledger if available, otherwise from deposit record
        if deposit_ledger_rows:
            o_amt = int(deposit_ledger_rows[0].amount or 0)
            o_dt = deposit_ledger_rows[0].txn_date
            o_kind = 'get' if deposit_ledger_rows[0].direction == Direction.IN else 'give'
        else:
            # Fallback to deposit record
            o_amt = int(dep.amount or 0)
            o_dt = dep.start_date
            o_kind = dep.kind

        # Get all interest entries before deleting to reverse their effects
        interests = (
            db.query(DepositInterest)
            .filter(DepositInterest.deposit_id == deposit_id)
            .all()
        )

        # Reverse all interest effects first
        for interest in interests:
            # Reverse interest using deposit type
            _apply_deposit_interest_by_type(
                db, finance_id, interest.txn_date, -int(interest.amount or 0), o_kind
            )

        # Reverse principal effect
        _apply_deposit_change_no_propagation(
            db, finance_id, o_dt, o_amt, 'give' if o_kind == 'get' else 'get'
        )
        # No manual propagation needed - AmountInHandService handles real-time balance

        # Delete deposit principal ledger rows
        db.query(LedgerTxn).filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == deposit_id,
            or_(LedgerTxn.source == "deposit received", LedgerTxn.source == "deposit given"),
        ).delete(synchronize_session=False)

        # Delete interest ledger rows (ref_id points to interest.id)
        # Handle both "deposit interest" (for 'get' deposits) and "deposit interest received" (for 'give' deposits)
        for interest in interests:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == interest.id,
                or_(LedgerTxn.source == "deposit interest", LedgerTxn.source == "deposit interest received"),
            ).delete(synchronize_session=False)

        # Delete interests and deposit
        db.query(DepositInterest).filter(DepositInterest.deposit_id == deposit_id).delete(synchronize_session=False)
        db.delete(dep)

        db.commit()
        return DeleteDepositResponse(status=200, message="Deposit deleted successfully")
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                      VIEW
# ─────────────────────────────────────────────

@router.get("/list", response_model=DepositListResponse)
def list_deposits(
    finance_id: int = Query(...),
    q: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("DEPOSITS: list request finance_id=%s finance_name=%s", finance_id, finance_name)

        query = db.query(Deposit).filter(Deposit.finance_id == finance_id)
        if q:
            query = query.filter(Deposit.dp_name.ilike(f"%{q}%"))
        if status in ("active", "closed"):
            query = query.filter(Deposit.status == DepositStatus(status))
        items = query.order_by(Deposit.start_date.desc(), Deposit.id.desc()).all()
        out = [
            {
                "id": d.id,
                "finance_id": d.finance_id,
                "dp_name": d.dp_name,
                "kind": d.kind,
                "amount": int(d.amount or 0),
                "interest_amount": int(d.interest_amount or 0),
                "start_date": d.start_date,
                "frequency": d.frequency,
                "status": d.status.value,
                "note": d.note,
            }
            for d in items
        ]
        return {"status": 200, "data": {"items": out, "count": len(out)}}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.get("/upcoming", response_model=DepositListResponse)
def upcoming_commitments(
    finance_id: int = Query(...),
    limit: int = Query(100, le=200),
    db: Session = Depends(get_db),
):
    try:
        # Show future commitments for ACTIVE deposits only
        items = (
            db.query(Deposit)
            .filter(Deposit.finance_id == finance_id, Deposit.status == DepositStatus.active)
            .all()
        )

        today = date.today()
        end_of_year = date(today.year, 12, 31)
        upcoming: List[Dict[str, Any]] = []

        for d in items:
            # Simple date generation - start from today and generate monthly/yearly dates
            if d.frequency == 'monthly':
                # Generate monthly dates from today till end of year
                current = today.replace(day=min(d.start_date.day, 28))  # Safe day
                while current <= end_of_year:
                    if current >= today:
                        upcoming.append({
                            "id": d.id,
                            "dp_name": d.dp_name,
                            "kind": d.kind,
                            "principal_amount": int(d.amount),
                            "interest_amount": int(d.interest_amount or 0),
                            "next_due_date": current,
                            "frequency": d.frequency,
                            "status": d.status.value
                        })
                    # Next month
                    if current.month == 12:
                        current = current.replace(year=current.year + 1, month=1)
                    else:
                        current = current.replace(month=current.month + 1)
            else:
                # Yearly - just one entry
                yearly_date = date(today.year, d.start_date.month, min(d.start_date.day, 28))
                if yearly_date >= today:
                    upcoming.append({
                        "id": d.id,
                        "dp_name": d.dp_name,
                        "kind": d.kind,
                        "principal_amount": int(d.amount),
                        "interest_amount": int(d.interest_amount or 0),
                        "next_due_date": yearly_date,
                        "frequency": d.frequency,
                        "status": d.status.value
                    })

        upcoming.sort(key=lambda x: x["next_due_date"])
        return {"status": 200, "data": {"items": upcoming[:limit], "count": len(upcoming)}}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.get("/commitments/summary")
def commitment_summary(
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Get monthly and yearly commitment summaries"""
    try:
        items = (
            db.query(Deposit)
            .filter(Deposit.finance_id == finance_id, Deposit.status == DepositStatus.active)
            .all()
        )

        today = date.today()
        this_month_start = date(today.year, today.month, 1)
        next_month = this_month_start.replace(month=this_month_start.month % 12 + 1) if this_month_start.month < 12 else this_month_start.replace(year=this_month_start.year + 1, month=1)
        end_of_year = date(today.year, 12, 31)

        # Get all paid interests
        paid_interests = (
            db.query(DepositInterest)
            .join(Deposit)
            .filter(Deposit.finance_id == finance_id, Deposit.status == DepositStatus.active)
            .all()
        )

        # Calculate this month totals
        this_month_due = 0
        this_month_paid = 0

        # Calculate this year totals
        this_year_due = 0
        this_year_paid = 0

        # Calculate due amounts for each deposit
        for d in items:
            # Use interest_amount if set, otherwise use a percentage of principal as fallback
            interest_amt = int(d.interest_amount or 0)
            if interest_amt == 0:
                # Fallback: use 2% of principal amount as monthly interest
                fallback_rate = 0.02 if d.frequency == 'monthly' else 0.20  # 2% monthly, 20% yearly
                interest_amt = int(d.amount * fallback_rate)

            current_date = d.start_date
            while current_date <= end_of_year:
                next_due = _next_due_date(d.start_date, current_date if current_date != d.start_date else d.last_interest_date, d.frequency)
                if next_due > end_of_year:
                    break

                # This year total
                this_year_due += interest_amt

                # This month total
                if this_month_start <= next_due < next_month:
                    this_month_due += interest_amt

                current_date = next_due

        # Calculate paid amounts
        for interest in paid_interests:
            # This year paid
            if interest.txn_date.year == today.year:
                this_year_paid += interest.amount

            # This month paid
            if this_month_start <= interest.txn_date < next_month:
                this_month_paid += interest.amount

        return {
            "status": 200,
            "data": {
                "this_month": {
                    "due": this_month_due,
                    "paid": this_month_paid,
                    "pending": this_month_due - this_month_paid
                },
                "this_year": {
                    "due": this_year_due,
                    "paid": this_year_paid,
                    "pending": this_year_due - this_year_paid
                }
            }
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


# ─────────────────────────────────────────────
#                  INTEREST + CLOSE
# ─────────────────────────────────────────────

@router.post("/{deposit_id}/interest/add")
async def add_interest(
    deposit_id: int,
    payload: InterestAddIn,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id
        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        pm = _to_paymode_enum(payload.pay_mode)

        interest = DepositInterest(
            deposit_id=deposit_id,
            finance_id=int(dep.finance_id),
            amount=int(payload.amount),
            txn_date=payload.txn_date,
            pay_mode=pm,
            note=payload.note,
        )
        db.add(interest)
        db.flush()

        # Ledger direction based on deposit type
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))

        # For deposits given ('give'): interest received = IN direction, increases amount in hand
        # For deposits received ('get'): interest paid = OUT direction, decreases amount in hand
        direction = Direction.IN if dep.kind == "give" else Direction.OUT
        source = "deposit interest received" if dep.kind == "give" else "deposit interest"

        db.add(LedgerTxn(
            finance_id=dep.finance_id,
            txn_group=txn_group,
            txn_date=payload.txn_date,
            created_at=datetime.now(),
            direction=direction,
            amount=int(payload.amount),
            source=source,
            ref_id=interest.id,  # Use interest.id instead of deposit_id
            customer_id=None,
            note=dep.dp_name,
            collector=Collector.office,
            pay_mode=pm,
            office_amount=int(payload.amount),
            owner_amount=0,
        ))

        # Apply rollup based on deposit type
        aih_d, off_d, own_d = _apply_deposit_interest_by_type(
            db, dep.finance_id, payload.txn_date, int(payload.amount), dep.kind
        )
        # No manual propagation needed - AmountInHandService handles real-time balance

        # Update last interest date
        dep.last_interest_date = payload.txn_date
        db.add(dep)

        db.commit()
        return {"status": 200, "message": "Interest added"}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        print("error",exc)
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.put("/{deposit_id}/interest/edit/{interest_id}")
async def edit_interest(
    deposit_id: int,
    interest_id: int,
    payload: InterestEditIn,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id
        i = db.get(DepositInterest, interest_id)
        if not i or i.deposit_id != int(deposit_id):
            raise HTTPException(status_code=404, detail="Interest not found")
        if payload.amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be > 0")

        # Reverse old effect and apply new effect based on deposit type
        aih_d1, off_d1, own_d1 = _apply_deposit_interest_by_type(
            db, dep.finance_id, i.txn_date, -int(i.amount or 0), dep.kind
        )
        aih_d2, off_d2, own_d2 = _apply_deposit_interest_by_type(
            db, dep.finance_id, payload.txn_date, int(payload.amount), dep.kind
        )
        # No manual propagation needed - AmountInHandService handles real-time balance

        # Delete old ledger transactions for this specific interest (by ref_id = interest_id)
        old_ledger_rows = (
            db.query(LedgerTxn)
            .filter(
                LedgerTxn.finance_id == dep.finance_id,
                LedgerTxn.ref_id == interest_id,
                LedgerTxn.source == "deposit interest",
            )
            .all()
        )

        if old_ledger_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == dep.finance_id,
                LedgerTxn.ref_id == interest_id,
                LedgerTxn.source == "deposit interest",
            ).delete(synchronize_session=False)

        # Update interest row
        i.amount = int(payload.amount)
        i.txn_date = payload.txn_date
        i.pay_mode = _to_paymode_enum(payload.pay_mode)
        i.note = payload.note
        db.add(i)

        # Create new ledger transaction for the updated interest based on deposit type
        new_group = old_ledger_rows[0].txn_group if old_ledger_rows else int(datetime.now().strftime("%Y%m%d%H%M%S"))
        direction = Direction.IN if dep.kind == "give" else Direction.OUT
        source = "deposit interest received" if dep.kind == "give" else "deposit interest"

        db.add(LedgerTxn(
            finance_id=dep.finance_id,
            txn_group=new_group,
            txn_date=payload.txn_date,
            created_at=datetime.now(),
            direction=direction,
            amount=int(payload.amount),
            source=source,
            ref_id=interest_id,  # Use interest_id as ref_id
            customer_id=None,
            note=dep.dp_name,
            collector=Collector.office,
            pay_mode=_to_paymode_enum(payload.pay_mode),
            office_amount=int(payload.amount),
            owner_amount=0,
        ))

        db.commit()
        return {"status": 200, "message": "Interest edited"}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.delete("/{deposit_id}/interest/delete")
async def delete_interest(
    deposit_id: int,
    interest_id: int = Query(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id
        i = db.get(DepositInterest, interest_id)
        if not i or i.deposit_id != int(deposit_id):
            raise HTTPException(status_code=404, detail="Interest not found")

        # Reverse rollup based on deposit type
        aih_d, off_d, own_d = _apply_deposit_interest_by_type(
            db, dep.finance_id, i.txn_date, -int(i.amount or 0), dep.kind
        )
        # No manual propagation needed - AmountInHandService handles real-time balance

        # Delete ledger transactions for this specific interest (by ref_id = interest_id)
        # Handle both source types: "deposit interest" and "deposit interest received"
        source_filter = "deposit interest received" if dep.kind == "give" else "deposit interest"

        ledger_rows = (
            db.query(LedgerTxn)
            .filter(
                LedgerTxn.finance_id == dep.finance_id,
                LedgerTxn.ref_id == interest_id,
                LedgerTxn.source == source_filter,
            )
            .all()
        )

        if ledger_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == dep.finance_id,
                LedgerTxn.ref_id == interest_id,
                LedgerTxn.source == source_filter,
            ).delete(synchronize_session=False)

        # Delete the interest record
        db.delete(i)

        db.commit()
        return {"status": 200, "message": "Interest deleted"}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")



@router.post("/{deposit_id}/close", response_model=CloseDepositResponse)
async def close_deposit(
    deposit_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id
        if dep.status == DepositStatus.closed:
            raise HTTPException(status_code=400, detail="Deposit already closed")

        finance_id = int(dep.finance_id)
        amount = int(dep.amount or 0)
        today = date.today()

        # For 'get' deposits: we received money, now we return it (OUT)
        # For 'give' deposits: we gave money, now we get it back (IN)
        if dep.kind == 'get':
            direction = Direction.OUT
            source = "deposit closed - returned"
            # Money going out: reduce amount_in_hand, reduce office
            aih_delta = -amount
            office_delta = -amount
            owner_delta = 0
        else:  # 'give'
            direction = Direction.IN
            source = "deposit closed - recovered"
            # Money coming in: increase amount_in_hand, increase office
            aih_delta = amount
            office_delta = amount
            owner_delta = 0

        # Create ledger transaction for deposit closure
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id=finance_id,
            txn_group=txn_group,
            txn_date=today,
            created_at=datetime.now(),
            direction=direction,
            amount=amount,
            source=source,
            ref_id=deposit_id,
            customer_id=None,
            note=f"Closed deposit: {dep.dp_name}",
            collector=Collector.office,
            pay_mode=PayMode.cash,
            office_amount=amount if dep.kind == 'give' else 0,
            owner_amount=0 if dep.kind == 'give' else amount,
        ))

        # Apply amount in hand changes via AmountInHandService
        AmountInHandService.apply_transaction_delta(
            finance_id=finance_id,
            delta_office=office_delta,
            delta_owner=owner_delta,
            db=db,
            source_description=f"Deposit closed: {dep.dp_name} ({dep.kind})"
        )
        # No manual propagation needed - AmountInHandService handles real-time balance

        # Update deposit status
        dep.status = DepositStatus.closed
        db.add(dep)

        db.commit()
        return CloseDepositResponse(status=200, message="Deposit closed successfully")
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


@router.get("/details/{deposit_id}")
async def deposit_details(
    deposit_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    try:
        dep = db.get(Deposit, deposit_id)
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")

        # Verify user has access to this deposit's finance_id
        ints = (
            db.query(DepositInterest)
            .filter(DepositInterest.deposit_id == deposit_id)
            .order_by(DepositInterest.txn_date.desc(), DepositInterest.id.desc())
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
                    "start_date": dep.start_date,
                    "frequency": dep.frequency,
                    "status": dep.status.value,
                    "last_interest_date": dep.last_interest_date,
                },
                "interests": [
                    {
                        "id": i.id,
                        "amount": int(i.amount or 0),
                        "txn_date": i.txn_date,
                        "note": i.note,
                    }
                    for i in ints
                ],
            },
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")


class DepositSummaryResponse(BaseModel):
    status: int
    data: Dict[str, Any]


@router.get("/summary")
def deposit_summary(finance_id: int, db: Session = Depends(get_db)):
    """
    Get deposit summary statistics:
    - Total deposits (active deposits principal amount)
    - Total interest paid (sum of all interest payments)
    - This month interest to be paid (sum of upcoming interest this month)
    - Interest paid this month (sum of interest paid this month)
    """
    try:
        from sqlalchemy import func, extract
        from datetime import date, datetime

        current_date = date.today()
        current_month = current_date.month
        current_year = current_date.year

        # 1. Totals by kind and overall
        total_received_deposit = db.query(func.sum(Deposit.amount)).filter(
            Deposit.finance_id == finance_id,
            Deposit.status == DepositStatus.active,
            Deposit.kind == 'get'
        ).scalar() or 0

        total_given_deposit = db.query(func.sum(Deposit.amount)).filter(
            Deposit.finance_id == finance_id,
            Deposit.status == DepositStatus.active,
            Deposit.kind == 'give'
        ).scalar() or 0

        total_deposits = (total_received_deposit or 0) + (total_given_deposit or 0)

        # 2. Total Interest Paid (sum of all interest payments)
        total_interest_paid = db.query(func.sum(DepositInterest.amount)).join(
            Deposit, DepositInterest.deposit_id == Deposit.id
        ).filter(
            Deposit.finance_id == finance_id
        ).scalar() or 0

        # 3. Interest paid this month
        interest_paid_this_month = db.query(func.sum(DepositInterest.amount)).join(
            Deposit, DepositInterest.deposit_id == Deposit.id
        ).filter(
            Deposit.finance_id == finance_id,
            extract('month', DepositInterest.txn_date) == current_month,
            extract('year', DepositInterest.txn_date) == current_year
        ).scalar() or 0

        # 4. This month interest to be paid (upcoming interest calculations)
        # Consider only 'get' deposits for outgoing interest due
        active_deposits = db.query(Deposit).filter(
            Deposit.finance_id == finance_id,
            Deposit.status == DepositStatus.active,
            Deposit.kind == 'get',
            Deposit.interest_amount > 0
        ).all()

        this_month_interest_due = 0
        for deposit in active_deposits:
            if not deposit.last_interest_date:
                # If no interest paid yet, calculate all overdue interest from start_date
                start_date = deposit.start_date
                if deposit.frequency == 'monthly':
                    # Calculate all months due from start till now
                    months_since_start = (current_year - start_date.year) * 12 + (current_month - start_date.month)
                    if months_since_start >= 1:
                        # All overdue months count
                        this_month_interest_due += deposit.interest_amount * months_since_start
                elif deposit.frequency == 'yearly':
                    # Calculate all years due from start till now
                    years_since_start = current_year - start_date.year
                    if years_since_start >= 1 and current_month >= start_date.month:
                        this_month_interest_due += deposit.interest_amount * years_since_start
                    elif years_since_start > 1:
                        this_month_interest_due += deposit.interest_amount * (years_since_start - 1)
            else:
                # Calculate overdue interest from last paid date
                last_date = deposit.last_interest_date
                if deposit.frequency == 'monthly':
                    # Calculate all months overdue from last payment
                    months_overdue = (current_year - last_date.year) * 12 + (current_month - last_date.month)
                    if months_overdue >= 1:
                        this_month_interest_due += deposit.interest_amount * months_overdue
                elif deposit.frequency == 'yearly':
                    # Calculate all years overdue from last payment
                    years_overdue = current_year - last_date.year
                    if years_overdue >= 1 and current_month >= last_date.month:
                        this_month_interest_due += deposit.interest_amount * years_overdue
                    elif years_overdue > 1:
                        this_month_interest_due += deposit.interest_amount * (years_overdue - 1)

        return DepositSummaryResponse(
            status=200,
            data={
                # Backward-compatible overall total
                "total_deposits": int(total_deposits),
                # New fields by kind for UI summary cards
                "total_received_deposit": int(total_received_deposit),
                "total_given_deposit": int(total_given_deposit),
                # Interest metrics
                "this_month_interest_due": int(this_month_interest_due),
                "interest_paid_this_month": int(interest_paid_this_month)
            }
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")
