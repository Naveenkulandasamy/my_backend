from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional, Dict, Any, Tuple
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import (
    LedgerTxn, RollupDaily, Direction, Collector, PayMode, Expense, Finance
)
from routes.owner.overall_financials import full_recompute_all_months
from services.amount_in_hand_service import AmountInHandService

router = APIRouter(prefix="/expenses", tags=["expenses"])
logger = logging.getLogger("routes.owner.expense")

# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class ExpenseAddIn(BaseModel):
    finance_id: int
    expense: int
    expense_type: str
    txn_date: date
    collector: str                   # "office" | "owner" | "both"
    pay_mode: Optional[str] = None
    office_amount: Optional[int] = None  # required when collector == "both"
    owner_amount:  Optional[int] = None  # required when collector == "both"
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

class ExpenseListResponse(BaseModel):
    status: int
    data: Dict[str, Any]

class AddExpenseResponse(BaseModel):
    status: int
    data: Dict[str, Any]  # {"expense": ExpenseOut, "txn_group": int}

class ExpenseEditIn(BaseModel):
    expense: int
    expense_type: str
    txn_date: date
    collector: str                   # "office" | "owner" | "both"
    pay_mode: Optional[str] = None
    office_amount: Optional[int] = None
    owner_amount:  Optional[int] = None
    note: Optional[str] = None

class EditExpenseResponse(BaseModel):
    status: int
    data: Dict[str, Any]  # {"expense": ExpenseOut}

class DeleteExpenseResponse(BaseModel):
    status: int
    data: Dict[str, Any]  # {"message": str}

# ─────────────────────────────────────────────
#              Internal helpers
# ─────────────────────────────────────────────

_NUM_FIELDS = (
    "loans", "dc", "principal", "interest", "penalty",
    "expense", "profit", "amount_in_hand",
    "office", "owner", "due", "new_cust", "closed_cust",
    "vehicle_bought", "vehicle_sold", "vehicle_expense",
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

def _latest_balances(db: Session, finance_id: int, before_date: date) -> Tuple[int, int, int]:
    """Return (amount_in_hand, office, owner) from the latest prior day; else zeros."""
    prev = (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < before_date)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )
    if not prev:
        return 0, 0, 0
    return int(prev.amount_in_hand or 0), int(prev.office or 0), int(prev.owner or 0)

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
    • Else (historical date): create with all zeros (no carry-forward).
    Also guards against duplicate inserts within the same session/transaction.
    """
    # NEW: avoid duplicate INSERTs for the same (finance_id, roll_date) within the same transaction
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
        aih0, off0, own0 = _latest_balances(db, finance_id, roll_date)

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=aih0, office=off0, owner=own0, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0
    )
    db.add(row)
    return row

def _to_collector_enum(s: str) -> Collector:
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector value")

def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode value")

def _validate_expense_split(collector: str, amt: int,
                            office_amount: Optional[int], owner_amount: Optional[int]) -> Tuple[int, int]:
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

def _find_expense_ledger_rows_by_ref(db: Session, finance_id: int, expense_id: int) -> List[LedgerTxn]:
    """Find all expense ledger rows that reference this expense id."""
    return (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == expense_id,
            LedgerTxn.direction == Direction.OUT,
            LedgerTxn.source == "expense",
        )
        .order_by(LedgerTxn.txn_id.asc())
        .all()
    )

def _summarize_expense_ledger_rows(rows: List[LedgerTxn]) -> Tuple[int, int, int, str, Optional[date], Optional[int]]:
    """
    Returns: (total_amt, office_total, owner_total, coll_str, txn_date, txn_group)
    We expect a single row for expense, but support multiple just in case.
    """
    if not rows:
        return 0, 0, 0, "office", None, None
    total = int(sum(int(r.amount or 0) for r in rows))
    office_total = int(sum(int(r.office_amount or 0) for r in rows))
    owner_total  = int(sum(int(r.owner_amount  or 0) for r in rows))
    if office_total > 0 and owner_total == 0:
        coll = "office"
    elif owner_total > 0 and office_total == 0:
        coll = "owner"
    elif office_total > 0 and owner_total > 0:
        coll = "both"
    else:
        coll = "office"
    txn_date  = rows[0].txn_date
    txn_group = rows[0].txn_group
    return total, office_total, owner_total, coll, txn_date, txn_group

# ─────────────────────────────────────────────
#     Low-level day application (NO propagation)
# ─────────────────────────────────────────────

def _apply_expense_business_rollup_only(
    db: Session,
    finance_id: int,
    on_date: date,
    delta_amt: int                 # +d to apply expense, -d to reverse
) -> None:
    """
    Apply EXPENSE delta to business rollup fields ONLY (expense and profit tracking)
    Does NOT touch amount_in_hand - that's handled separately
    """
    d = int(delta_amt or 0)
    if d == 0:
        return

    # Update rollup business logic for expense and profit tracking only
    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)

    row.expense += d        # Track expense amount
    row.profit -= d         # Expenses reduce profit

def _calculate_expense_amount_deltas(
    old_amt: int, new_amt: int,
    old_coll: str, new_coll: str,
    old_off: int, old_own: int,
    new_off: int, new_own: int
) -> Tuple[int, int]:
    """
    Calculate net amount in hand deltas for expense edit operation
    Returns: (net_office_delta, net_owner_delta)
    """
    # Calculate old deltas (what was applied before)
    if old_coll == "office":
        old_office_delta = -old_amt
        old_owner_delta = 0
    elif old_coll == "owner":
        old_office_delta = 0
        old_owner_delta = -old_amt
    elif old_coll == "both":
        old_office_delta = -old_off
        old_owner_delta = -old_own
    else:
        old_office_delta = -old_amt
        old_owner_delta = 0

    # Calculate new deltas (what should be applied now)
    if new_coll == "office":
        new_office_delta = -new_amt
        new_owner_delta = 0
    elif new_coll == "owner":
        new_office_delta = 0
        new_owner_delta = -new_amt
    elif new_coll == "both":
        new_office_delta = -new_off
        new_owner_delta = -new_own
    else:
        new_office_delta = -new_amt
        new_owner_delta = 0

    # Calculate NET change needed
    net_office_delta = new_office_delta - old_office_delta
    net_owner_delta = new_owner_delta - old_owner_delta

    return (net_office_delta, net_owner_delta)

@router.post("/add", response_model=AddExpenseResponse)
def add_expense(payload: ExpenseAddIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("EXPENSE: add request finance_id=%s finance_name=%s", payload.finance_id, finance_name)

        amt = int(payload.expense)
        if amt < 0:
            raise HTTPException(status_code=400, detail="Expense cannot be negative")

        office_amt, owner_amt = _validate_expense_split(payload.collector, amt, payload.office_amount, payload.owner_amount)
        collector_enum = _to_collector_enum(payload.collector)
        pay_mode_enum  = _to_paymode_enum(payload.pay_mode)

        # 1) Create Expense
        exp = Expense(
            finance_id=payload.finance_id,
            expense=amt,
            expense_type=payload.expense_type,
            txn_date=payload.txn_date,
            collector=payload.collector,
            office_amount=office_amt,
            owner_amount=owner_amt,
            note=payload.note,
        )
        db.add(exp)
        db.flush()  # to get exp.id

        # 2) Write LedgerTxn (OUT, expense) with ref_id = expense.id
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id=payload.finance_id,
            txn_group=txn_group,
            txn_date=payload.txn_date,
            created_at=datetime.now(),
            direction=Direction.OUT,
            amount=int(amt),
            source="expense",
            ref_id=exp.id,                 # ← link back to the expense
            customer_id=None,              # expense not tied to a customer
            note=payload.expense_type,
            collector=collector_enum,
            pay_mode=pay_mode_enum,
            office_amount=int(office_amt),
            owner_amount=int(owner_amt),
        ))

        # 3) Apply to business rollup and amount in hand separately
        _apply_expense_business_rollup_only(
            db, payload.finance_id, payload.txn_date, amt
        )

        # Calculate amount in hand deltas
        if payload.collector == "office":
            office_delta = -amt
            owner_delta = 0
        elif payload.collector == "owner":
            office_delta = 0
            owner_delta = -amt
        elif payload.collector == "both":
            office_delta = -office_amt
            owner_delta = -owner_amt
        else:
            office_delta = -amt
            owner_delta = 0

        # Apply amount in hand changes
        AmountInHandService.apply_transaction_delta(
            finance_id=payload.finance_id,
            delta_office=office_delta,
            delta_owner=owner_delta,
            db=db,
            source_description=f"Expense add: {amt} ({payload.collector})"
        )

        # REMOVED: No longer need propagation - AmountInHandService handles real-time balance directly

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)
        
        return AddExpenseResponse(
            status=200,
            data={
                "expense": ExpenseOut(
                    id=exp.id,
                    finance_id=exp.finance_id,
                    expense=exp.expense,
                    expense_type=exp.expense_type,
                    txn_date=exp.txn_date,
                    collector=str(exp.collector),
                    office_amount=int(exp.office_amount or 0),
                    owner_amount=int(exp.owner_amount or 0),
                    note=exp.note,
                ).dict(),
                "txn_group": txn_group,
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

@router.put("/edit", response_model=EditExpenseResponse)
def edit_expense(expense_id: int, payload: ExpenseEditIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    try:
        expense = db.get(Expense, expense_id)
        if not expense:
            raise HTTPException(status_code=404, detail="Expense not found")

        finance_id = int(expense.finance_id)

        # 1) Read OLD ledger rows by ref_id and summarize
        old_rows = _find_expense_ledger_rows_by_ref(db, finance_id, expense_id)
        o_amt, o_off, o_own, o_coll, o_dt, o_group = _summarize_expense_ledger_rows(old_rows)
        if o_dt is None:
            # fallback to stored expense data
            o_amt = int(expense.expense or 0)
            o_dt = expense.txn_date
            c = str(expense.collector)
            if c == "both":
                o_off, o_own, o_coll = int(expense.office_amount or 0), int(expense.owner_amount or 0), "both"
            elif c == "owner":
                o_off, o_own, o_coll = 0, o_amt, "owner"
            else:
                o_off, o_own, o_coll = o_amt, 0, "office"

        # 2) NEW values from payload
        n_amt = int(payload.expense)
        if n_amt < 0:
            raise HTTPException(status_code=400, detail="Expense cannot be negative")
        n_off, n_own = _validate_expense_split(payload.collector, n_amt, payload.office_amount, payload.owner_amount)
        n_coll = payload.collector
        n_dt   = payload.txn_date

        # Flags
        is_date_changed  = (n_dt != o_dt)
        is_amt_changed   = (n_amt != o_amt)
        is_split_changed = (n_coll != o_coll) or (n_coll == "both" and (n_off != o_off or n_own != o_own))

        latest = _latest_rollup_row(db, finance_id)
        latest_date = latest.roll_date if latest else None

        # Apply business logic changes to rollup
        if is_date_changed or is_amt_changed or is_split_changed:
            # Step 1: Remove old expense from old date
            _apply_expense_business_rollup_only(db, finance_id, o_dt, -o_amt)

            # Step 2: Add new expense to new date
            _apply_expense_business_rollup_only(db, finance_id, n_dt, n_amt)

            # Step 3: Calculate NET amount in hand change and apply ONCE
            net_office_delta, net_owner_delta = _calculate_expense_amount_deltas(
                o_amt, n_amt, o_coll, n_coll, o_off, o_own, n_off, n_own
            )

            # Apply net change to amount in hand (only if there's actual change)
            if net_office_delta != 0 or net_owner_delta != 0:
                AmountInHandService.apply_transaction_delta(
                    finance_id=finance_id,
                    delta_office=net_office_delta,
                    delta_owner=net_owner_delta,
                    db=db,
                    source_description=f"Expense edit: {o_amt}({o_coll}) -> {n_amt}({n_coll}), dates {o_dt} -> {n_dt}"
                )

        # else: nothing material changed → no rollup changes

        # Update Expense record (after rollup math)
        expense.expense = n_amt
        expense.expense_type = payload.expense_type
        expense.txn_date = n_dt
        expense.collector = n_coll
        expense.office_amount = n_off
        expense.owner_amount = n_own
        expense.note = payload.note
        db.add(expense)

        # Upsert ledger txn row(s) for this expense_id (by ref_id)
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == expense_id,
                LedgerTxn.direction == Direction.OUT,
                LedgerTxn.source == "expense",
            ).delete(synchronize_session=False)

        new_group = int(o_group or int(datetime.now().strftime("%Y%m%d%H%M%S")))
        db.add(LedgerTxn(
            finance_id=finance_id,
            txn_group=new_group,
            txn_date=n_dt,
            created_at=datetime.now(),
            direction=Direction.OUT,
            amount=int(n_amt),
            source="expense",
            ref_id=expense_id,
            customer_id=None,
            note=payload.expense_type,
            collector=_to_collector_enum(n_coll),
            pay_mode=_to_paymode_enum(payload.pay_mode),
            office_amount=int(n_off),
            owner_amount=int(n_own),
        ))

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={finance_id}")
        background_tasks.add_task(full_recompute_all_months, finance_id)
        
        return EditExpenseResponse(
            status=200,
            data={
                "expense": ExpenseOut(
                    id=expense.id,
                    finance_id=expense.finance_id,
                    expense=int(expense.expense or 0),
                    expense_type=expense.expense_type,
                    txn_date=expense.txn_date,
                    collector=str(expense.collector),
                    office_amount=int(expense.office_amount or 0),
                    owner_amount=int(expense.owner_amount or 0),
                    note=expense.note,
                ).dict()
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

@router.get("/suggestions")
def get_expense_suggestions(
    finance_id: int = Query(...),
    search: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Get expense type suggestions based on previously entered expense types"""
    try:
        # Query distinct expense types that start with the search term
        suggestions = (
            db.query(Expense.expense_type)
            .filter(
                Expense.finance_id == finance_id,
                Expense.expense_type.ilike(f"{search}%")
            )
            .distinct()
            .order_by(Expense.expense_type)
            .limit(10)  # Limit to 10 suggestions
            .all()
        )

        # Extract just the expense_type strings
        suggestion_list = [suggestion[0] for suggestion in suggestions]

        return {
            "status": 200,
            "data": {
                "suggestions": suggestion_list
            }
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

@router.get("/view", response_model=ExpenseListResponse)
def view_expenses(
    finance_id: int = Query(...),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("EXPENSE: view request finance_id=%s finance_name=%s", finance_id, finance_name)

        q = db.query(Expense).filter(Expense.finance_id == finance_id)
        if date_from:
            q = q.filter(Expense.txn_date >= date_from)
        if date_to:
            q = q.filter(Expense.txn_date <= date_to)
        q = q.order_by(Expense.txn_date.desc(), Expense.id.desc())
        items: List[Expense] = q.all()

        resp_items: List[ExpenseOut] = [
            ExpenseOut(
                id=e.id,
                finance_id=e.finance_id,
                expense=int(e.expense or 0),
                expense_type=e.expense_type,
                txn_date=e.txn_date,
                collector=str(e.collector),
                office_amount=int(e.office_amount or 0),
                owner_amount=int(e.owner_amount or 0),
                note=e.note,
            )
            for e in items
        ]

        total_exp = sum(int(e.expense or 0) for e in items)
        total_off = sum(int(e.office_amount or 0) for e in items)
        total_own = sum(int(e.owner_amount  or 0) for e in items)

        return ExpenseListResponse(
            status=200,
            data={
                "items": [i.dict() for i in resp_items],
                "summary": {
                    "count": len(items),
                    "total_expense": total_exp,
                    "total_office": total_off,
                    "total_owner": total_own,
                },
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

@router.delete("/delete", response_model=DeleteExpenseResponse)
def delete_expense(expense_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    try:
        expense = db.get(Expense, expense_id)
        if not expense:
            raise HTTPException(status_code=404, detail="Expense not found")

        finance_id = int(expense.finance_id)

        # 1) Read OLD ledger rows by ref_id and summarize
        old_rows = _find_expense_ledger_rows_by_ref(db, finance_id, expense_id)
        o_amt, o_off, o_own, o_coll, o_dt, _ = _summarize_expense_ledger_rows(old_rows)

        # Legacy fallback if no ledger rows
        if o_amt == 0:
            o_amt = int(expense.expense or 0)
            o_dt  = expense.txn_date
            c = str(expense.collector)
            if c == "both":
                o_off, o_own, o_coll = int(expense.office_amount or 0), int(expense.owner_amount or 0), "both"
            elif c == "owner":
                o_off, o_own, o_coll = 0, o_amt, "owner"
            else:
                o_off, o_own, o_coll = o_amt, 0, "office"

        # 2) Remove old effect from rollup and amount in hand
        if o_amt != 0 and o_dt is not None:
            # Remove from business rollup
            _apply_expense_business_rollup_only(db, finance_id, o_dt, -o_amt)

            # Calculate and reverse amount in hand changes
            if o_coll == "office":
                office_delta = o_amt  # Reverse: money comes back to office
                owner_delta = 0
            elif o_coll == "owner":
                office_delta = 0
                owner_delta = o_amt   # Reverse: money comes back to owner
            elif o_coll == "both":
                office_delta = o_off  # Reverse office share
                owner_delta = o_own   # Reverse owner share
            else:
                office_delta = o_amt
                owner_delta = 0

            # Apply reversed amount in hand changes
            AmountInHandService.apply_transaction_delta(
                finance_id=finance_id,
                delta_office=office_delta,
                delta_owner=owner_delta,
                db=db,
                source_description=f"Expense delete: -{o_amt} ({o_coll})"
            )

        # 3) Delete ledger rows for this expense (by ref_id)
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == finance_id,
                LedgerTxn.ref_id == expense_id,
                LedgerTxn.direction == Direction.OUT,
                LedgerTxn.source == "expense",
            ).delete(synchronize_session=False)

        # 4) Delete the expense
        db.delete(expense)

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={finance_id}")
        background_tasks.add_task(full_recompute_all_months, finance_id)
        
        return DeleteExpenseResponse(
            status=200,
            data={"message": f"Expense {expense_id} deleted successfully"}
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
