from fastapi import FastAPI, Depends, HTTPException, APIRouter,  Query, BackgroundTasks, Request
from sqlalchemy.orm import Session
import datetime
from datetime import date
import logging
from typing import Optional, List, Dict, Tuple
from collections import defaultdict
from pydantic import BaseModel
from sqlalchemy import (
    select, func, and_, literal, desc, asc, text, case
)
from decimal import Decimal, ROUND_HALF_UP
from models import LedgerTxn, Direction, Collector, PayMode,RollupDaily
from database import get_db
from models import Customer, LoanSchedule, ScheduleStatus, Loan, Finance, AuthUser, ExpoToken
from routes.owner.overall_financials import full_recompute_all_months
from routes.notifications import send_bill_notification, send_expo_notifications
from services.amount_in_hand_service import AmountInHandService


router = APIRouter(prefix="/add_billing", tags=["Billing"])
logger = logging.getLogger("routes.owner.billing")

def _get_finance_name(db: Session, finance_id: int) -> str:
    finance = db.get(Finance, finance_id)
    if finance and getattr(finance, "name", None):
        return finance.name
    return f"Finance {finance_id}"

async def send_auto_due_notification_task(finance_id: int, customer_name: str, hp_id: str,
                                         bill_amount: float, penalty_amount: float,
                                         user_role: str, transaction_date: date):
    """
    Send notification to owner tokens when office role adds auto dues for today only
    """
    try:
        # 1. Check if user role is office
        if user_role != "office":
            print(f"❌ SKIPPING NOTIFICATION: User role is {user_role}, not office")
            return {"status": "skipped", "reason": "Only office role triggers notifications"}

        # 2. Check if transaction date is today
        if transaction_date != date.today():
            print(f"❌ SKIPPING NOTIFICATION: Transaction date {transaction_date} is not today")
            return {"status": "skipped", "reason": "Notifications only sent for today's transactions"}

        # 3. Get finance details (finance_id, finance name) - need new DB session
        from database import get_db
        db = next(get_db())

        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            print(f"❌ Finance not found for ID: {finance_id}")
            return {"status": "error", "reason": "Finance not found"}

        finance_name = finance.name or f"Finance {finance_id}"

        # 4. Get owner phone numbers from finance table's owner_names field
        if not finance.owner_name:
            print(f"❌ No owner_names found in finance table for finance {finance_id}")
            return {"status": "no_owners", "reason": "No owner_names found in finance table"}

        # Extract phone numbers from owner_names structure [{naveen:7373675762}]
        owner_phones = []
        try:
            import json
            if isinstance(finance.owner_name, str):
                owner_data = json.loads(finance.owner_name)
            else:
                owner_data = finance.owner_name

            # Handle both list and dict formats
            if isinstance(owner_data, list):
                for owner_entry in owner_data:
                    if isinstance(owner_entry, dict):
                        for name, phone in owner_entry.items():
                            owner_phones.append(str(phone))
            elif isinstance(owner_data, dict):
                for name, phone in owner_data.items():
                    owner_phones.append(str(phone))

        except Exception as e:
            print(f"❌ Error parsing owner_names: {e}")
            return {"status": "error", "reason": f"Error parsing owner_names: {e}"}

        if not owner_phones:
            print(f"❌ No phone numbers extracted from owner_names")
            return {"status": "no_owners", "reason": "No phone numbers found in owner_names"}

        print(f"✅ Found {len(owner_phones)} owner phone numbers from finance table: {owner_phones}")

        # 5. Get all active and logged-in expo tokens for owners
        expo_tokens = db.query(ExpoToken).filter(
            ExpoToken.mobile_number.in_(owner_phones),
            ExpoToken.finance_id == finance_id,
            ExpoToken.role == "owner",
            ExpoToken.is_active == True,
            ExpoToken.is_logged_in == True
        ).all()

        if not expo_tokens:
            print(f"❌ No active logged-in expo tokens found for owners")
            return {"status": "no_tokens", "reason": "No active logged-in expo tokens found for owners"}

        print(f"✅ Found {len(expo_tokens)} active expo tokens for owners")

        # 6. Prepare notification content with finance name
        total_amount = bill_amount + penalty_amount
        title = f"💰 Payment Collected - {finance_name}"

        body_parts = [
            f"▪️ Finance: {finance_name}",
            f"▪️ Customer: {customer_name}",
            f"▪️ HP ID: {hp_id or 'N/A'}",
            f"▪️ Due Amount: ₹{bill_amount:,.2f}"
        ]

        if penalty_amount > 0:
            body_parts.append(f"▪️ Penalty: ₹{penalty_amount:,.2f}")

        body_parts.extend([
            "━━━━━━━━━━━━━━━━",
            f"💰 Total: ₹{total_amount:,.2f}"
        ])

        body = "\n".join(body_parts)

        # 7. Send notifications to all expo tokens
        expo_messages = []
        for token in expo_tokens:
            message = {
                "to": token.expo_token,
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": {
                    "type": "bill_payment",
                    "finance_id": finance_id,
                    "customer_name": customer_name,
                    "hp_id": hp_id,
                    "bill_amount": bill_amount,
                    "penalty_amount": penalty_amount,
                    "total_amount": total_amount,
                    "date": date.today().isoformat()
                }
            }
            expo_messages.append(message)

        print(f"📱 Sending notifications to {len(expo_messages)} devices")

        # Send notifications using existing working function
        expo_results = await send_expo_notifications(expo_messages)

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")

        print(f"✅ Notification sent successfully to {success_count}/{len(expo_messages)} tokens")

        return {
            "status": "sent",
            "message": f"Notifications sent to {success_count} owner devices",
            "details": {
                "finance_name": finance_name,
                "successful_sends": success_count,
                "total_tokens": len(expo_tokens),
                "customer_name": customer_name,
                "total_amount": total_amount
            }
        }

    except Exception as e:
        print(f"❌ Error in send_auto_due_notification: {str(e)}")
        return {"status": "error", "message": str(e)}


class PendingDuesResponse(BaseModel):
    due_count: int
    due_amount: Decimal
    total_late_days: int
    paid_due_count:int


@router.get("/pending_dues")
async def get_pending_dues(
    finance_id: int = Query(...),
    hp_id: str = Query(...),
    db: Session = Depends(get_db),
):


    customer = db.query(Customer).filter(Customer.finance_id==finance_id,Customer.hp_id == hp_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")
    loan = db.query(Loan).filter(Loan.customer_id == customer.customer_id, Loan.status == "active").first()
    if not loan:
        raise HTTPException(status_code=404, detail="Active loan not found.")
    today = date.today()
    pending = db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan.loan_id,
        LoanSchedule.status == ScheduleStatus.pending,
        LoanSchedule.due_date <= today
    ).order_by(LoanSchedule.due_date).all()
    due_count = len(pending)
    if due_count == 0:
        paid_count = db.query(LoanSchedule).filter(
            LoanSchedule.loan_id == loan.loan_id,
            LoanSchedule.status != ScheduleStatus.pending
        ).count()
        if not paid_count:
            paid_count=0

        return PendingDuesResponse(due_count=0, due_amount=Decimal('0'), total_late_days=0,paid_due_count=paid_count)

    next_sched = pending[0]
    due_amount = next_sched.principal_due + next_sched.interest_due
    total_late_days = sum((today - s.due_date).days for s in pending)
    paid_count = db.query(LoanSchedule).filter(
            LoanSchedule.loan_id == loan.loan_id,
            LoanSchedule.status != ScheduleStatus.pending
        ).count()
    if not paid_count:
            paid_count=0
    return PendingDuesResponse(
        due_count=due_count,
        due_amount=due_amount,
        total_late_days=total_late_days,
        paid_due_count=paid_count
    )


class BillingPayload(BaseModel):
    finance_id: int
    hp_id: str
    amount_paid: Decimal
    paid_date: date
    penalty: Optional[Decimal] = None


class ScheduleUpdate(BaseModel):
    due_number: int
    schedule_id: int
    principal_paid: Decimal
    interest_paid: Decimal
    status: ScheduleStatus
    paid_date: date
    penalty: Optional[Decimal] = None
    due_date: date
    late_days: int = 0

# Confirm payload includes the updates
class ConfirmPayload(BaseModel):
    finance_id: int
    hp_id: str
    collector:str
    pay_mode:str
    user_role: Optional[str] = None
    office_amount: Optional[int] = None
    owner_amount: Optional[int] = None
    data:List[ScheduleUpdate]


@router.post("/preview_billing")
async def preview_billing(
    payload: BillingPayload,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Calculate schedule updates including due number, without writing to DB.
    Returns list of ScheduleUpdate for client confirmation.
    """

    finance_name = _get_finance_name(db, payload.finance_id)
    logger.info(
        "BILLING: preview_billing request finance_id=%s finance_name=%s hp_id=%s",
        payload.finance_id,
        finance_name,
        payload.hp_id,
    )
    # 1️⃣ Fetch customer and active loanp
    #print(f"Preview billing request - Finance ID: {payload.finance_id}, HP ID: {payload.hp_id}")
    
    customer = db.query(Customer).filter(
        Customer.finance_id == payload.finance_id,
        Customer.hp_id == payload.hp_id
    ).first()
    
    if not customer:
        print(f"❌ Customer not found - Finance ID: {payload.finance_id}, HP ID: {payload.hp_id}")
        # Let's check what customers exist for this finance_id
        existing_customers = db.query(Customer.hp_id).filter(Customer.finance_id == payload.finance_id).all()
        print(f"Available HP IDs for finance_id {payload.finance_id}: {[c.hp_id for c in existing_customers]}")
        raise HTTPException(status_code=404, detail=f"Customer not found for HP ID {payload.hp_id} in finance {payload.finance_id}")
    
    print(f"✅ Customer found - ID: {customer.customer_id}, Name: {customer.full_name}")
    
    loan = db.query(Loan).filter(
        Loan.customer_id == customer.customer_id,
        Loan.status != "closed"
    ).first()
    
    if not loan:
        print(f"❌ Active loan not found for customer {customer.customer_id}")
        # Check what loans exist for this customer
        all_loans = db.query(Loan.loan_id, Loan.status).filter(Loan.customer_id == customer.customer_id).all()
        print(f"Available loans for customer {customer.customer_id}: {[(l.loan_id, l.status) for l in all_loans]}")
        raise HTTPException(status_code=404, detail=f"No active loan found for customer {customer.full_name} (HP ID: {payload.hp_id})")
    
    print(f"✅ Active loan found - ID: {loan.loan_id}, Amount: {loan.loan_amount}")

    # 2️⃣ Load all schedules ordered by due_date
    full_schedules = db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan.loan_id
    ).order_by(LoanSchedule.due_date).all()

    pending = [s for s in full_schedules if s.status == ScheduleStatus.pending]
    if not pending:
        print("naveen")
        return {"status": 200, "message": "No pending schedules left to pay"}

    remaining = payload.amount_paid
    preview: List[ScheduleUpdate] = []

    # CASE A: Partial on first pending schedule
    first = pending[0]
    full_due_first = first.principal_due + first.interest_due
    if remaining < full_due_first:
        principal_due_first = first.principal_due
        interest_due_first = first.interest_due
        # Calculate allocations depending on whether principal can be fully covered
        if remaining >= principal_due_first:
            # Cover principal first, whatever remains goes to interest (even if less than due)
            principal_allocation = principal_due_first.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            interest_allocation = (remaining - principal_allocation).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if interest_allocation < Decimal("0"):
                interest_allocation = Decimal("0.00")
        else:
            # Fallback to existing behaviour: ensure a small portion hits interest
            interest_allocation = min(Decimal("10"), remaining).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            principal_allocation = (remaining - interest_allocation).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if principal_allocation < Decimal("0"):
                principal_allocation = Decimal("0.00")
                interest_allocation = remaining.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        # Ensure allocations don't exceed remaining due to rounding
        if principal_allocation + interest_allocation > remaining:
            interest_allocation = (remaining - principal_allocation).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if interest_allocation < Decimal("0"):
                interest_allocation = Decimal("0.00")
                principal_allocation = remaining.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        due_num = full_schedules.index(first) + 1
        # Calculate late days
        late_days = max(0, (payload.paid_date - first.due_date).days)
        preview.append(ScheduleUpdate(
            due_number=due_num,
            schedule_id=first.schedule_id,
            interest_paid=interest_allocation,
            principal_paid=principal_allocation,
            status=ScheduleStatus.partial,
            paid_date=payload.paid_date,
            penalty=payload.penalty,
            due_date=first.due_date,                 # ← added
            late_days=late_days,
        ))

        
        return {"status": 200, "data": preview}

    # CASE B: Pay full pending schedules sequentially
    paid_list = []
    penalty_applied = False
    for sched in pending:
        full_due = sched.principal_due + sched.interest_due
        if remaining >= full_due:
            due_num = full_schedules.index(sched) + 1
            # Calculate late days
            late_days = max(0, (payload.paid_date - sched.due_date).days)
            
            # Apply penalty to the first schedule only
            schedule_penalty = None
            if not penalty_applied and payload.penalty:
                schedule_penalty = payload.penalty
                penalty_applied = True
            
            preview.append(ScheduleUpdate(
                due_number=due_num,
                schedule_id=sched.schedule_id,
                interest_paid=sched.interest_due,
                principal_paid=sched.principal_due,
                status=ScheduleStatus.paid,
                paid_date=payload.paid_date,
                penalty=schedule_penalty,
                due_date=sched.due_date,             # ← added
                late_days=late_days,
            ))
            remaining -= full_due
            paid_list.append(sched)
        else:
            break

    # CASE C: Handle leftover on next pending schedule
    if remaining > 0 and paid_list:
        last_paid = paid_list[-1]
        idx_next = pending.index(last_paid) + 1
        if idx_next < len(pending):
            next_sched = pending[idx_next]
            due_num_next = full_schedules.index(next_sched) + 1
            threshold = (next_sched.principal_due + next_sched.interest_due) * Decimal('0.40')

            if remaining <= threshold:
                # merge into last_paid entry
                for entry in preview:
                    if entry.schedule_id == last_paid.schedule_id:
                        entry.principal_paid += remaining
                        entry.status = ScheduleStatus.overdue
                        entry.paid_date = payload.paid_date
                        # Only apply penalty if not already applied
                        if not penalty_applied and payload.penalty:
                            entry.penalty = payload.penalty
                        # entry.due_date already set in CASE B creation
                        if getattr(entry, "due_date", None) is None:
                            entry.due_date = last_paid.due_date    # safety
                        break
                remaining = Decimal('0')
            else:
                # pay next_sched (interest then principal)
                interest_to_pay = min(next_sched.interest_due, remaining)
                principal_to_pay = min(next_sched.principal_due, remaining - interest_to_pay)
                # Calculate late days
                late_days = max(0, (payload.paid_date - next_sched.due_date).days)
                # Apply penalty to next schedule if not already applied
                next_penalty = None
                if not penalty_applied and payload.penalty:
                    next_penalty = payload.penalty
                
                preview.append(ScheduleUpdate(
                    due_number=due_num_next,
                    schedule_id=next_sched.schedule_id,
                    interest_paid=interest_to_pay,
                    principal_paid=principal_to_pay,
                    status=(ScheduleStatus.paid if (
                        interest_to_pay == next_sched.interest_due and
                        principal_to_pay == next_sched.principal_due
                    ) else ScheduleStatus.partial),
                    paid_date=payload.paid_date,
                    penalty=next_penalty,
                    due_date=next_sched.due_date,      # ← added
                    late_days=late_days,
                ))
                remaining -= (interest_to_pay + principal_to_pay)
        else:
            # No next pending: merge into last_paid
            for entry in preview:
                if entry.schedule_id == last_paid.schedule_id:
                    entry.principal_paid += remaining
                    entry.status = ScheduleStatus.overdue
                    entry.paid_date = payload.paid_date
                    # Only apply penalty if not already applied
                    if not penalty_applied and payload.penalty:
                        entry.penalty = payload.penalty
                    if getattr(entry, "due_date", None) is None:
                        entry.due_date = last_paid.due_date        # safety
                    break
            remaining = Decimal('0')

    print("Preview billing result:", preview)
    return {"status": 200, "data": preview}




_NUM_FIELDS = (
    "loans","dc","principal","interest","penalty","expense",
    "profit","amount_in_hand","office","owner","due",
    "new_cust","closed_cust","vehicle_bought","vehicle_sold","vehicle_expense"
)

def _zero_out_nulls(row: RollupDaily) -> None:
    for f in _NUM_FIELDS:
        if getattr(row, f, None) is None:
            setattr(row, f, 0)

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

def _ensure_rollup_row_local(db: Session, finance_id: int, roll_date: date) -> RollupDaily:
    """
    Row-local initializer:
      - If row exists (or pending in this session): return it (and zero-out any NULLs).
      - If row doesn't exist:
          * If roll_date == today OR latest date for finance: carry forward amount_in_hand, office, owner; others = 0.
          * Else: set ALL fields to 0 (NO carry-forward for historical dates).
    """
    # Guard against duplicate inserts in the same transaction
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
        # *** IMPORTANT: No carry-forward for historical dates (not latest) ***
        prev_amt = 0
        prev_office = 0
        prev_owner = 0

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=prev_amt, office=prev_office, owner=prev_owner, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row

def _to_collector_enum(s: str) -> Collector:
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector (office|owner|both)")

def _to_paymode_enum(s: str) -> PayMode:
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode")

def _alloc_split_for_due(
    collector: Collector,
    due_total: int,
    grand_office: int | None,
    grand_owner:  int | None,
    grand_total:  int
) -> Tuple[int, int]:
    """
    Return (office_share_for_this_due, owner_share_for_this_due).
    - office/owner → 100/0 or 0/100 of due_total.
    - both → proportional split of the provided *grand* split across each due.
      If grand split not provided, default 50/50 per due.
    """
    if collector == Collector.office:
        return due_total, 0
    if collector == Collector.owner:
        return 0, due_total

    # both
    if grand_office is None or grand_owner is None or grand_total <= 0:
        # fallback 50/50 on this due
        o = due_total // 2
        return o, due_total - o

    # proportional to grand split; round office, remainder to owner
    o = round(due_total * (grand_office / grand_total))
    if o < 0: o = 0
    if o > due_total: o = due_total
    return o, due_total - o
# =============================================================

# Removed _latest_rollup_row function - no longer needed with AmountInHandService

@router.post("/confirm_billing")
async def confirm_billing(
    payload: ConfirmPayload,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    finance_name = _get_finance_name(db, payload.finance_id)
    logger.info(
        "BILLING: confirm_billing request finance_id=%s finance_name=%s hp_id=%s",
        payload.finance_id,
        finance_name,
        payload.hp_id
    )
    # 1) Resolve customer + active loan
    customer = db.query(Customer).filter(
        Customer.finance_id == payload.finance_id,
        Customer.hp_id == payload.hp_id
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")

    loan = db.query(Loan).filter(
        Loan.customer_id == customer.customer_id,
        Loan.status != "closed"
    ).first()
    if not loan:
        raise HTTPException(status_code=404, detail="Active loan not found.")

    # 2) Fetch schedules to be updated
    upd_ids = [u.schedule_id for u in payload.data]
    schedules = db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan.loan_id,
        LoanSchedule.schedule_id.in_(upd_ids)
    ).all()
    by_id = {s.schedule_id: s for s in schedules}
    missing = set(upd_ids) - set(by_id.keys())
    if missing:
        raise HTTPException(status_code=400, detail=f"Schedules not found: {sorted(missing)}")

    # All entries are for one day in your flow; use the first one’s date
    roll_date: date = payload.data[0].paid_date

    # 3) Write schedule edits (row-local)
    for upd in payload.data:
        sched = by_id[upd.schedule_id]
        sched.principal_paid = upd.principal_paid
        sched.interest_paid  = upd.interest_paid
        sched.status         = upd.status
        sched.paid_date      = upd.paid_date
        sched.due_date       = upd.due_date
        if upd.penalty is not None:
            sched.penalty = upd.penalty
    db.flush()

    # 4) Validate split
    coll_enum = _to_collector_enum(payload.collector)
    pay_mode  = _to_paymode_enum(payload.pay_mode)

    grand_pr  = sum(int(u.principal_paid or 0) for u in payload.data)
    grand_in  = sum(int(u.interest_paid  or 0) for u in payload.data)
    grand_pe  = sum(int((u.penalty or 0))       for u in payload.data)
    grand_total = grand_pr + grand_in + grand_pe

    if coll_enum == Collector.both:
        if payload.office_amount is None or payload.owner_amount is None:
            raise HTTPException(status_code=400, detail="Provide office_amount and owner_amount when collector='both'")
        if int(payload.office_amount) + int(payload.owner_amount) != grand_total:
            raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total paid (P+I+penalty)")

    # 5) Group updates by paid_date - same paid date = same transaction
    items_by_paid_date: Dict[date, List[ScheduleUpdate]] = defaultdict(list)
    for upd in payload.data:
        items_by_paid_date[upd.paid_date].append(upd)

    # 6) Create ledger entries - ONE transaction group per unique paid_date
    date_suffix = datetime.datetime.now().strftime("%d%m%y")

    for paid_date in sorted(items_by_paid_date.keys()):
        paid_date_items = items_by_paid_date[paid_date]

        # Create unique txn_group for this paid date
        txn_group = int(paid_date.strftime("%Y%m%d") + date_suffix)

        # Calculate combined total for this paid date group
        combined_total_for_date = sum(
            int(it.principal_paid + it.interest_paid + (it.penalty or 0))
            for it in paid_date_items
        )

        per_day_office_sum = 0
        per_day_owner_sum  = 0

        for upd in paid_date_items:
            due_total = int(upd.principal_paid + upd.interest_paid + (upd.penalty or 0))
            o_share, w_share = _alloc_split_for_due(
                coll_enum, due_total,
                int(payload.office_amount) if payload.office_amount is not None else None,
                int(payload.owner_amount)  if payload.owner_amount  is not None else None,
                grand_total
            )
            per_day_office_sum += o_share
            per_day_owner_sum  += w_share

            # principal
            if upd.principal_paid and int(upd.principal_paid) > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=upd.due_number,
                    txn_date=upd.paid_date,
                    direction=Direction.IN,
                    amount=upd.principal_paid,
                    source="principal",
                    ref_id=upd.schedule_id,
                    customer_id=customer.customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_mode,
                    office_amount=o_share,
                    owner_amount=w_share,
                ))
            # interest
            if upd.interest_paid and int(upd.interest_paid) > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=upd.due_number,
                    txn_date=upd.paid_date,
                    direction=Direction.IN,
                    amount=upd.interest_paid,
                    source="interest",
                    ref_id=upd.schedule_id,
                    customer_id=customer.customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_mode,
                    office_amount=o_share,
                    owner_amount=w_share,
                ))
            # penalty
            if upd.penalty and int(upd.penalty) > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=upd.due_number,
                    txn_date=upd.paid_date,
                    direction=Direction.IN,
                    amount=upd.penalty,
                    source="penalty",
                    ref_id=upd.schedule_id,
                    customer_id=customer.customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_mode,
                    office_amount=o_share,
                    owner_amount=w_share,
                ))

    rollup = _ensure_rollup_row_local(db, payload.finance_id, roll_date)

    total_principal = grand_pr
    total_interest  = grand_in
    total_penalty   = grand_pe
    total_amount    = grand_total

    # PRESERVE: Update rollup fields for profit and business tracking
    rollup.principal      += int(total_principal)
    rollup.interest       += int(total_interest)
    rollup.penalty        += int(total_penalty)
    rollup.profit         += int(total_interest + total_penalty)
    rollup.due            += int(total_principal + total_interest)

    # Calculate office/owner deltas for amount in hand
    if coll_enum == Collector.office:
        office_delta = int(total_amount)
        owner_delta = 0
    elif coll_enum == Collector.owner:
        office_delta = 0
        owner_delta = int(total_amount)
    else:
        # both → use per-due accumulation (calculated above)
        office_delta = int(per_day_office_sum)
        owner_delta = int(per_day_owner_sum)

    # CHANGED: Use AmountInHandService ONLY for amount in hand tracking (not rollup.amount_in_hand/office/owner)
    print(f"Billing payment applied: office={office_delta}, owner={owner_delta}, total={total_amount}")
    AmountInHandService.apply_transaction_delta(
        finance_id=payload.finance_id,
        delta_office=office_delta,
        delta_owner=owner_delta,
        db=db,
        source_description=f"Billing payment: HP-{payload.hp_id}, P={total_principal}, I={total_interest}, Pen={total_penalty}, Collector={coll_enum.value}, Date={roll_date}"
    )

    db.commit()

    # 🔔 NEW: Send notification to owners for auto dues only
    try:
        # Only send notifications for auto dues (not manual billing)
        # This endpoint is used by adddue.jsx (auto tab), not manual billing
        print(f"🔔 Attempting to send auto due notification...")
        print(f"   User Role: {payload.user_role}")
        print(f"   Transaction Date: {roll_date}")
        print(f"   Finance ID: {payload.finance_id}")

        # Calculate amounts
        bill_amount = grand_pr + grand_in  # Principal + Interest
        penalty_amount = grand_pe          # Penalty

        # Send notification using background task (async)
        background_tasks.add_task(
            send_auto_due_notification_task,
            finance_id=payload.finance_id,
            customer_name=customer.full_name,
            hp_id=customer.hp_id,
            bill_amount=float(bill_amount),
            penalty_amount=float(penalty_amount),
            user_role=payload.user_role or "unknown",
            transaction_date=roll_date
        )

        print(f"✅ Notification task added to background queue")

    except Exception as e:
        # Don't block billing on notification failures
        print(f"⚠️ Notification error (non-blocking): {str(e)}")
        pass

    # Start background recompute for ALL months (don't wait for it)
    print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
    background_tasks.add_task(full_recompute_all_months, payload.finance_id)
    
    return {"status": 200, "data": {"txn_group": txn_group}}

class HpKpiResponse(BaseModel):
    loan_id: int
    hp_id: str
    paid_dues: float               # == due amount (principal + interest) from any one row
    pending_dues: int              # == progress_card.actual_due_count - actual_paid_due
    pending_amount: float          # == pending_stats.pending_amt_today
    pending_due_late_days: int  
    customer_id:int   # == pending_stats.late_days

from datetime import date
from typing import Optional
from sqlalchemy import select, func, case, and_

@router.get("/get_data")
async def kpis_by_hp_min(
    finance_id: int = Query(...),
    hp_id: str = Query(..., description="HP ID of the customer"),
    db: Session = Depends(get_db),
):
    try:
        finance_name = _get_finance_name(db, finance_id)

        # 1) Resolve customer
        cust_row = (
            db.execute(
                select(Customer.customer_id)
                .where(Customer.finance_id == finance_id, Customer.hp_id == hp_id)
                .limit(1)
            ).first()
        )
        if not cust_row:
            raise HTTPException(status_code=404, detail="Customer not found")
        customer_id = cust_row.customer_id

        # 2) Latest loan (highest loan_id)
        loan: Optional[Loan] = (
            db.execute(
                select(Loan)
                .where(Loan.customer_id == customer_id)
                .order_by(Loan.loan_id.desc())
                .limit(1)
            ).scalars().first()
        )
        if not loan:
            raise HTTPException(status_code=404, detail="No loans for this customer")

        today = date.today()
        PENDING = ScheduleStatus.pending

        # Build expressions
        full_due_pi = (LoanSchedule.principal_due + LoanSchedule.interest_due)
        
        # If you want to subtract ONLY principal paid, replace the next line with:
        # paid_pi = func.coalesce(LoanSchedule.principal_paid, 0)
        paid_pi = (func.coalesce(LoanSchedule.principal_paid, 0) +
                   func.coalesce(LoanSchedule.interest_paid, 0))

        agg = (
            db.query(
                # Count dues up to today that are still pending
                func.count(
                    case((and_(LoanSchedule.due_date <= today,
                               LoanSchedule.status == PENDING), 1))
                ).label("pending_due_count"),

                # Get due amount (principal + interest) from any one row - using first available row
                func.max(full_due_pi).label("due_amount"),

                # Sum full due (P+I) for all dues up to today
                func.sum(
                    case((LoanSchedule.due_date <= today, full_due_pi), else_=0)
                ).label("full_due_upto_today"),

                # Sum amounts paid (P+I) for all dues up to today
                func.sum(
                    case((LoanSchedule.due_date <= today, paid_pi), else_=0)
                ).label("paid_pi_upto_today"),

                # Late days for dues that are pending and overdue
                func.sum(
                    case(
                        (and_(LoanSchedule.status == PENDING,
                              LoanSchedule.due_date < today),
                         func.datediff(today, LoanSchedule.due_date)),
                        else_=0,
                    )
                ).label("late_days_pending"),
            )
            .filter(LoanSchedule.loan_id == loan.loan_id)
            .one()
        )

        pending_due_count = int(agg.pending_due_count or 0)
        due_amount        = float(agg.due_amount or 0)

        full_due_sum = agg.full_due_upto_today or 0
        paid_sum     = agg.paid_pi_upto_today or 0
        pending_amount = float(full_due_sum - paid_sum)  # cap to >= 0 if you prefer

        resp = HpKpiResponse(
            loan_id=loan.loan_id,
            customer_id=customer_id,
            hp_id=hp_id,
            paid_dues=due_amount,
            pending_dues=pending_due_count,
            pending_amount=pending_amount,
            pending_due_late_days=int(agg.late_days_pending or 0),
        )
        return {"status": 200, "data": resp}

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
