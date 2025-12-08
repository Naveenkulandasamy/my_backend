# loans_closure.py — drop-in (rollup rules aligned with dues/expenses)

from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR
from typing import List, Dict, Any, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import (
    Loan, LoanSchedule, LoanStatus, ScheduleStatus,
    LedgerTxn, RollupDaily, Direction, Collector, PayMode, Customer, Finance, ExpoToken, ClosedLoan
)
from routes.owner.overall_financials import full_recompute_all_months
from routes.notifications import send_expo_notifications

router = APIRouter(prefix="/loans", tags=["loans"])

async def send_loan_closure_notification_task(finance_id: int, customer_name: str, hp_id: str,
                                             total_amount: float, principal: float,
                                             interest: float, penalty: float,
                                             user_role: str, closure_date: date):
    """
    Send notification to owner tokens when office user closes a loan for today's date
    """
    try:
        # 1. Check if user role is office
        if user_role != "office":
            print(f"❌ SKIPPING LOAN CLOSURE NOTIFICATION: User role is {user_role}, not office")
            return {"status": "skipped", "reason": "Only office role triggers loan closure notifications"}

        # 2. Check if closure date is today
        if closure_date != date.today():
            print(f"❌ SKIPPING LOAN CLOSURE NOTIFICATION: Closure date {closure_date} is not today")
            return {"status": "skipped", "reason": "Notifications only sent for today's loan closures"}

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

        # Extract phone numbers from owner_names structure [{name:phone}]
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

        # 6. Prepare notification content with all required closure details
        title = f"✅ {total_amount} - Loan Closed"

        body_parts = [
            f"▪️ Finance: {finance_name}",
            f"▪️ Customer: {customer_name}",
            f"▪️ HP ID: {hp_id}",
            f"▪️ Total Amount: ₹{total_amount:,.2f}",
            f"▪️ Principal: ₹{principal:,.2f}",
            f"▪️ Interest: ₹{interest:,.2f}"
        ]

        # Add penalty if it exists
        if penalty > 0:
            body_parts.append(f"▪️ Penalty: ₹{penalty:,.2f}")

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
                    "type": "loan_closure",
                    "finance_id": finance_id,
                    "customer_name": customer_name,
                    "hp_id": hp_id,
                    "total_amount": total_amount,
                    "principal": principal,
                    "interest": interest,
                    "penalty": penalty,
                    "date": closure_date.isoformat()
                }
            }
            expo_messages.append(message)

        print(f"📱 Sending loan closure notifications to {len(expo_messages)} devices")

        # Send notifications using existing working function
        expo_results = await send_expo_notifications(expo_messages)

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")

        print(f"✅ Loan closure notification sent successfully to {success_count}/{len(expo_messages)} tokens")

        return {
            "status": "sent",
            "message": f"Loan closure notifications sent to {success_count} owner devices",
            "details": {
                "finance_name": finance_name,
                "successful_sends": success_count,
                "total_tokens": len(expo_tokens),
                "customer_name": customer_name,
                "hp_id": hp_id,
                "total_amount": total_amount
            }
        }

    except Exception as e:
        print(f"❌ Error in send_loan_closure_notification_task: {str(e)}")
        return {"status": "error", "message": str(e)}

# ─────────────────────────────────────────
#                Helpers
# ─────────────────────────────────────────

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

def _ensure_rollup(db: Session, finance_id: int, roll_date: date) -> RollupDaily:
    """
    Ensure a rollup row exists for roll_date.

    Rules you standardized:
      • Duplicate-INSERT guard (check Session.new).
      • If row exists: return it (zero-out nulls).
      • If missing:
          - If roll_date == today: carry-forward amount_in_hand, office, owner from latest prior day.
          - Else: initialize ALL numeric fields to 0 (no carry-forward).
    """
    # dup guard within same transaction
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

    today = date.today()
    if roll_date == today:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        prev_amt = int(prev.amount_in_hand) if prev and prev.amount_in_hand is not None else 0
        prev_off = int(prev.office)         if prev and prev.office         is not None else 0
        prev_own = int(prev.owner)          if prev and prev.owner          is not None else 0
    else:
        prev_amt = prev_off = prev_own = 0

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=prev_amt, office=prev_off, owner=prev_own, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row

def _mirror_to_latest_if_needed(db: Session, finance_id: int, on_date: date,
                                delta_aih: int, delta_off: int, delta_own: int):
    """
    Mirror the day’s net deltas to the latest row ONLY if on_date != latest.roll_date.
    Do nothing if editing latest.
    """
    if (delta_aih or delta_off or delta_own):
        last = _latest_rollup_row(db, finance_id)
        if last and last.roll_date != on_date:
            last.amount_in_hand += int(delta_aih)
            last.office         += int(delta_off)
            last.owner          += int(delta_own)

def _apply_receipt_no_propagation(db: Session, finance_id: int, on_date: date,
                                  d_pr: int, d_in: int, d_pe: int,
                                  collector: str,
                                  office_share_row: int, owner_share_row: int) -> Tuple[int,int,int]:
    """
    Apply receipt deltas ONLY on the given day row (no forward propagation).
    Returns (aih_delta, office_delta, owner_delta) that hit this row.
    """
    d_pr = int(d_pr or 0)
    d_in = int(d_in or 0)
    d_pe = int(d_pe or 0)
    d_amt = d_pr + d_in + d_pe

    row = _ensure_rollup(db, finance_id, on_date)
    _zero_out_nulls(row)

    row.principal      += d_pr
    row.interest       += d_in
    row.penalty        += d_pe
    row.profit         += (d_in + d_pe)
    row.amount_in_hand += d_amt
    row.due            += (d_pr + d_in)

    if collector == "office":
        row.office += d_amt
        off_delta, own_delta = d_amt, 0
    elif collector == "owner":
        row.owner  += d_amt
        off_delta, own_delta = 0, d_amt
    elif collector == "both":
        o = int(office_share_row or 0)
        w = int(owner_share_row or 0)
        row.office += o
        row.owner  += w
        off_delta, own_delta = o, w
    else:
        # fallback to office
        row.office += d_amt
        off_delta, own_delta = d_amt, 0

    return (d_amt, off_delta, own_delta)

def _split_integer_rupees(total: Decimal, n: int) -> List[Decimal]:
    """
    Split `total` across `n` items as integer rupees:
      first n-1 get rounded to nearest 50/100; last gets the remainder (sum==total).
    """
    if n <= 0:
        return []
    if n == 1:
        return [total.quantize(Decimal("0.00"))]

    # Calculate base amount per due
    base = (total / n).to_integral_value(rounding=ROUND_FLOOR)

    # Round to nearest 100 or 50
    def round_to_nearest_50_or_100(amount: Decimal) -> Decimal:
        amt = int(amount)
        # Try rounding to nearest 100
        rounded_100 = (amt // 100) * 100
        # Try rounding to nearest 50
        rounded_50 = (amt // 50) * 50

        # Use the nearest 100 if it's close enough, otherwise use 50
        if amt >= 100:
            return Decimal(rounded_100)
        else:
            return Decimal(rounded_50)

    # Round base amount for first n-1 dues
    rounded_base = round_to_nearest_50_or_100(base)
    shares = [Decimal(rounded_base)] * (n - 1)

    # Calculate used amount
    used = rounded_base * (n - 1)

    # Last due gets all remaining amount
    shares.append((total - used).quantize(Decimal("0.00")))
    return [s.quantize(Decimal("0.00")) for s in shares]

def _due_number_for(db: Session, loan_id: int, sched_due_date: date) -> int:
    return db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan_id,
        LoanSchedule.due_date <= sched_due_date
    ).count()

def _validate_grand_split(collector: str, grand_total: int,
                          office_amount: Optional[int], owner_amount: Optional[int]) -> Tuple[int, int, str]:
    if collector == "office":
        return int(grand_total), 0, "office"
    if collector == "owner":
        return 0, int(grand_total), "owner"
    # both
    o = int(office_amount or 0)
    w = int(owner_amount  or 0)
    if o + w != int(grand_total):
        raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal combined total")
    return o, w, "both"

def _to_collector_enum(s: str) -> Collector:
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector")

def _to_paymode_enum(s: str) -> PayMode:
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode")

# ─────────────────────────────────────────
#                Schemas
# ─────────────────────────────────────────

class PreviewClosurePayload(BaseModel):
    loan_id: int
    principal: int
    interest: int
    penalty:  int
    paid_date: date
    collector: str
    finance_id: int
    user_role: Optional[str] = None
    pay_mode: str
    office_amount: Optional[int] = None
    owner_amount:  Optional[int] = None

class CloseClosurePayload(PreviewClosurePayload):
    new_status: LoanStatus

class ClosureRow(BaseModel):
    schedule_id: int
    due_number: int
    due_date: date
    paid_date: date
    principal: int
    interest: int
    penalty:  int
    total:    int

class ClosureSummary(BaseModel):
    filling_dues_count: int
    totals_principal: int
    totals_interest:  int
    totals_penalty:   int
    totals_grand:     int

class PreviewClosureResponse(BaseModel):
    status: int
    data: Dict[str, Any]

class CloseClosureResponse(BaseModel):
    status: int
    data: Dict[str, Any]

# ─────────────────────────────────────────
#                 Routes
# ─────────────────────────────────────────

@router.post("/preview_loan_closure", response_model=PreviewClosureResponse)
def preview_loan_closure(payload: PreviewClosurePayload, db: Session = Depends(get_db)):
    try:
        loan = db.get(Loan, payload.loan_id)
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        pending: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .filter(LoanSchedule.loan_id == payload.loan_id,
                    LoanSchedule.status == ScheduleStatus.pending)
            .order_by(LoanSchedule.due_date.asc(), LoanSchedule.schedule_id.asc())
            .all()
        )
        if not pending:
            raise HTTPException(status_code=404, detail="No pending schedules for this loan")

        n = len(pending)
        P = Decimal(payload.principal)
        I = Decimal(payload.interest)
        E = Decimal(payload.penalty)

        if P < 0 or I < 0 or E < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        p_shares = _split_integer_rupees(P, n)
        i_shares = _split_integer_rupees(I, n)

        rows: List[ClosureRow] = []
        for idx, s in enumerate(pending):
            due_no = _due_number_for(db, payload.loan_id, s.due_date)
            pen = (E if idx == n - 1 else Decimal("0"))
            total = (p_shares[idx] + i_shares[idx] + pen)
            rows.append(ClosureRow(
                schedule_id=s.schedule_id,
                due_number=due_no,
                due_date=s.due_date,
                paid_date=payload.paid_date,
                principal=int(p_shares[idx]),
                interest=int(i_shares[idx]),
                penalty=int(pen),
                total=int(total),
            ))

        summary = ClosureSummary(
            filling_dues_count=n,
            totals_principal=sum(r.principal for r in rows),
            totals_interest =sum(r.interest  for r in rows),
            totals_penalty  =sum(r.penalty   for r in rows),
            totals_grand    =sum(r.total     for r in rows),
        )

        return PreviewClosureResponse(status=200, data={"rows": [r.dict() for r in rows], "summary": summary.dict()})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

@router.post("/close_loan_closure", response_model=CloseClosureResponse)
def close_loan_closure(payload: CloseClosurePayload, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
  
    try:
        loan = db.get(Loan, payload.loan_id)
        print("finance id",payload.finance_id)
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        pending: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .filter(LoanSchedule.loan_id == payload.loan_id,
                    LoanSchedule.status == ScheduleStatus.pending)
            .order_by(LoanSchedule.due_date.asc(), LoanSchedule.schedule_id.asc())
            .all()
        )
        if not pending:
            raise HTTPException(status_code=404, detail="No pending schedules for this loan")

        n = len(pending)
        P = Decimal(payload.principal)
        I = Decimal(payload.interest)
        E = Decimal(payload.penalty)

        if P < 0 or I < 0 or E < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        p_shares = _split_integer_rupees(P, n)
        i_shares = _split_integer_rupees(I, n)

        # Validate collector & paymode
        coll_enum = _to_collector_enum(payload.collector)
        pay_enum  = _to_paymode_enum(payload.pay_mode)

        # Build output rows & mark schedules
        rows_out: List[ClosureRow] = []
        for idx, s in enumerate(pending):
            due_no = _due_number_for(db, payload.loan_id, s.due_date)
            pen = (E if idx == n - 1 else Decimal("0"))

            s.penalty        = int(pen)
            s.principal_paid = int(p_shares[idx])
            s.interest_paid  = int(i_shares[idx])
            s.paid_date      = payload.paid_date
            s.status         = ScheduleStatus.paid
            db.add(s)

            total = int(p_shares[idx] + i_shares[idx] + pen)
            rows_out.append(ClosureRow(
                schedule_id=s.schedule_id,
                due_number=due_no,
                due_date=s.due_date,
                paid_date=payload.paid_date,
                principal=int(p_shares[idx]),
                interest=int(i_shares[idx]),
                penalty=int(pen),
                total=total,
            ))

        # set loan status (you asked for status update here)
        loan.status = payload.new_status
        db.add(loan)

        # Check if loan is being closed to increment closed_cust in rollup
        is_closing_loan = (payload.new_status == LoanStatus.closed)

        # If loan is being closed, create a ClosedLoan record with the paid_date
        if is_closing_loan:
            # Check if a ClosedLoan record already exists for this loan
            existing_closed = db.query(ClosedLoan).filter(ClosedLoan.loan_id == payload.loan_id).first()
            if not existing_closed:
                closed_loan_record = ClosedLoan(
                    loan_id=payload.loan_id,
                    finance_id=payload.finance_id,
                    customer_id=loan.customer_id,
                    closed_date=payload.paid_date
                )
                db.add(closed_loan_record)

        # Combined day totals for rollup
        tot_p  = sum(r.principal for r in rows_out)
        tot_i  = sum(r.interest  for r in rows_out)
        tot_pe = sum(r.penalty   for r in rows_out)
        grand_total = int(tot_p + tot_i + tot_pe)

        # Validate/derive grand split, then compute per-row per-ledger splits
        office_total, owner_total, coll_str = _validate_grand_split(
            payload.collector, grand_total, payload.office_amount, payload.owner_amount
        )

        # ── Ledger: one group for this closure day, ref_id = schedule_id; per-row splits
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))
        customer_id = int(loan.customer_id)

        def _alloc_row_shares(row_amount: int) -> Tuple[int,int]:
            if coll_str == "office":
                return int(row_amount), 0
            if coll_str == "owner":
                return 0, int(row_amount)
            # both → proportional on each row
            if grand_total <= 0:
                return 0, 0
            o = round(row_amount * (office_total / grand_total))
            if o < 0: o = 0
            if o > row_amount: o = row_amount
            return int(o), int(row_amount - o)

        for r in rows_out:
            # principal row
            if r.principal > 0:
                o_share, w_share = _alloc_row_shares(r.principal)
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    created_at=datetime.now(),
                    direction=Direction.IN,
                    amount=int(r.principal),
                    source="principal",
                    ref_id=r.schedule_id,                # ← schedule ref
                    customer_id=customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_enum,
                    office_amount=int(o_share),
                    owner_amount=int(w_share),
                ))
            # interest row
            if r.interest > 0:
                o_share, w_share = _alloc_row_shares(r.interest)
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    created_at=datetime.now(),
                    direction=Direction.IN,
                    amount=int(r.interest),
                    source="interest",
                    ref_id=r.schedule_id,
                    customer_id=customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_enum,
                    office_amount=int(o_share),
                    owner_amount=int(w_share),
                ))
            # penalty row
            if r.penalty and r.penalty > 0:
                o_share, w_share = _alloc_row_shares(r.penalty)
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    created_at=datetime.now(),
                    direction=Direction.IN,
                    amount=int(r.penalty),
                    source="penalty",
                    ref_id=r.schedule_id,
                    customer_id=customer_id,
                    note="",
                    collector=coll_enum,
                    pay_mode=pay_enum,
                    office_amount=int(o_share),
                    owner_amount=int(w_share),
                ))

        # ── Rollup: row-local update on closure date, then mirror to latest if needed ──
        roll_date = payload.paid_date
        row = _ensure_rollup(db, payload.finance_id, roll_date)  # create if missing per carry-forward rule

        # Increment closed_cust if loan is being closed
        if is_closing_loan:
            row.closed_cust += 1

        # Apply on the day only
        aih_d, off_d, own_d = _apply_receipt_no_propagation(
            db, payload.finance_id, roll_date,
            d_pr=int(tot_p), d_in=int(tot_i), d_pe=int(tot_pe),
            collector=coll_str,
            office_share_row=office_total if coll_str == "both" else 0,
            owner_share_row=owner_total  if coll_str == "both" else 0,
        )

        # Mirror delta to latest ONLY if closure date is not latest
        _mirror_to_latest_if_needed(db, payload.finance_id, roll_date, aih_d, off_d if coll_str!="both" else office_total, own_d if coll_str!="both" else owner_total)

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)

        # 🔔 Send loan closure notification to owners
        try:
            print(f"🔔 Attempting to send loan closure notification...")
            print(f"   User Role: {payload.user_role}")
            print(f"   Closure Date: {payload.paid_date}")
            print(f"   Finance ID: {payload.finance_id}")
            print(f"   Loan ID: {payload.loan_id}")

            # Get customer details for notification
            customer = db.query(Customer).filter(Customer.customer_id == loan.customer_id).first()
            customer_name = customer.full_name if customer else "Unknown Customer"
            hp_id = customer.hp_id if customer else f"Loan {payload.loan_id}"

            # Calculate total amount
            total_amount = float(tot_p + tot_i + tot_pe)

            # Send notification using background task
            background_tasks.add_task(
                send_loan_closure_notification_task,
                finance_id=payload.finance_id,
                customer_name=customer_name,
                hp_id=hp_id,
                total_amount=total_amount,
                principal=float(tot_p),
                interest=float(tot_i),
                penalty=float(tot_pe),
                user_role=payload.user_role or "unknown",
                closure_date=payload.paid_date
            )

            print(f"✅ Loan closure notification task added to background queue")

        except Exception as e:
            # Don't block loan closure on notification failures
            print(f"⚠️ Loan closure notification error (non-blocking): {str(e)}")
            pass

        summary = ClosureSummary(
            filling_dues_count=len(rows_out),
            totals_principal=int(tot_p),
            totals_interest=int(tot_i),
            totals_penalty=int(tot_pe),
            totals_grand=int(tot_p + tot_i + tot_pe),
        )

        return CloseClosureResponse(
            status=200,
            data={
                "loan_id": loan.loan_id,
                "affected_rows": len(rows_out),
                "new_status": loan.status,
                "txn_group": txn_group,
                "rows": [r.dict() for r in rows_out],
                "summary": summary.dict(),
            }
        )

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
