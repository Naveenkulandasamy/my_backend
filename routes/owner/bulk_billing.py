from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request, Query
from sqlalchemy.orm import Session
from datetime import date, datetime, timedelta
from typing import Optional, List, Dict
from pydantic import BaseModel
from decimal import Decimal
import logging
from collections import defaultdict

from database import get_db
from models import (
    Customer, LoanSchedule, ScheduleStatus, Loan, LoanStatus,
    LedgerTxn, Direction, Collector, PayMode, RollupDaily, Finance
)
from routes.owner.overall_financials import recompute_month_from_roll_date
from routes.notifications import notify_bill_added_task
from services.amount_in_hand_service import AmountInHandService

router = APIRouter(prefix="/bulk_billing", tags=["Billing"])
logger = logging.getLogger("routes.owner.bulk_billing")

def _get_finance_name(db: Session, finance_id: int) -> str:
    finance = db.get(Finance, finance_id)
    if finance and getattr(finance, "name", None):
        return finance.name
    return f"Finance {finance_id}"

# ─────────────────────────────────────────────
#                    Schemas
# ─────────────────────────────────────────────

class PreviewItemIn(BaseModel):
    due_number: int
    schedule_id: int
    principal_paid: Decimal
    interest_paid: Decimal
    penalty: Optional[Decimal] = None
    late_days: Optional[int] = 0
    paid_date: Optional[date] = None  # used when cal_type="date"

class BulkPreviewIn(BaseModel):
    finance_id: int
    loan_id: int
    hp_id: str
    cal_type: str  # "pending" | "date"
    data: List[PreviewItemIn]

class PrevInfo(BaseModel):
    due_number: int
    schedule_id: int
    due_date: date
    paid_date: date
    principal_due: Decimal
    interest_due: Decimal
    penalty: Optional[Decimal] = None

class PreviewItemConfirm(BaseModel):
    schedule_id: int
    principal_paid: Decimal
    interest_paid: Decimal
    penalty: Optional[Decimal] = None
    paid_date: date
    due_number: int

class BulkConfirmIn(BaseModel):
    finance_id: int
    loan_id: int
    hp_id: str
    collector: str         # "office" | "owner" | "both"
    pay_mode: str
    owner_amount: Optional[int] = 0
    office_amount: Optional[int] = 0
    data: List[PreviewItemConfirm]
    status:str

# ─────────────────────────────────────────────
#                 Helpers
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

def _latest_balances(db: Session, finance_id: int, before_date: date):
    prev = (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id,
                RollupDaily.roll_date < before_date)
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
    Create if missing.
    • If roll_date == today OR latest date for finance: carry forward AIH/office/owner from latest prior day.
    • Else: start **all zeros** (do not carry forward for historical dates).
    """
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


# ─────────────────────────────────────────────
#                  Endpoints
# ─────────────────────────────────────────────

@router.get("/get_due_schedule")
async def get_due_schedule(
    loan_id: int = Query(...),
    finance_id: int = Query(None),
    db: Session = Depends(get_db),
):
    try:
        # If finance_id not provided, derive from loan_id (middleware already validated access)


        rows: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .join(Loan, Loan.loan_id == LoanSchedule.loan_id)
            .filter(LoanSchedule.loan_id == loan_id)
            .order_by(LoanSchedule.due_date.asc())
            .all()
        )
        if not rows:
            raise HTTPException(404, "No schedules found for this loan_id.")

        # temp due_number (not persisted)
        for i, r in enumerate(rows, start=1):
            r.due_number = i

        total_dues = len(rows)
        first_row = rows[0]
        principal_due = float(first_row.principal_due)
        interest_due  = float(first_row.interest_due)
        paid_dues = sum(1 for r in rows if r.status == ScheduleStatus.paid)

        data = []
        for r in rows:
            if r.status == ScheduleStatus.pending:
                data.append({
                    "schedule_id": r.schedule_id,
                    "due_number": r.due_number,
                    "principal_paid": float(r.principal_due),
                    "interest_paid": float(r.interest_due),
                })

        return {
            "status": 200,
            "total_dues": total_dues,
            "principal_due": principal_due,
            "interest_due": interest_due,
            "paid_dues": paid_dues,
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as exc:
        print("exception is",exc)
        raise HTTPException(500, f"Internal server error: {exc}")

@router.post("/bulk_preview")
async def bulk_preview(
    payload: BulkPreviewIn,
    request: Request,
    db: Session = Depends(get_db),
):
    try:
        finance_name = _get_finance_name(db, payload.finance_id)
        logger.info(
            "BULK_BILLING: bulk_preview request finance_id=%s finance_name=%s loan_id=%s hp_id=%s",
            payload.finance_id,
            finance_name,
            payload.loan_id,
            payload.hp_id
        )
        preview: List[PrevInfo] = []
        total_principal = Decimal("0")
        total_interest  = Decimal("0")
        total_penalty   = Decimal("0")

        for item in payload.data:
            sched = db.get(LoanSchedule, item.schedule_id)
            if not sched:
                raise HTTPException(400, f"Invalid schedule ID: {item.schedule_id}")

            if payload.cal_type == "pending":
                paid_dt = sched.due_date + timedelta(days=item.late_days or 0)
            elif payload.cal_type == "date":
                if not item.paid_date:
                    raise HTTPException(400, f"Missing paid_date for schedule {item.schedule_id}")
                paid_dt = item.paid_date
            else:
                raise HTTPException(400, f"Invalid cal_type: {payload.cal_type}")
            
            # Convert future dates to today
            today = date.today()
            if paid_dt > today:
                paid_dt = today

            total_principal += item.principal_paid
            total_interest  += item.interest_paid
            total_penalty   += (item.penalty or Decimal("0"))

            preview.append(PrevInfo(
                due_number=item.due_number,
                schedule_id=item.schedule_id,
                due_date=sched.due_date,
                paid_date=paid_dt,
                principal_due=item.principal_paid,
                interest_due=item.interest_paid,
                penalty=item.penalty
            ))

        return {
            "status": 200,
            "total_dues": len(preview),
            "total_principal": total_principal,
            "total_interest": total_interest,
            "total_penalty": total_penalty,
            "data": preview
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(500, f"Internal error: {exc}")

@router.post("/confirm_billing")
async def confirm_billing(
    payload: BulkConfirmIn,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    try:
        finance_name = _get_finance_name(db, payload.finance_id)
        logger.info(
            "BULK_BILLING: confirm_billing request finance_id=%s finance_name=%s hp_id=%s ",
            payload.finance_id,
            finance_name,
            payload.hp_id
        )
        # 1) Resolve customer & loan
        customer = (
            db.query(Customer)
            .filter(Customer.finance_id == payload.finance_id,
                    Customer.hp_id == payload.hp_id)
            .first()
        )
        if not customer:
            raise HTTPException(404, "Customer not found.")

        loan = (
            db.query(Loan)
            .filter(Loan.customer_id == customer.customer_id,
                    Loan.status == "active")
            .first()
        )
        if not loan:
            raise HTTPException(404, "Active loan not found.")

        # 2) Fetch schedules
        schedule_ids = [it.schedule_id for it in payload.data]
        schedules = (
            db.query(LoanSchedule)
            .filter(LoanSchedule.loan_id == loan.loan_id,
                    LoanSchedule.schedule_id.in_(schedule_ids))
            .all()
        )
        by_id = {s.schedule_id: s for s in schedules}
        missing = set(schedule_ids) - set(by_id.keys())
        if missing:
            raise HTTPException(400, f"Schedules not found: {sorted(missing)}")

        # 3) Apply schedule updates
        for it in payload.data:
            s = by_id[it.schedule_id]
            s.principal_paid = it.principal_paid
            s.interest_paid  = it.interest_paid
            s.paid_date      = it.paid_date
            s.status         = ScheduleStatus.paid
            if it.penalty is not None:
                s.penalty = it.penalty

        # 4) Group items by paid_date
        items_by_date: Dict[date, List[PreviewItemConfirm]] = defaultdict(list)
        for it in payload.data:
            items_by_date[it.paid_date].append(it)

        # 5) Process in ascending date order for clean propagation
        date_suffix = datetime.now().strftime("%d%m%y")

        for day in sorted(items_by_date.keys()):
            day_items = items_by_date[day]

            # one txn_group per paid day
            txn_group = int(day.strftime("%Y%m%d") + date_suffix)

            # combined total for split
            combined_total = sum(
                it.principal_paid + it.interest_paid + (it.penalty or Decimal("0"))
                for it in day_items
            )
            if payload.collector == "office":
                office_share = int(combined_total)
                owner_share  = 0
            elif payload.collector == "owner":
                office_share = 0
                owner_share  = int(combined_total)
            else:
                office_share = int(payload.office_amount or 0)
                owner_share  = int(payload.owner_amount or 0)

            # 6) Ledger entries for the day (ref_id = schedule_id)
            for it in day_items:
                if it.principal_paid > 0:
                    db.add(LedgerTxn(
                        finance_id=payload.finance_id,
                        txn_group=txn_group,
                        due=it.due_number,
                        txn_date=day,
                        created_at=datetime.now(),
                        direction=Direction.IN,
                        amount=it.principal_paid,
                        source="principal",
                        ref_id=it.schedule_id,
                        customer_id=customer.customer_id,
                        note="",
                        collector=payload.collector,
                        pay_mode=payload.pay_mode,
                        office_amount=office_share,
                        owner_amount=owner_share,
                    ))
                if it.interest_paid > 0:
                    db.add(LedgerTxn(
                        finance_id=payload.finance_id,
                        txn_group=txn_group,
                        due=it.due_number,
                        txn_date=day,
                        created_at=datetime.now(),
                        direction=Direction.IN,
                        amount=it.interest_paid,
                        source="interest",
                        ref_id=it.schedule_id,
                        customer_id=customer.customer_id,
                        note="",
                        collector=payload.collector,
                        pay_mode=payload.pay_mode,
                        office_amount=office_share,
                        owner_amount=owner_share,
                    ))
                if it.penalty and it.penalty > 0:
                    db.add(LedgerTxn(
                        finance_id=payload.finance_id,
                        txn_group=txn_group,
                        due=it.due_number,
                        txn_date=day,
                        created_at=datetime.now(),
                        direction=Direction.IN,
                        amount=it.penalty,
                        source="penalty",
                        ref_id=it.schedule_id,
                        customer_id=customer.customer_id,
                        note="",
                        collector=payload.collector,
                        pay_mode=payload.pay_mode,
                        office_amount=office_share,
                        owner_amount=owner_share,
                    ))

            # 7) Apply rollup changes - HYBRID APPROACH (rollup for profit/tracking + AmountInHandService for balances)
            roll = _ensure_rollup(db, payload.finance_id, day)

            # Calculate per-day totals
            tot_p = sum(it.principal_paid for it in day_items)
            tot_i = sum(it.interest_paid  for it in day_items)
            tot_pe = sum((it.penalty or Decimal("0")) for it in day_items)
            tot_amt = int(tot_p + tot_i + tot_pe)

            # PRESERVE: Update rollup fields for profit and business tracking
            roll.principal      += int(tot_p)
            roll.interest       += int(tot_i)
            roll.penalty        += int(tot_pe)
            roll.profit         += int(tot_i + tot_pe)
            roll.due            += int(tot_p + tot_i)

            # Calculate office/owner deltas for amount in hand
            if payload.collector == "office":
                office_delta = tot_amt
                owner_delta = 0
            elif payload.collector == "owner":
                office_delta = 0
                owner_delta = tot_amt
            else:
                # both → use specified split
                office_delta = office_share
                owner_delta = owner_share

            # CHANGED: Use AmountInHandService ONLY for amount in hand tracking (not rollup.amount_in_hand/office/owner)
            print(f"Bulk billing for {day}: office={office_delta}, owner={owner_delta}, total={tot_amt}")
            print(f"  Details: P={int(tot_p)}, I={int(tot_i)}, Pen={int(tot_pe)}, Collector={payload.collector}")

            AmountInHandService.apply_transaction_delta(
                finance_id=payload.finance_id,
                delta_office=office_delta,
                delta_owner=owner_delta,
                db=db,
                source_description=f"Bulk billing: HP-{payload.hp_id}, Date={day}, P={int(tot_p)}, I={int(tot_i)}, Pen={int(tot_pe)}, Collector={payload.collector}, Items={len(day_items)}"
            )

        status=payload.status

        change_status= db.query(Loan).filter(Loan.loan_id==payload.loan_id).first()
        change_status.status=status
        
        # Check if loan is being closed to increment closed_cust in rollup
        print(f"DEBUG: Loan status being set to: '{status}'")
        if status == "closed":
            print("DEBUG: Loan is being closed, processing closed_cust increment")
            # Find the last entered paid date
            last_paid_date = max(it.paid_date for it in payload.data)
            print(f"DEBUG: Last paid date: {last_paid_date}")

            # Get existing rollup row for the last paid date (should already exist from processing above)
            roll = db.get(RollupDaily, (payload.finance_id, last_paid_date))
            if roll:
                print(f"DEBUG: Found rollup row for {last_paid_date}, current closed_cust: {roll.closed_cust}")
                roll.closed_cust += 1
                print(f"DEBUG: Updated closed_cust to: {roll.closed_cust}")
            else:
                print(f"DEBUG: ERROR - No rollup row found for finance_id={payload.finance_id}, date={last_paid_date}")
        
        # Fire owner notification for today's office collections (aggregate amount)
        # try:
        #     today = date.today()
        #     if payload.collector == "office":
        #         tot_today = 0
        #         for it in payload.data:
        #             if it.paid_date == today:
        #                 tot_today += int(it.principal_paid + it.interest_paid + (it.penalty or 0))
        #         if tot_today > 0:
        #             background_tasks.add_task(notify_bill_added_task, payload.finance_id, payload.hp_id, int(tot_today), str(today))
        # except Exception:
        #     pass

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        from routes.owner.overall_financials import full_recompute_all_months
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)
        
        return {
            "status": 200,
            "message": "Billing confirmed successfully. Monthly data is being recalculated in the background."
        }
    except HTTPException:
        raise
    except Exception as exc:
        print("exception is",exc)
        db.rollback()
        raise HTTPException(500, f"Internal error: {exc}")
