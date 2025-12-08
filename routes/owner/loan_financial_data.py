# =========================
# view_loan_api.py  – last corrections
# =========================
from datetime import date,datetime
from typing import Optional
from decimal import Decimal
from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Body, BackgroundTasks
from sqlalchemy import func, case, and_
from sqlalchemy.orm import Session
from pydantic import BaseModel
from database import get_db
from models import Loan, LoanSchedule, ScheduleStatus, ReHpTracking, Customer, DueReminder, LedgerTxn, RollupDaily, CustomerPhone, Vehicle, ClosedLoan, FinanceAggregate, Collector
from routes.owner.overall_financials import full_recompute_all_months
from services.amount_in_hand_service import AmountInHandService

# Rollup helper functions for business logic tracking
_NUM_FIELDS = (
    "loans","dc","principal","interest","penalty","expense",
    "profit","amount_in_hand","office","owner","due",
    "new_cust","closed_cust","vehicle_bought","vehicle_sold","vehicle_expense"
)

def _zero_out_nulls(row: RollupDaily) -> None:
    for f in _NUM_FIELDS:
        if getattr(row, f, None) is None:
            setattr(row, f, 0)

def _latest_rollup_row(db: Session, finance_id: int) -> RollupDaily:
    """Return the latest RollupDaily row for this finance_id."""
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )

def _ensure_rollup(db: Session, finance_id: int, roll_date: date, carry_forward: bool) -> RollupDaily:
    """
    Create if missing.
    • If carry_forward=True: carry forward balances from latest prior day.
    • Else: start with zeros.
    """
    row = db.get(RollupDaily, (finance_id, roll_date))
    if row:
        _zero_out_nulls(row)
        return row

    aih0 = off0 = own0 = 0
    if carry_forward:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        if prev:
            aih0 = int(prev.amount_in_hand or 0)
            off0 = int(prev.office or 0)
            own0 = int(prev.owner or 0)

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=aih0, office=off0, owner=own0, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row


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
                            remain_all(LoanSchedule),
                        ),
                        else_=0,
                    )
                ).label("pending_amt_today"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.due_date <= today,
                                 LoanSchedule.status != ScheduleStatus.paid),
                            LoanSchedule.principal_due - LoanSchedule.principal_paid,
                        ),
                        else_=0,
                    )
                ).label("pending_principal_today"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.due_date <= today,
                                 LoanSchedule.status != ScheduleStatus.paid),
                            LoanSchedule.interest_due - LoanSchedule.interest_paid,
                        ),
                        else_=0,
                    )
                ).label("pending_interest_today"),
                func.sum(
                    case(
                        (
                            and_(LoanSchedule.status != PAID, LoanSchedule.due_date < today),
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
                            and_(LoanSchedule.status != PAID, LoanSchedule.due_date < today),
                            func.datediff(today, LoanSchedule.due_date),
                        ),
                        (
                            and_(
                                LoanSchedule.status == PAID,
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
                            and_(LoanSchedule.due_date <= today, LoanSchedule.status != ScheduleStatus.pending),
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
            "interest_only": getattr(loan, "interest_only", False),
        }

        paid_stats = {
            "paid_dues": int(agg.paid_dues or 0),
            "paid_amount": float(agg.paid_amount or 0),
            "paid_principal": float(agg.paid_principal or 0),
            "paid_interest": float(agg.paid_interest or 0),
            "paid_penalty": float(agg.paid_penalty or 0),
        }

        # Calculate pending amount correctly:
        # (Number of dues till today × monthly due) - Total paid (P+I only, no penalty)
        # If negative, show 0
        actual_due_count = int(agg.actual_due_count or 0)
        due_per_month = float(agg.due_per_month or 0)
        total_should_have_paid = actual_due_count * due_per_month
        total_paid_pi = float(agg.paid_principal or 0) + float(agg.paid_interest or 0)
        calculated_pending_amount = total_should_have_paid - total_paid_pi

        # If negative, set to 0
        if calculated_pending_amount < 0:
            calculated_pending_amount = 0

        pending_stats = {
            "pending_dues": int(agg.pending_dues_today or 0),
            "pending_amount": float(calculated_pending_amount),
            "late_days": int(agg.late_days_pending or 0),
            "pending_principal": float(agg.pending_principal_today or 0),
            "pending_interest": float(agg.pending_interest_today or 0),
        }

        # Calculate remaining principal based on loan type
        is_binding_loan = getattr(loan, "interest_only", False)

        if is_binding_loan:
            # For binding loans (interest-only): full principal remains until closure
            remaining_principal = float(loan.loan_amount)
            # For remaining_amount, add remaining principal to remaining interest
            remaining_amount = remaining_principal + float(agg.remaining_interest or 0)
        else:
            # For regular loans: loan_amount - total principal paid
            remaining_principal = float(loan.loan_amount) - float(agg.paid_principal or 0)
            remaining_amount = float(agg.remaining_amount or 0)

        loan_closure = {
            "remaining_dues": int(agg.remaining_dues or 0),
            "remaining_amount": remaining_amount,
            "remaining_principal": remaining_principal,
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

        # ReHP Card - Flexible chain support
        rehp_data = {}

        # Check if this loan is part of a ReHP chain
        current_rehp = (
            db.query(ReHpTracking)
            .filter(ReHpTracking.loan_id == loan_id)
            .first()
        )

        current_customer = loan.customer

        if current_rehp:
            # This is a ReHP loan - get full chain info
            root_hp_id = current_rehp.root_hp_id

            # Get root customer info
            root_customer = (
                db.query(Customer)
                .filter(
                    Customer.finance_id == current_rehp.finance_id,
                    Customer.hp_id == root_hp_id
                )
                .first()
            )

            # Get all loans in this ReHP chain (ordered by position)
            chain_rehps = (
                db.query(ReHpTracking, Customer, Loan)
                .join(Customer, Customer.customer_id == ReHpTracking.customer_id)
                .join(Loan, Loan.loan_id == ReHpTracking.loan_id)
                .filter(
                    ReHpTracking.finance_id == current_rehp.finance_id,
                    ReHpTracking.root_hp_id == root_hp_id
                )
                .order_by(ReHpTracking.chain_position)
                .all()
            )

            # Build complete chain including root
            complete_chain = []

            # Add root customer as first item (position 1)
            if root_customer:
                root_loan = (
                    db.query(Loan)
                    .filter(Loan.customer_id == root_customer.customer_id)
                    .order_by(Loan.loan_id.desc())  # Get latest loan
                    .first()
                )

                complete_chain.append({
                    "rehp_id": None,
                    "hp_id": root_hp_id,
                    "customer_id": root_customer.customer_id,
                    "customer_name": root_customer.full_name,
                    "loan_id": root_loan.loan_id if root_loan else None,
                    "loan_amount": float(root_loan.loan_amount) if root_loan else 0,
                    "loan_status": root_loan.status.value if root_loan else "unknown",
                    "position": 1,
                    "linked_from_hp_id": None,
                    "created_at": None,
                    "is_current": (root_loan.loan_id == loan_id) if root_loan else False,
                    "is_root": True
                })

            # Add all ReHP loans
            for rehp, customer, loan_rec in chain_rehps:
                complete_chain.append({
                    "rehp_id": rehp.rehp_id,
                    "hp_id": rehp.current_hp_id,
                    "customer_id": customer.customer_id,
                    "customer_name": customer.full_name,
                    "loan_id": loan_rec.loan_id,
                    "loan_amount": float(loan_rec.loan_amount),
                    "loan_status": loan_rec.status.value,
                    "position": rehp.chain_position,
                    "linked_from_hp_id": rehp.linked_from_hp_id,
                    "created_at": rehp.created_at.isoformat() if rehp.created_at else None,
                    "is_current": rehp.loan_id == loan_id,
                    "is_root": False
                })

            rehp_data = {
                "is_rehp": True,
                "root_hp_id": root_hp_id,
                "root_customer_name": root_customer.full_name if root_customer else "Unknown",
                "root_customer_id": root_customer.customer_id if root_customer else None,
                "current_position": current_rehp.chain_position,
                "linked_from_hp_id": current_rehp.linked_from_hp_id,
                "total_in_chain": len(complete_chain),
                "rehp_chain": complete_chain
            }
        else:
            # Check if this HP is root of any ReHP chain or part of any chain
            # First check if this HP is referenced by any other ReHP (as linked_from_hp_id)
            child_rehps = (
                db.query(ReHpTracking, Customer, Loan)
                .join(Customer, Customer.customer_id == ReHpTracking.customer_id)
                .join(Loan, Loan.loan_id == ReHpTracking.loan_id)
                .filter(
                    ReHpTracking.finance_id == current_customer.finance_id,
                    ReHpTracking.root_hp_id == current_customer.hp_id
                )
                .order_by(ReHpTracking.chain_position)
                .all()
            )

            if child_rehps:
                # This HP is root of a ReHP chain - build complete chain
                complete_root_chain = []

                # Add root (current) customer as first item
                complete_root_chain.append({
                    "rehp_id": None,
                    "hp_id": current_customer.hp_id,
                    "customer_id": current_customer.customer_id,
                    "customer_name": current_customer.full_name,
                    "loan_id": loan.loan_id,
                    "loan_amount": float(loan.loan_amount),
                    "loan_status": loan.status.value,
                    "position": 1,
                    "linked_from_hp_id": None,
                    "created_at": None,
                    "is_current": True,
                    "is_root": True
                })

                # Add all child ReHP loans
                for rehp, customer, loan_rec in child_rehps:
                    complete_root_chain.append({
                        "rehp_id": rehp.rehp_id,
                        "hp_id": rehp.current_hp_id,
                        "customer_id": customer.customer_id,
                        "customer_name": customer.full_name,
                        "loan_id": loan_rec.loan_id,
                        "loan_amount": float(loan_rec.loan_amount),
                        "loan_status": loan_rec.status.value,
                        "position": rehp.chain_position,
                        "linked_from_hp_id": rehp.linked_from_hp_id,
                        "created_at": rehp.created_at.isoformat() if rehp.created_at else None,
                        "is_current": False,
                        "is_root": False
                    })

                rehp_data = {
                    "is_rehp": False,
                    "is_root": True,
                    "root_hp_id": current_customer.hp_id,
                    "total_in_chain": len(complete_root_chain),
                    "rehp_chain": complete_root_chain
                }
            else:
                # This is not part of any ReHP chain
                rehp_data = {
                    "is_rehp": False,
                    "is_root": False
                }

        response = {
            "status": 200,
            "data": {
                "general_data": general_data,
                "paid_stats": paid_stats,
                "pending_stats": pending_stats,
                "loan_closure": loan_closure,
                "progress_card": progress_card,
                "rehp_card": rehp_data
            }
        }
        return response

    except HTTPException:
        raise
    except Exception as e:
        print("error is",e)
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
    finance_id: int
    loan_id: int
    hp_id: Optional[str] = None             # HP ID for the customer
    hp_id_changed: Optional[bool] = False   # Flag to indicate if HP ID was intentionally changed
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

class DeleteLoanRequest(BaseModel):
    loan_id: int
    finance_id: int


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
    background_tasks: BackgroundTasks,
    payload: LoanGeneralPatch = Body(...),
    db: Session = Depends(get_db),
):
    loan: Loan | None = db.query(Loan).filter_by(loan_id=payload.loan_id).first()
    if loan is None:
        raise HTTPException(404, "Loan not found")
    if not loan.customer or not loan.customer.finance_id:
        raise HTTPException(400, "Loan missing finance context")
    finance_id = int(loan.customer.finance_id)

    # HP ID validation and update if provided
    if payload.hp_id is not None and payload.hp_id_changed:
        new_hp_id = payload.hp_id.strip()
        current_hp_id = loan.customer.hp_id

        print(f"DEBUG: HP ID validation - Current: '{current_hp_id}', New: '{new_hp_id}', Changed flag: {payload.hp_id_changed}")

        # Only validate if HP ID is actually changing
        if new_hp_id != current_hp_id:
            if not new_hp_id:
                raise HTTPException(400, "HP ID cannot be empty")

            # Check if the new HP ID already exists for this finance
            existing_customer = (
                db.query(Customer)
                .filter(
                    Customer.finance_id == finance_id,
                    Customer.hp_id == new_hp_id,
                    Customer.customer_id != loan.customer.customer_id
                )
                .first()
            )

            print(f"DEBUG: Existing customer check - Found: {existing_customer is not None}")
            if existing_customer:
                print(f"DEBUG: Conflict found - Customer ID: {existing_customer.customer_id}, HP ID: {existing_customer.hp_id}")

            if existing_customer:
                raise HTTPException(400, f"HP ID '{new_hp_id}' is already taken in this finance")

            # Update the customer's HP ID
            loan.customer.hp_id = new_hp_id
            print(f"DEBUG: HP ID updated successfully from '{current_hp_id}' to '{new_hp_id}'")

            # Update ReHP tracking records if they exist
            rehp_records = (
                db.query(ReHpTracking)
                .filter(
                    ReHpTracking.finance_id == finance_id,
                    ReHpTracking.customer_id == loan.customer.customer_id
                )
                .all()
            )

            rehp_updated_count = 0
            for rehp_record in rehp_records:
                # Update current_hp_id for this customer's records
                if rehp_record.current_hp_id == current_hp_id:
                    rehp_record.current_hp_id = new_hp_id
                    rehp_updated_count += 1

                # Update linked_from_hp_id if it points to the old HP ID
                if rehp_record.linked_from_hp_id == current_hp_id:
                    rehp_record.linked_from_hp_id = new_hp_id

                # Update root_hp_id if it points to the old HP ID
                if rehp_record.root_hp_id == current_hp_id:
                    rehp_record.root_hp_id = new_hp_id

            print(f"DEBUG: Updated {rehp_updated_count} ReHP tracking records")

            # Update due reminders for this HP ID
            due_reminders = (
                db.query(DueReminder)
                .filter(
                    DueReminder.finance_id == finance_id,
                    DueReminder.hp_id == current_hp_id
                )
                .all()
            )

            reminder_updated_count = 0
            for reminder in due_reminders:
                reminder.hp_id = new_hp_id
                reminder_updated_count += 1

            print(f"DEBUG: Updated {reminder_updated_count} due reminder records")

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

    # Check what changed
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

    print(
        "DEBUG: Loan edit computed deltas - "
        f"loan_id={loan.loan_id}, finance_id={finance_id}, hp_id={loan.customer.hp_id}, "
        f"old_loan_amt={old_loan_amt}, new_loan_amt={new_loan_amt}, "
        f"old_dc_amt={old_dc_amt}, new_dc_amt={new_dc_amt}, "
        f"is_amt_changed={is_amt_changed}, is_split_changed={is_split_changed}, "
        f"is_date_changed={is_date_changed}, "
        f"collector_old={old_coll_enum.value if old_coll_enum else 'NA'}, "
        f"collector_new={new_coll_enum.value if new_coll_enum else 'NA'}"
    )

    if payload.loan_amount is not None and not is_amt_changed:
        print(
            "DEBUG: Loan edit received loan_amount but computed no amount change - "
            f"payload.loan_amount={payload.loan_amount}, stored_amount={old_loan_amt}"
        )

    # Apply rollup and amount in hand changes - HYBRID APPROACH
    if is_amt_changed or is_split_changed:
        # PRESERVE: Update rollup fields for business tracking when amounts change
        if is_amt_changed:
            # Get rollup row for the loan date
            rollup = _ensure_rollup(db, finance_id, new_date, carry_forward=(new_date == date.today()))

            # Calculate rollup deltas for business tracking
            loan_amount_delta = new_loan_amt - old_loan_amt
            dc_amount_delta = new_dc_amt - old_dc_amt

            # Update rollup business fields
            rollup.loans += loan_amount_delta        # Track loan disbursement changes
            rollup.dc += dc_amount_delta             # Track document charge changes
            rollup.profit += dc_amount_delta         # DC contributes to profit

            print(f"Rollup updates for loan edit: loans_delta={loan_amount_delta}, dc_delta={dc_amount_delta}, profit_delta={dc_amount_delta}")
        else:
            print("DEBUG: Loan edit triggered split change without amount change")

        # Calculate amount in hand deltas using AmountInHandService approach
        # Calculate OLD contribution to amount in hand
        old_loan_delta = -old_loan_amt  # loan going out (negative)
        old_dc_delta = +old_dc_amt      # dc coming in (positive)
        old_net_cash_impact = old_loan_delta + old_dc_delta  # net cash impact

        # Calculate NEW contribution to amount in hand
        new_loan_delta = -new_loan_amt  # loan going out (negative)
        new_dc_delta = +new_dc_amt      # dc coming in (positive)
        new_net_cash_impact = new_loan_delta + new_dc_delta  # net cash impact

        # Net change in cash impact
        net_cash_change = new_net_cash_impact - old_net_cash_impact

        # Calculate OLD office/owner split
        old_office_contribution = -old_off_net  # negative because money going out
        old_owner_contribution = -old_own_net   # negative because money going out

        # Calculate NEW office/owner split
        new_office_contribution = -req_off_net  # negative because money going out
        new_owner_contribution = -req_own_net   # negative because money going out

        # Net change in office/owner splits
        office_delta = new_office_contribution - old_office_contribution
        owner_delta = new_owner_contribution - old_owner_contribution

        # CHANGED: Apply amount in hand changes via AmountInHandService (not rollup.amount_in_hand/office/owner)
        if office_delta != 0 or owner_delta != 0:
            print(
                "DEBUG: Applying amount-in-hand deltas - "
                f"office_delta={office_delta}, owner_delta={owner_delta}, "
                f"old_office_contribution={old_office_contribution}, old_owner_contribution={old_owner_contribution}, "
                f"new_office_contribution={new_office_contribution}, new_owner_contribution={new_owner_contribution}"
            )
            AmountInHandService.apply_transaction_delta(
                finance_id=finance_id,
                delta_office=office_delta,
                delta_owner=owner_delta,
                db=db,
                source_description=f"Loan edit: HP-{loan.customer.hp_id}, Old: {old_loan_amt}/{old_dc_amt}, New: {new_loan_amt}/{new_dc_amt}, Split change: {old_coll_enum.value} -> {new_coll_enum.value}"
            )
        else:
            print("DEBUG: No amount-in-hand delta computed (office_delta and owner_delta are zero)")

    # Handle date changes for new_cust counter in rollup (kept for compatibility)
    if is_date_changed:
        old_roll = _ensure_rollup(db, finance_id, old_date, carry_forward=(old_date == date.today()))
        new_roll = _ensure_rollup(db, finance_id, new_date, carry_forward=(new_date == date.today()))
        old_roll.new_cust = int(old_roll.new_cust or 0) - 1
        new_roll.new_cust = int(new_roll.new_cust or 0) + 1

    # Set final split for ledger storage
    final_off_net, final_own_net = req_off_net, req_own_net

    # --- UPDATE LEDGER ROWS (after rollup edits) ---
    if payload.loan_date is not None:
        loan_row.txn_date = new_date
        if dc_row:
            dc_row.txn_date = new_date

    if payload.loan_amount is not None:
        loan_row.amount = new_loan_amt
        loan_row_id = getattr(loan_row, "txn_id", None) or getattr(loan_row, "id", None) or "NA"
        print(
            "DEBUG: Updated ledger loan_row.amount - "
            f"loan_row_id={loan_row_id}, "
            f"new_amount={loan_row.amount}"
        )
    if payload.dc is not None and dc_row:
        dc_row.amount = new_dc_amt
        dc_row_id = getattr(dc_row, "txn_id", None) or getattr(dc_row, "id", None) or "NA"
        print(
            "DEBUG: Updated ledger dc_row.amount - "
            f"dc_row_id={dc_row_id}, "
            f"new_amount={dc_row.amount}"
        )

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
        print(f"DEBUG: Updated Loan table loan_amount to {loan.loan_amount} for loan_id={loan.loan_id}")
    if payload.dc is not None:
        loan.dc = payload.dc
    if payload.loan_date is not None:
        loan.balloon_date = payload.loan_date
        schedules = sorted(loan.schedules, key=lambda s: s.due_date)
        start_date = payload.loan_date + relativedelta(months=1)
        for i, s in enumerate(schedules):
            # if s.status == ScheduleStatus.pending:
                s.due_date = start_date + relativedelta(months=i)
    if payload.due_principal is not None or payload.due_interest is not None:
        print(
            "DEBUG: Updating schedule instalments - "
            f"loan_id={loan.loan_id}, "
            f"due_principal={payload.due_principal}, due_interest={payload.due_interest}"
        )
        for s in loan.schedules:
            if payload.due_principal is not None:
                print(
                    "DEBUG: Schedule principal update - "
                    f"schedule_id={s.schedule_id}, status={s.status}, old_principal_due={s.principal_due}, "
                    f"new_principal_due={payload.due_principal}"
                )
                s.principal_due = payload.due_principal
            if payload.due_interest is not None:
                print(
                    "DEBUG: Schedule interest update - "
                    f"schedule_id={s.schedule_id}, status={s.status}, old_interest_due={s.interest_due}, "
                    f"new_interest_due={payload.due_interest}"
                )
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
    
    # Start background recompute for ALL months (don't wait for it)
    print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
    background_tasks.add_task(full_recompute_all_months, payload.finance_id)
    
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


@router.delete("/delete_loan")
async def delete_loan(
    background_tasks: BackgroundTasks,
    payload: DeleteLoanRequest = Body(...),
    db: Session = Depends(get_db),
):

    try:
        # Find the loan
        loan = db.query(Loan).filter_by(loan_id=payload.loan_id).first()
        if not loan:
            raise HTTPException(404, "Loan not found")

        if not loan.customer or not loan.customer.finance_id:
            raise HTTPException(400, "Loan missing finance context")

        finance_id = int(loan.customer.finance_id)
        customer_id = loan.customer.customer_id
        hp_id = loan.customer.hp_id

        # Get current amount in hand BEFORE any changes (from FinanceAggregate - the real-time balance)
        current_agg = db.query(FinanceAggregate).filter(FinanceAggregate.finance_id == finance_id).first()
        initial_office = int(current_agg.office_total) if current_agg else 0
        initial_owner = int(current_agg.owner_total) if current_agg else 0
        initial_total = int(current_agg.amount_in_hand) if current_agg else 0

        print(f"\n{'='*60}")
        print(f"DELETE LOAN DEBUG - HP ID: {hp_id}, Loan ID: {payload.loan_id}")
        print(f"{'='*60}")
        print(f"INITIAL Amount In Hand: Office={initial_office}, Owner={initial_owner}, Total={initial_total}")
        print(f"{'='*60}")

        # Track cumulative changes
        cumulative_office_delta = 0
        cumulative_owner_delta = 0

        # Step 1: Delete all paid/partial/overdue dues and reverse their amount in hand effects
        # Include paid, partial, and overdue statuses to catch all payments
        paid_schedules = (
            db.query(LoanSchedule)
            .filter(
                LoanSchedule.loan_id == payload.loan_id,
                LoanSchedule.status.in_([ScheduleStatus.paid, ScheduleStatus.partial, ScheduleStatus.overdue])
            )
            .all()
        )

        for schedule in paid_schedules:
            # Get ledger rows for this schedule
            schedule_ledger_rows = (
                db.query(LedgerTxn)
                .filter(
                    LedgerTxn.finance_id == finance_id,
                    LedgerTxn.ref_id == schedule.schedule_id,
                    LedgerTxn.customer_id == customer_id,
                    LedgerTxn.source.in_(["principal", "interest", "penalty"])
                )
                .all()
            )

            if schedule_ledger_rows:
                # Summarize the payment amounts from ledger
                total_principal = sum(int(row.amount) for row in schedule_ledger_rows if row.source == "principal")
                total_interest = sum(int(row.amount) for row in schedule_ledger_rows if row.source == "interest")
                total_penalty = sum(int(row.amount) for row in schedule_ledger_rows if row.source == "penalty")
                total_payment = total_principal + total_interest + total_penalty

                # Get the payment date from the first ledger row for rollup reversal
                payment_date = schedule_ledger_rows[0].txn_date if schedule_ledger_rows else date.today()

                # PRESERVE: Reverse rollup business logic for payment tracking
                payment_rollup = _ensure_rollup(db, finance_id, payment_date, carry_forward=(payment_date == date.today()))
                payment_rollup.principal -= total_principal
                payment_rollup.interest -= total_interest
                payment_rollup.penalty -= total_penalty
                payment_rollup.profit -= (total_interest + total_penalty)
                payment_rollup.due -= (total_principal + total_interest)

                print(f"Rollup reversals: P={-total_principal}, I={-total_interest}, Pen={-total_penalty}")

                # Calculate office/owner split based on COLLECTOR field for each row
                # Use row.amount + row.collector (ignore office_amount/owner_amount - they have bad data)
                reverse_office_delta = 0
                reverse_owner_delta = 0

                for row in schedule_ledger_rows:
                    row_amount = int(row.amount or 0)
                    if row.collector == Collector.office:
                        reverse_office_delta -= row_amount  # Payment IN to office, reverse = subtract
                    elif row.collector == Collector.owner:
                        reverse_owner_delta -= row_amount   # Payment IN to owner, reverse = subtract
                    else:  # "both" - use explicit amounts as fallback
                        reverse_office_delta -= int(row.office_amount or 0)
                        reverse_owner_delta -= int(row.owner_amount or 0)

                print(f"Reversing payment for schedule {schedule.schedule_id}:")
                print(f"  Payment: P={total_principal}, I={total_interest}, Pen={total_penalty}, Total={total_payment}")
                print(f"  Reversal (COLLECTOR-BASED): office={reverse_office_delta}, owner={reverse_owner_delta}")

                # Verify conservation
                reversal_total = reverse_office_delta + reverse_owner_delta
                if reversal_total == -total_payment:
                    print(f"  ✓ Conservation OK: {reversal_total} = {-total_payment}")
                else:
                    print(f"  ⚠ Conservation ERROR: {reversal_total} ≠ {-total_payment}")

                # Apply the reverse delta
                AmountInHandService.apply_transaction_delta(
                    finance_id=finance_id,
                    delta_office=reverse_office_delta,
                    delta_owner=reverse_owner_delta,
                    db=db,
                    source_description=f"Delete loan - reverse payment schedule {schedule.schedule_id}"
                )

                # Track cumulative changes
                cumulative_office_delta += reverse_office_delta
                cumulative_owner_delta += reverse_owner_delta
                print(f"  Cumulative: Office={cumulative_office_delta}, Owner={cumulative_owner_delta}")

                # Delete the ledger rows for this schedule
                for row in schedule_ledger_rows:
                    db.delete(row)

            # Reset the schedule to pending
            schedule.principal_paid = 0
            schedule.interest_paid = 0
            schedule.penalty = 0
            schedule.paid_date = None
            schedule.status = ScheduleStatus.pending

        print(f"\n{'='*60}")
        print(f"STEP 1 COMPLETE - Paid Dues Reversal")
        print(f"{'='*60}")
        print(f"Total paid schedules processed: {len(paid_schedules)}")
        print(f"Cumulative Office Delta: {cumulative_office_delta}")
        print(f"Cumulative Owner Delta: {cumulative_owner_delta}")
        print(f"Cumulative Total Delta: {cumulative_office_delta + cumulative_owner_delta}")
        print(f"{'='*60}\n")

        # Step 2: Delete loan origination effects - HYBRID APPROACH
        loan_row, dc_row = _get_existing_loan_ledger_rows(db, finance_id, loan.loan_id)

        if loan_row:
            loan_amount = int(loan_row.amount or 0)
            loan_date = loan_row.txn_date or loan.balloon_date or date.today()

            # Get loan office/owner splits based on COLLECTOR field (not office_amount/owner_amount which may be NULL)
            # During creation: collector determines where money goes
            # During deletion: use same collector logic to reverse
            loan_collector = loan_row.collector
            if loan_collector == Collector.office:
                loan_office_amount = loan_amount
                loan_owner_amount = 0
            elif loan_collector == Collector.owner:
                loan_office_amount = 0
                loan_owner_amount = loan_amount
            else:  # "both" or NULL - use explicit amounts
                loan_office_amount = int(loan_row.office_amount or 0)
                loan_owner_amount = int(loan_row.owner_amount or 0)

            # Get DC office/owner splits based on COLLECTOR field
            dc_amount = 0
            dc_office_amount = 0
            dc_owner_amount = 0
            if dc_row:
                dc_amount = int(dc_row.amount or 0)
                dc_collector = dc_row.collector
                if dc_collector == Collector.office:
                    dc_office_amount = dc_amount
                    dc_owner_amount = 0
                elif dc_collector == Collector.owner:
                    dc_office_amount = 0
                    dc_owner_amount = dc_amount
                else:  # "both" or NULL - use explicit amounts
                    dc_office_amount = int(dc_row.office_amount or 0)
                    dc_owner_amount = int(dc_row.owner_amount or 0)

            # PRESERVE: Reverse rollup business logic (loans, dc, profit) to maintain business metrics
            rollup = _ensure_rollup(db, finance_id, loan_date, carry_forward=(loan_date == date.today()))

            # Reverse the rollup business tracking that was added during loan creation
            rollup.loans -= loan_amount          # Reverse loan disbursement tracking
            rollup.dc -= dc_amount               # Reverse document charge tracking
            rollup.profit -= dc_amount           # Reverse DC profit contribution
            rollup.new_cust -= 1                 # Reverse new customer count

            print(f"Rollup reversals for loan deletion: loans={-loan_amount}, dc={-dc_amount}, profit={-dc_amount}, new_cust={-1}")

            # Handle amount_in_hand reversal using collector-based splits
            # Reverse loan impact: restore money that went out (ADD back)
            loan_reverse_office = +loan_office_amount  # restore loan money to office
            loan_reverse_owner = +loan_owner_amount    # restore loan money to owner

            # Reverse DC impact: remove money that came in (SUBTRACT)
            dc_reverse_office = -dc_office_amount      # remove DC money from office
            dc_reverse_owner = -dc_owner_amount        # remove DC money from owner

            # Net reversal = loan reversal + DC reversal
            total_reverse_office = loan_reverse_office + dc_reverse_office
            total_reverse_owner = loan_reverse_owner + dc_reverse_owner

            print(f"Reversing loan origination (COLLECTOR-BASED):")
            print(f"  Loan: {loan_amount} (collector={loan_collector}, office={loan_office_amount}, owner={loan_owner_amount})")
            print(f"  DC: {dc_amount} (collector={dc_row.collector if dc_row else 'N/A'}, office={dc_office_amount}, owner={dc_owner_amount})")
            print(f"  Loan reversal: office=+{loan_reverse_office}, owner=+{loan_reverse_owner}")
            print(f"  DC reversal: office={dc_reverse_office}, owner={dc_reverse_owner}")
            print(f"  Total reversal: office={total_reverse_office}, owner={total_reverse_owner}")

            # Apply the corrected reverse delta via AmountInHandService
            AmountInHandService.apply_transaction_delta(
                finance_id=finance_id,
                delta_office=total_reverse_office,
                delta_owner=total_reverse_owner,
                db=db,
                source_description=f"Delete loan - reverse origination (CORRECTED): Loan={loan_amount}(O:{loan_office_amount},W:{loan_owner_amount}), DC={dc_amount}(O:{dc_office_amount},W:{dc_owner_amount}), HP={hp_id}"
            )

            # Track cumulative changes
            cumulative_office_delta += total_reverse_office
            cumulative_owner_delta += total_reverse_owner

            print(f"\n{'='*60}")
            print(f"STEP 2 COMPLETE - Loan Origination Reversal")
            print(f"{'='*60}")
            print(f"Cumulative Office Delta: {cumulative_office_delta}")
            print(f"Cumulative Owner Delta: {cumulative_owner_delta}")
            print(f"Cumulative Total Delta: {cumulative_office_delta + cumulative_owner_delta}")
            print(f"{'='*60}")
            print(f"EXPECTED FINAL Amount In Hand:")
            print(f"  Office: {initial_office} + {cumulative_office_delta} = {initial_office + cumulative_office_delta}")
            print(f"  Owner: {initial_owner} + {cumulative_owner_delta} = {initial_owner + cumulative_owner_delta}")
            print(f"  Total: {initial_total} + {cumulative_office_delta + cumulative_owner_delta} = {initial_total + cumulative_office_delta + cumulative_owner_delta}")
            print(f"{'='*60}\n")

            # Delete loan ledger rows
            db.delete(loan_row)
            if dc_row:
                db.delete(dc_row)

        # Step 3: Delete all related records

        # Delete all schedules
        db.query(LoanSchedule).filter(LoanSchedule.loan_id == payload.loan_id).delete()

        # Delete ReHP tracking records
        db.query(ReHpTracking).filter(ReHpTracking.loan_id == payload.loan_id).delete()

        # Delete due reminders for this customer's HP ID
        if loan.customer.hp_id:
            db.query(DueReminder).filter(
                DueReminder.finance_id == finance_id,
                DueReminder.hp_id == loan.customer.hp_id
            ).delete()

        # Step 4: Delete the loan itself
        db.delete(loan)

        # Step 5: Delete customer and all related records (1 loan = 1 customer, always delete together)
        customer_hp_id = loan.customer.hp_id
        print(f"DEBUG: Deleting customer {customer_id} (HP ID: {customer_hp_id})")

        # Set customer_id to NULL for any remaining ledger entries (expenses, investments, deposits, etc.)
        # DO NOT delete them - that would corrupt amount in hand calculations
        orphaned_ledger = db.query(LedgerTxn).filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.customer_id == customer_id
        ).update({LedgerTxn.customer_id: None})
        if orphaned_ledger:
            print(f"DEBUG: Orphaned {orphaned_ledger} remaining ledger entries (set customer_id=NULL)")

        # Delete any closed_loan records for this customer
        deleted_closed = db.query(ClosedLoan).filter(ClosedLoan.customer_id == customer_id).delete()
        if deleted_closed:
            print(f"DEBUG: Deleted {deleted_closed} closed_loan records")

        # Delete customer phones
        deleted_phones = db.query(CustomerPhone).filter(CustomerPhone.customer_id == customer_id).delete()
        print(f"DEBUG: Deleted {deleted_phones} phone records")

        # Delete customer vehicles
        deleted_vehicles = db.query(Vehicle).filter(Vehicle.customer_id == customer_id).delete()
        print(f"DEBUG: Deleted {deleted_vehicles} vehicle records")

        # Delete the customer record itself
        customer_record = loan.customer
        db.delete(customer_record)
        print(f"DEBUG: Deleted customer record - HP ID '{customer_hp_id}' is now available for reuse")

        # Commit all changes
        db.commit()

        # FINAL DEBUG: Verify actual amount in hand after commit (from FinanceAggregate)
        final_agg = db.query(FinanceAggregate).filter(FinanceAggregate.finance_id == finance_id).first()
        final_office = int(final_agg.office_total) if final_agg else 0
        final_owner = int(final_agg.owner_total) if final_agg else 0
        final_total = int(final_agg.amount_in_hand) if final_agg else 0

        expected_office = initial_office + cumulative_office_delta
        expected_owner = initial_owner + cumulative_owner_delta
        expected_total = expected_office + expected_owner

        print(f"\n{'='*60}")
        print(f"FINAL VERIFICATION AFTER COMMIT")
        print(f"{'='*60}")
        print(f"INITIAL:  Office={initial_office}, Owner={initial_owner}, Total={initial_total}")
        print(f"DELTAS:   Office={cumulative_office_delta}, Owner={cumulative_owner_delta}, Total={cumulative_office_delta + cumulative_owner_delta}")
        print(f"EXPECTED: Office={expected_office}, Owner={expected_owner}, Total={expected_total}")
        print(f"ACTUAL:   Office={final_office}, Owner={final_owner}, Total={final_total}")
        if final_office == expected_office and final_owner == expected_owner:
            print(f"✓ MATCH - Amount in hand is correct!")
        else:
            print(f"⚠ MISMATCH!")
            print(f"  Office diff: {final_office - expected_office}")
            print(f"  Owner diff: {final_owner - expected_owner}")
        print(f"{'='*60}\n")

        # Start background recompute for all months
        background_tasks.add_task(full_recompute_all_months, finance_id)

        return {"status": 200, "message": "Loan deleted successfully"}

    except HTTPException:
        raise
    except Exception as e:
        print("error is",e)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting loan: {str(e)}")


# Removed old rollup reversal functions - now using AmountInHandService for all amount in hand operations
