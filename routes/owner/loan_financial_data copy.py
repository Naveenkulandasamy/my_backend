# =========================
# view_loan_api.py  – last corrections
# =========================
from datetime import date,datetime
from typing import Optional
from decimal import Decimal
from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy import func, case, and_
from sqlalchemy.orm import Session
from pydantic import BaseModel
from database import get_db
from models import Loan, LoanSchedule, ScheduleStatus

router = APIRouter(prefix="/financial_data", tags=["LoanView"])
today = date.today()


def remain_all(ls: LoanSchedule) -> int:
    """principal + interest + penalty – what’s been paid"""
    return (
        ls.principal_due + ls.interest_due + ls.penalty
        - ls.principal_paid - ls.interest_paid
    )


def remain_pi(ls: LoanSchedule) -> int:            #  ← NEW helper  (no penalty)
    """remaining *core* instalment (P+I) – ignore penalty"""
    return (
        ls.principal_due + ls.interest_due
        - ls.principal_paid - ls.interest_paid
    )


@router.get("/get_data")
async def financial_data(
    loan_id: int ,
    db: Session = Depends(get_db),
):
    try:
        loan: Optional[Loan] = db.query(Loan).filter_by(loan_id=loan_id).first()
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        PENDING = ScheduleStatus.pending
        PAID    = ScheduleStatus.paid

        agg = (
            db.query(
                func.max(LoanSchedule.principal_due).label("total_pri_due"),
                func.max(LoanSchedule.interest_due).label("total_int_due"),
                func.max(LoanSchedule.principal_due + LoanSchedule.interest_due).label(
                    "due_per_month"
                ),
                # ── PAID section ────────────────────────────────────────────────
                func.sum(case((LoanSchedule.status != PENDING, 1), else_=0)).label(
                    "paid_dues"
                ),
                func.sum(
                    case(
                        (LoanSchedule.status != PENDING,
                        LoanSchedule.principal_paid + LoanSchedule.interest_paid + LoanSchedule.penalty),
                        else_=0,
                    )
                ).label("paid_amount"),
                func.sum(
                    case((LoanSchedule.status != PENDING, LoanSchedule.principal_paid), else_=0)
                ).label("paid_principal"),
                func.sum(
                    case((LoanSchedule.status != PENDING, LoanSchedule.interest_paid), else_=0)
                ).label("paid_interest"),
                func.sum(
                    case((LoanSchedule.status != PENDING, LoanSchedule.penalty), else_=0)
                ).label("paid_penalty"),
                # ── CURRENT pending (status=pending & due<=today) ──────────────
                func.sum(
                    case(
                        (and_(LoanSchedule.status == PENDING, LoanSchedule.due_date <= today), 1),
                        else_=0,
                    )
                ).label("pending_dues_today"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.due_date <= today,
                                 LoanSchedule.status != ScheduleStatus.paid),
                            remain_pi(LoanSchedule),
                        ),
                        else_=0,
                    )
                ).label("pending_amt_today"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.status == PENDING, LoanSchedule.due_date < today),
                            func.datediff(today, LoanSchedule.due_date),
                        ),
                        else_=0,
                    )
                ).label("late_days_pending"),
                # ── REMAINING (core instalment still unpaid, ignore penalty)
                func.sum(
                    case(
                        (
                            and_(remain_pi(LoanSchedule) > 0, LoanSchedule.status != PAID),
                            1,
                        ),
                        else_=0,
                    )
                ).label("remaining_dues"),
                func.sum(
                    LoanSchedule.principal_due - LoanSchedule.principal_paid
                ).label("remaining_principal"),
                func.sum(
                    LoanSchedule.interest_due - LoanSchedule.interest_paid
                ).label("remaining_interest"),
                func.sum(
                    (LoanSchedule.principal_due + LoanSchedule.interest_due)
                    - (LoanSchedule.principal_paid + LoanSchedule.interest_paid)
                ).label("remaining_amount"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.status == PENDING, LoanSchedule.due_date < today),
                            func.datediff(today, LoanSchedule.due_date),
                        ),
                        (
                            and_(
                                LoanSchedule.status != PENDING,
                                LoanSchedule.paid_date.isnot(None),
                                LoanSchedule.paid_date > LoanSchedule.due_date,
                            ),
                            func.datediff(LoanSchedule.paid_date, LoanSchedule.due_date),
                        ),
                        else_=0,
                    )
                ).label("late_days_total"),
                func.max(LoanSchedule.due_date).label("loan_end"),
                func.count(case((LoanSchedule.due_date <= today, 1))).label("actual_due_count"),
                func.count(
                    case(
                        (
                            and_(LoanSchedule.due_date <= today, LoanSchedule.status != PENDING),
                            1,
                        )
                    )
                ).label("actual_paid_due"),
            )
            .filter(LoanSchedule.loan_id == loan_id)
            .one()
        )

        # ── Assemble cards ───────────────────────────────────────────────────
        general_data = {
            "total_loan_amount": float(loan.loan_amount),
            "due_month": loan.term_months,
            "principal": float(agg.total_pri_due or 0),
            "interest": float(agg.total_int_due or 0),
            "dc": float(getattr(loan, "dc", 0) or 0),
            "due_amount_per_month": float(agg.due_per_month or 0),
            "status": loan.status,
        }

        paid_stats = {
            "paid_dues": int(agg.paid_dues or 0),
            "paid_amount": float(agg.paid_amount or 0),
            "paid_principal": float(agg.paid_principal or 0),
            "paid_interest": float(agg.paid_interest or 0),
            "paid_penalty": float(agg.paid_penalty or 0),
        }

        pending_stats = {
            "pending_dues": int(agg.pending_dues_today or 0),
            "pending_amount": float(agg.pending_amt_today or 0),
            "late_days": int(agg.late_days_pending or 0),
        }

        loan_closure = {
            "remaining_dues": int(agg.remaining_dues or 0),
            "remaining_amount": float(agg.remaining_amount or 0),
            "remaining_principal": float(agg.remaining_principal or 0),
            "remaining_interest": float(agg.remaining_interest or 0),
            "late_days": int(agg.late_days_total or 0),
            "loan_date": loan.balloon_date,
            "loan_end": agg.loan_end,
        }

        progress_card = {
            "actual_due_count": int(agg.actual_due_count or 0),
            "actual_paid_dues": int(agg.actual_paid_due or 0),
            "pending_dues": int((agg.actual_due_count or 0) - (agg.actual_paid_due or 0)),
        }

        response = {
            "status": 200,
            "data": {
                "general_data": general_data,
                "paid_stats": paid_stats,
                "pending_stats": pending_stats,
                "loan_closure": loan_closure,
                "progress_card": progress_card
            }
        }
        return response

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"{e}")


from datetime import date
from decimal import Decimal
from typing import Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Body
from pydantic import BaseModel
from sqlalchemy.orm import Session
from dateutil.relativedelta import relativedelta

from database import get_db
from models import (
    Loan, LoanSchedule, ScheduleStatus,
    LedgerTxn, RollupDaily, Direction, Collector, PayMode
)

from datetime import date
from decimal import Decimal
from typing import Optional, Tuple

from fastapi import Body, Depends, HTTPException
from pydantic import BaseModel
from dateutil.relativedelta import relativedelta
from sqlalchemy.orm import Session

# --- Assume the following enums / models already exist in your codebase ---
# from models import Loan, LoanSchedule, LedgerTxn, RollupDaily, ScheduleStatus, Direction, Collector, PayMode
# from deps import get_db

class LoanGeneralPatch(BaseModel):
    loan_id: int
    loan_amount: Optional[Decimal] = None   # disbursed amount ("principal")
    dc: Optional[int] = None                # document charge (fee income)
    due_month: Optional[int] = None
    due_principal: Optional[Decimal] = None
    due_interest: Optional[Decimal] = None
    loan_date: Optional[date] = None        # new origination date

    # only for split math storage on loan row
    collector: Optional[str] = None         # "office" | "owner" | "both"
    office_amount: Optional[int] = None     # required if collector == "both"
    owner_amount: Optional[int] = None
    pay_mode: Optional[str] = None          # defaults to cash

class ChangeLoanStatusRequest(BaseModel):
    loan_id: int
    status: str  # "active", "closed", "suspended", etc.


# ───────────────────────── helpers ─────────────────────────

_NUM_FIELDS = (
    "loans","dc","principal","interest","penalty","expense",
    "profit","amount_in_hand","office","owner","due",
    "new_cust","closed_cust","vehicle_bought","vehicle_sold","vehicle_expense"
)

def _zero_out_nulls(r: 'RollupDaily'):
    for f in _NUM_FIELDS:
        if getattr(r, f, None) is None:
            setattr(r, f, 0)

def _ensure_rollup(db: Session, finance_id: int, roll_date: date, *, carry_forward: bool) -> 'RollupDaily':
    # NEW: avoid duplicate INSERTs for the same (finance_id, roll_date) within the same transaction
    try:
        # look for a pending RollupDaily already added in this session (not flushed yet)
        for obj in getattr(db, "new", set()):
            if isinstance(obj, RollupDaily) and obj.finance_id == finance_id and obj.roll_date == roll_date:
                _zero_out_nulls(obj)
                return obj
    except Exception:
        # if Session.new isn't available/iterable, just continue
        pass

    # existing behavior
    row = db.get(RollupDaily, (finance_id, roll_date))
    if row:
        _zero_out_nulls(row)
        return row

    if carry_forward:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        prev_amt = int(prev.amount_in_hand) if prev else 0
        prev_office = int(prev.office) if prev else 0
        prev_owner  = int(prev.owner) if prev else 0
    else:
        prev_amt = 0
        prev_office = 0
        prev_owner  = 0

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=prev_amt, office=prev_office, owner=prev_owner, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row

def _to_collector_enum(s: Optional[str]) -> 'Collector':
    if not s:
        return Collector.office
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector (office|owner|both)")


def _to_paymode_enum(s: Optional[str]) -> 'PayMode':
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode")


def _split_net(collector: 'Collector', net: int,
               office_amount: Optional[int], owner_amount: Optional[int]) -> Tuple[int, int]:
    if collector == Collector.office:
        return net, 0
    if collector == Collector.owner:
        return 0, net
    if office_amount is None or owner_amount is None:
        half = net // 2
        return half, net - half
    o, w = int(office_amount), int(owner_amount)
    if o + w != net:
        raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal net (loan_amount - dc)")
    return o, w


def _get_existing_loan_ledger_rows(db: Session, finance_id: int, loan_id: int):
    loan_row = (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == loan_id,
            LedgerTxn.source == "loan",
            LedgerTxn.direction == Direction.OUT,
        )
        .first()
    )
    dc_row = (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == loan_id,
            LedgerTxn.source == "dc",
            LedgerTxn.direction == Direction.IN,
        )
        .first()
    )
    return loan_row, dc_row


# ── Row-local rollup math ─────────────────────────

def _rollback_origination(db: Session, finance_id: int, on_date: date,
                          old_loan_amt: int, old_dc_amt: int,
                          office_net: int, owner_net: int) -> Tuple[int,int,int]:
    """Reverse old effect only in that row. Return delta tuple for (aih, office, owner)."""
    net = int(old_loan_amt) - int(old_dc_amt)
    row = _ensure_rollup(db, finance_id, on_date, carry_forward=(on_date == date.today()))

    # compute rollback deltas
    delta_aih = +net
    delta_off = +int(office_net)
    delta_own = +int(owner_net)

    row.loans  -= int(old_loan_amt)
    row.dc     -= int(old_dc_amt)
    row.profit -= int(old_dc_amt)
    row.amount_in_hand += delta_aih
    row.office += delta_off
    row.owner  += delta_own

    return delta_aih, delta_off, delta_own


def _apply_origination(db: Session, finance_id: int, on_date: date,
                       new_loan_amt: int, new_dc_amt: int,
                       office_net: int, owner_net: int) -> Tuple[int,int,int]:
    """Apply new effect only in that row. Return delta tuple for (aih, office, owner)."""
    net = int(new_loan_amt) - int(new_dc_amt)
    row = _ensure_rollup(db, finance_id, on_date, carry_forward=(on_date == date.today()))

    # compute apply deltas
    delta_aih = -net
    delta_off = -int(office_net)
    delta_own = -int(owner_net)

    row.loans  += int(new_loan_amt)
    row.dc     += int(new_dc_amt)
    row.profit += int(new_dc_amt)
    row.amount_in_hand += delta_aih
    row.office += delta_off
    row.owner  += delta_own

    return delta_aih, delta_off, delta_own


def _latest_rollup_row(db: Session, finance_id: int) -> Optional['RollupDaily']:
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )


# ───────────────────────── endpoint ─────────────────────────

@router.put("/edit_general")
async def edit_general(
    payload: LoanGeneralPatch = Body(...),
    db: Session = Depends(get_db),
):
    loan: Loan | None = db.query(Loan).filter_by(loan_id=payload.loan_id).first()
    if loan is None:
        raise HTTPException(404, "Loan not found")
    if not loan.customer or not loan.customer.finance_id:
        raise HTTPException(400, "Loan missing finance context")
    finance_id = int(loan.customer.finance_id)

    loan_row, dc_row = _get_existing_loan_ledger_rows(db, finance_id, loan.loan_id)
    if loan_row is None:
        raise HTTPException(400, "Ledger row 'loan' (OUT) not found")

    # Existing values
    old_loan_amt = int(loan_row.amount or 0)
    old_dc_amt   = int(dc_row.amount or 0) if dc_row else 0
    old_date     = loan_row.txn_date or loan.balloon_date or date.today()

    # Old split/net
    old_net = max(0, old_loan_amt - old_dc_amt)
    if int(loan_row.office_amount or 0) + int(loan_row.owner_amount or 0) == old_net:
        old_off_net = int(loan_row.office_amount or 0)
        old_own_net = int(loan_row.owner_amount or 0)
        old_coll_enum = loan_row.collector or Collector.office
    else:
        old_coll_enum = loan_row.collector or Collector.office
        tmp_off, tmp_own = _split_net(old_coll_enum, old_net, None, None)
        old_off_net, old_own_net = tmp_off, tmp_own

    # Requested/new state (may be same as old)
    new_loan_amt = int(payload.loan_amount) if payload.loan_amount is not None else old_loan_amt
    new_dc_amt   = int(payload.dc)          if payload.dc is not None          else old_dc_amt
    new_date     = payload.loan_date if payload.loan_date is not None else old_date

    new_coll_enum = _to_collector_enum(payload.collector) if payload.collector else (loan_row.collector or Collector.office)

    # Splits based on requested state
    new_net = max(0, new_loan_amt - new_dc_amt)
    if new_coll_enum == Collector.both:
        req_off_net, req_own_net = _split_net(new_coll_enum, new_net, payload.office_amount, payload.owner_amount)
    else:
        req_off_net, req_own_net = _split_net(new_coll_enum, new_net, None, None)

    # Bookkeeping flags
    is_date_changed = (payload.loan_date is not None) and (new_date != old_date)
    is_amt_changed  = (
        (payload.loan_amount is not None and new_loan_amt != old_loan_amt) or
        (payload.dc is not None and new_dc_amt != old_dc_amt)
    )
    is_split_changed = (
        payload.collector is not None and new_coll_enum != old_coll_enum
    ) or (
        new_coll_enum == Collector.both and (payload.office_amount is not None or payload.owner_amount is not None)
    )

    # Latest row (for propagation rules)
    latest_row = _latest_rollup_row(db, finance_id)
    latest_date = latest_row.roll_date if latest_row else None

    # Prepare final split for ledger rows
    final_off_net = None
    final_own_net = None

    # ─────────────────────────────────────────────────────────────────────────────
    # DATE CHANGE ONLY → Shift old->new with OLD P/I, adjust new_cust, NEVER change latest aih/office/owner
    # ─────────────────────────────────────────────────────────────────────────────
    if is_date_changed and not (is_amt_changed or is_split_changed):
        # Use old split unless collector explicitly changed, in which case recompute split on SAME net
        shift_off_net = old_off_net
        shift_own_net = old_own_net
        if payload.collector is not None:
            same_net = old_net
            if new_coll_enum == Collector.both:
                shift_off_net, shift_own_net = _split_net(new_coll_enum, same_net, payload.office_amount, payload.owner_amount)
            else:
                shift_off_net, shift_own_net = _split_net(new_coll_enum, same_net, None, None)

        # Rollback & apply
        d1_aih, d1_off, d1_own = _rollback_origination(db, finance_id, old_date, old_loan_amt, old_dc_amt, old_off_net, old_own_net)
        d2_aih, d2_off, d2_own = _apply_origination(db,   finance_id, new_date, old_loan_amt, old_dc_amt, shift_off_net, shift_own_net)

        # Freeze latest row: neutralize any effect if old_date or new_date is the latest date
        if latest_row:
            if old_date == latest_row.roll_date:
                latest_row.amount_in_hand -= d1_aih
                latest_row.office        -= d1_off
                latest_row.owner         -= d1_own
            if new_date == latest_row.roll_date:
                latest_row.amount_in_hand -= d2_aih
                latest_row.office        -= d2_off
                latest_row.owner         -= d2_own

        # new_cust adjustments (no propagation)
        old_roll = _ensure_rollup(db, finance_id, old_date, carry_forward=(old_date == date.today()))
        new_roll = _ensure_rollup(db, finance_id, new_date, carry_forward=(new_date == date.today()))
        old_roll.new_cust = int(old_roll.new_cust or 0) - 1
        new_roll.new_cust = int(new_roll.new_cust or 0) + 1

        final_off_net, final_own_net = shift_off_net, shift_own_net

    # ─────────────────────────────────────────────────────────────────────────────
    # AMOUNT/SPLIT CHANGE ONLY (same date) → Recalc on that row. Propagate delta ONLY to latest if editing non-latest.
    # ─────────────────────────────────────────────────────────────────────────────
    elif (is_amt_changed or is_split_changed) and not is_date_changed:
        d1_aih, d1_off, d1_own = _rollback_origination(db, finance_id, old_date, old_loan_amt, old_dc_amt, old_off_net, old_own_net)
        d2_aih, d2_off, d2_own = _apply_origination(db,   finance_id, old_date, new_loan_amt, new_dc_amt, req_off_net, req_own_net)

        total_aih_delta = d1_aih + d2_aih
        total_off_delta = d1_off + d2_off
        total_own_delta = d1_own + d2_own

        # Propagate ONLY if editing a non-latest row
        if latest_row and latest_date != old_date:
            latest_row.amount_in_hand += total_aih_delta
            latest_row.office        += total_off_delta
            latest_row.owner         += total_own_delta

        final_off_net, final_own_net = req_off_net, req_own_net

    # ─────────────────────────────────────────────────────────────────────────────
    # MIXED (DATE + AMOUNT/SPLIT) → Shift first with OLD P/I (freeze latest), then apply P/I on new_date & propagate if new_date not latest
    # ─────────────────────────────────────────────────────────────────────────────
    elif is_date_changed and (is_amt_changed or is_split_changed):
        # Phase 1: shift with OLD values
        d1_aih, d1_off, d1_own = _rollback_origination(db, finance_id, old_date, old_loan_amt, old_dc_amt, old_off_net, old_own_net)
        d2_aih, d2_off, d2_own = _apply_origination(db,   finance_id, new_date, old_loan_amt, old_dc_amt, old_off_net, old_own_net)

        # Freeze latest during date shift
        if latest_row:
            if old_date == latest_row.roll_date:
                latest_row.amount_in_hand -= d1_aih
                latest_row.office        -= d1_off
                latest_row.owner         -= d1_own
            if new_date == latest_row.roll_date:
                latest_row.amount_in_hand -= d2_aih
                latest_row.office        -= d2_off
                latest_row.owner         -= d2_own

        # new_cust adjustments
        old_roll = _ensure_rollup(db, finance_id, old_date, carry_forward=(old_date == date.today()))
        new_roll = _ensure_rollup(db, finance_id, new_date, carry_forward=(new_date == date.today()))
        old_roll.new_cust = int(old_roll.new_cust or 0) - 1
        new_roll.new_cust = int(new_roll.new_cust or 0) + 1

        # Phase 2: on NEW date, apply P/I (and split) change; then propagate delta ONLY if new_date is NOT latest
        d3_aih, d3_off, d3_own = _rollback_origination(db, finance_id, new_date, old_loan_amt, old_dc_amt, old_off_net, old_own_net)
        d4_aih, d4_off, d4_own = _apply_origination(db,   finance_id, new_date, new_loan_amt, new_dc_amt, req_off_net, req_own_net)

        total_aih_delta = d3_aih + d4_aih
        total_off_delta = d3_off + d4_off
        total_own_delta = d3_own + d4_own

        if latest_row and latest_row.roll_date != new_date:
            latest_row.amount_in_hand += total_aih_delta
            latest_row.office        += total_off_delta
            latest_row.owner         += total_own_delta

        final_off_net, final_own_net = req_off_net, req_own_net

    else:
        # Nothing material changed → keep existing split for ledger storage
        final_off_net, final_own_net = old_off_net, old_own_net

    # --- UPDATE LEDGER ROWS (after rollup edits) ---
    if payload.loan_date is not None:
        loan_row.txn_date = new_date
        if dc_row:
            dc_row.txn_date = new_date

    if payload.loan_amount is not None:
        loan_row.amount = new_loan_amt
    if payload.dc is not None and dc_row:
        dc_row.amount = new_dc_amt

    if payload.collector is not None:
        loan_row.collector = new_coll_enum
        if dc_row:
            dc_row.collector = new_coll_enum
    if payload.pay_mode is not None:
        pm = _to_paymode_enum(payload.pay_mode)
        loan_row.pay_mode = pm
        if dc_row:
            dc_row.pay_mode = pm

    # Ensure split stored on the ledger rows always matches final state
    loan_row.office_amount = int(final_off_net)
    loan_row.owner_amount  = int(final_own_net)

    # --- LOAN table & schedules (unchanged) ---
    if payload.loan_amount is not None:
        loan.loan_amount = payload.loan_amount
    if payload.dc is not None:
        loan.dc = payload.dc
    if payload.loan_date is not None:
        loan.balloon_date = payload.loan_date
        schedules = sorted(loan.schedules, key=lambda s: s.due_date)
        start_date = payload.loan_date + relativedelta(months=1)
        for i, s in enumerate(schedules):
            if s.status == ScheduleStatus.pending:
                s.due_date = start_date + relativedelta(months=i)
    if payload.due_principal is not None or payload.due_interest is not None:
        for s in loan.schedules:
            if s.status == ScheduleStatus.pending:
                if payload.due_principal is not None:
                    s.principal_due = payload.due_principal
                if payload.due_interest is not None:
                    s.interest_due = payload.due_interest
    if payload.due_month is not None and payload.due_month != loan.term_months:
        delta = payload.due_month - loan.term_months
        if delta < 0:
            to_drop = (
                db.query(LoanSchedule)
                .filter(LoanSchedule.loan_id == loan.loan_id)
                .order_by(LoanSchedule.due_date.desc())
                .limit(-delta)
                .all()
            )
            if any(
                (r.principal_paid or 0) > 0 or
                (r.interest_paid  or 0) > 0 or
                r.status != ScheduleStatus.pending
                for r in to_drop
            ):
                raise HTTPException(400, "Cannot shorten term")
            for r in to_drop:
                db.delete(r)
        elif delta > 0:
            last_due = max((s.due_date for s in loan.schedules), default=new_date)
            base_p = payload.due_principal if payload.due_principal is not None else (
                loan.schedules[0].principal_due if loan.schedules else Decimal(0)
            )
            base_i = payload.due_interest if payload.due_interest is not None else (
                loan.schedules[0].interest_due if loan.schedules else Decimal(0)
            )
            for i in range(1, delta + 1):
                db.add(LoanSchedule(
                    loan_id=loan.loan_id,
                    due_date=last_due + relativedelta(months=i),
                    principal_due=base_p, interest_due=base_i,
                    principal_paid=0, interest_paid=0, penalty=0, status=ScheduleStatus.pending,
                ))
        loan.term_months = payload.due_month

    db.flush()
    db.commit()
    return {"status": 200, "data": {"loan_id": loan.loan_id, "txn_group": int(loan_row.txn_group or 0)}}


@router.post("/change_loan_status")
async def change_loan_status(
    payload: ChangeLoanStatusRequest = Body(...),
    db: Session = Depends(get_db),
):
    """
    Change the status of a loan.
    """
    try:
        # Find the loan by loan_id
        loan = db.query(Loan).filter_by(loan_id=payload.loan_id).first()
        
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")
        
        # Update the loan status
        old_status = loan.status
        loan.status = payload.status
        
        # Commit the changes
        db.commit()
        
        return {
            "status": 200, 
            "data": {
                "loan_id": payload.loan_id,
                "old_status": old_status,
                "new_status": payload.status,
                "message": f"Loan status changed from '{old_status}' to '{payload.status}'"
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating loan status: {str(e)}")