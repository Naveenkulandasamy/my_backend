# routes/dues/update_dues.py
from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Dict, Any, List, Tuple

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

from database import get_db
from models import (
    LoanSchedule, Loan, LedgerTxn, RollupDaily,
    Direction, Collector, PayMode, ScheduleStatus
)
from routes.owner.overall_financials import full_recompute_all_months
from services.amount_in_hand_service import AmountInHandService

router = APIRouter(prefix="/update_dues", tags=["dues"])


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class EditDuePayload(BaseModel):
    schedule_id: int
    finance_id: int

    # new values (any can be omitted to keep old)
    principal_paid: Optional[int] = None
    interest_paid:  Optional[int] = None
    penalty:        Optional[int] = None
    paid_date:      Optional[date] = None
    status:         Optional[str] = None  # pending|paid|partial etc.

    # new split
    collector: str                  # "office" | "owner" | "both"
    office_amount: Optional[int] = None
    owner_amount:  Optional[int] = None

    pay_mode: Optional[str] = None  # "cash" | "upi" | "card" | "cheque" | ...


class EditDueResponse(BaseModel):
    status: int


class DeleteDuePayload(BaseModel):
    finance_id: int
    # Optional: only used as fallback if no ledger rows were found for the schedule
    collector: Optional[str] = None          # "office" | "owner" | "both"
    office_amount: Optional[int] = None
    owner_amount: Optional[int] = None


class DeleteDueResponse(BaseModel):
    status: int
    data: Dict[str, Any]


# ─────────────────────────────────────────────
#               Internal helpers
# ─────────────────────────────────────────────

def _get_schedule_ctx(db: Session, schedule_id: int):
    sched = (
        db.query(LoanSchedule)
        .options(joinedload(LoanSchedule.loan))
        .filter(LoanSchedule.schedule_id == schedule_id)
        .first()
    )
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if not sched.loan:
        raise HTTPException(status_code=404, detail="Loan not found for schedule")
    return sched, sched.loan, sched.loan.customer_id


def _latest_rollup_row(db: Session, finance_id: int) -> Optional["RollupDaily"]:
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )


def _ensure_rollup(db: Session, finance_id: int, roll_date: date) -> "RollupDaily":
    """
    Get or create a RollupDaily row.
    Rules:
      - If exists: return as-is (just make sure integers).
      - If new row and roll_date == today: carry-forward amount_in_hand/office/owner from latest prior day.
      - If new row and roll_date != today: create zeros (no carry-forward).
    Also prevents duplicate inserts within same session txn.
    """
    # Avoid duplicate INSERTs within the same transaction
    try:
        for obj in getattr(db, "new", set()):
            if isinstance(obj, RollupDaily) and obj.finance_id == finance_id and obj.roll_date == roll_date:
                return obj
    except Exception:
        pass

    row = db.get(RollupDaily, (finance_id, roll_date))
    if row:
        # zero out Nones
        for f in (
            "loans","dc","principal","interest","penalty","expense","profit",
            "amount_in_hand","office","owner","due","new_cust","closed_cust",
            "vehicle_bought","vehicle_sold","vehicle_expense"
        ):
            if getattr(row, f, None) is None:
                setattr(row, f, 0)
        return row

    if roll_date == date.today():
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
        amount_in_hand=prev_amt, office=prev_office, owner=prev_owner,
        due=0, new_cust=0, closed_cust=0,
        vehicle_bought=0, vehicle_sold=0, vehicle_expense=0
    )
    db.add(row)
    return row


def _to_collector_enum(s: str) -> Collector:
    try:
        return Collector(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid collector value (office|owner|both)")


def _to_paymode_enum(s: Optional[str]) -> PayMode:
    if not s:
        return PayMode.cash
    try:
        return PayMode(s)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid pay_mode value")


def _due_number_for(db: Session, loan_id: int, sched_due_date: date) -> int:
    return db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan_id,
        LoanSchedule.due_date <= sched_due_date
    ).count()


def _fetch_ledger_rows_for_schedule(
    db: Session, finance_id: int, schedule_id: int, customer_id: int
) -> List[LedgerTxn]:
    return (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == schedule_id,
            LedgerTxn.customer_id == customer_id,
            LedgerTxn.direction == Direction.IN,
            LedgerTxn.source.in_(["principal", "interest", "penalty"]),
        )
        .order_by(LedgerTxn.txn_id.asc())
        .all()
    )


def _summarize_ledger_rows(rows: List[LedgerTxn]) -> Tuple[int,int,int,int,int,str,Optional[date],Optional[int],Optional[PayMode]]:
    """
    Returns: (total_pr, total_in, total_pe, office_total, owner_total, coll_str, txn_date, txn_group, pay_mode)
    """
    if not rows:
        return 0,0,0,0,0,"office", None, None, None

    total_pr = int(sum(int(r.amount or 0) for r in rows if r.source == "principal"))
    total_in = int(sum(int(r.amount or 0) for r in rows if r.source == "interest"))
    total_pe = int(sum(int(r.amount or 0) for r in rows if r.source == "penalty"))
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
    pay_mode  = rows[0].pay_mode
    return total_pr, total_in, total_pe, office_total, owner_total, coll, txn_date, txn_group, pay_mode


# ─────────────────────────────────────────────
#     Day application WITHOUT global propagation
# ─────────────────────────────────────────────

def _apply_due_business_rollup_only(
    db: Session, finance_id: int, on_date: date,
    d_pr: int, d_in: int, d_pe: int
) -> None:
    """
    Apply payment delta to business rollup fields ONLY (principal, interest, penalty, profit, due tracking)
    Does NOT touch amount_in_hand - that's handled separately
    """
    d_pr_i  = int(d_pr or 0)
    d_in_i  = int(d_in or 0)
    d_pe_i  = int(d_pe or 0)

    if d_pr_i == 0 and d_in_i == 0 and d_pe_i == 0:
        return

    # Update rollup business logic for payment tracking only
    row = _ensure_rollup(db, finance_id, on_date)

    # Business tracking fields for payment components
    row.principal += d_pr_i                      # Track principal payments
    row.interest  += d_in_i                      # Track interest payments
    row.penalty   += d_pe_i                      # Track penalty payments
    row.profit    += int(d_in_i + d_pe_i)        # Interest + penalty contribute to profit
    row.due       += int(d_pr_i + d_in_i)        # Track due payments (P+I)

def _calculate_due_amount_deltas(
    old_pr: int, old_in: int, old_pe: int,
    new_pr: int, new_in: int, new_pe: int,
    old_coll: str, new_coll: str,
    old_off: int, old_own: int,
    new_off: int, new_own: int
) -> Tuple[int, int]:
    """
    Calculate net amount in hand deltas for due edit operation
    Returns: (net_office_delta, net_owner_delta)
    """
    old_total = old_pr + old_in + old_pe
    new_total = new_pr + new_in + new_pe

    # Calculate old deltas (what was applied before)
    if old_coll == "office":
        old_office_delta = old_total
        old_owner_delta = 0
    elif old_coll == "owner":
        old_office_delta = 0
        old_owner_delta = old_total
    elif old_coll == "both":
        old_office_delta = old_off
        old_owner_delta = old_own
    else:
        old_office_delta = old_total
        old_owner_delta = 0

    # Calculate new deltas (what should be applied now)
    if new_coll == "office":
        new_office_delta = new_total
        new_owner_delta = 0
    elif new_coll == "owner":
        new_office_delta = 0
        new_owner_delta = new_total
    elif new_coll == "both":
        new_office_delta = new_off
        new_owner_delta = new_own
    else:
        new_office_delta = new_total
        new_owner_delta = 0

    # Calculate NET change needed
    net_office_delta = new_office_delta - old_office_delta
    net_owner_delta = new_owner_delta - old_owner_delta

    return (net_office_delta, net_owner_delta)


# ─────────────────────────────────────────────
#               Ledger upsert helpers
# ─────────────────────────────────────────────

def _upsert_ledger(db: Session, *,
                   finance_id: int, customer_id: int, schedule_id: int,
                   due_number: int, txn_date: date, source: str, amount: int,
                   office_share_total: int, owner_share_total: int,
                   txn_group_hint: Optional[int],
                   pay_mode: PayMode,
                   collector_enum: Collector) -> Optional[int]:
    """
    Upserts a single ledger row (source=principal|interest|penalty) for a schedule_id.
    If amount==0 deletes that source row (if present).
    Returns txn_group used/kept.
    """
    row = (
        db.query(LedgerTxn)
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.ref_id == schedule_id,
            LedgerTxn.customer_id == customer_id,
            LedgerTxn.direction == Direction.IN,
            LedgerTxn.source == source,
        )
        .first()
    )

    if amount is None or int(amount) == 0:
        if row:
            keep_group = int(row.txn_group) if row.txn_group else txn_group_hint
            db.delete(row)
            return keep_group
        return txn_group_hint

    if row:
        row.txn_date = txn_date
        row.amount   = int(amount)
        row.due      = int(due_number)
        row.office_amount = int(office_share_total)
        row.owner_amount  = int(owner_share_total)
        row.collector     = collector_enum
        row.pay_mode      = pay_mode
        db.add(row)
        return int(row.txn_group or txn_group_hint or int(datetime.now().strftime("%Y%m%d%H%M%S")))
    else:
        txn_group = txn_group_hint or int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id=finance_id,
            txn_group=txn_group,
            due=int(due_number),
            txn_date=txn_date,
            created_at=datetime.now(),
            direction=Direction.IN,
            amount=int(amount),
            source=source,
            ref_id=schedule_id,
            customer_id=customer_id,
            note="",  # (optional) could store "include_in_finance=true/false" concept elsewhere
            collector=collector_enum,
            pay_mode=pay_mode,
            office_amount=int(office_share_total),
            owner_amount=int(owner_share_total),
        ))
        return txn_group


def _derive_old_from_schedule_if_missing_ledger(
    sched: LoanSchedule, fallback_coll: Optional[str],
    fallback_off: Optional[int], fallback_own: Optional[int]
) -> Tuple[int,int,int,str,int,int,date]:
    """Used when no previous ledger rows exist for this schedule."""
    o_pr = int(Decimal(sched.principal_paid or 0))
    o_in = int(Decimal(sched.interest_paid  or 0))
    o_pe = int(Decimal(sched.penalty        or 0))
    o_dt = sched.paid_date or sched.due_date

    total = o_pr + o_in + o_pe
    if total == 0:
        return 0,0,0,"office",0,0,o_dt

    coll = fallback_coll or "office"
    if coll == "both":
        if fallback_off is None or fallback_own is None:
            raise HTTPException(status_code=400, detail="Provide office/owner split for this schedule (no prior ledger found)")
        if int(fallback_off) + int(fallback_own) != total:
            raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total paid for this schedule")
        o_off, o_own = int(fallback_off), int(fallback_own)
    elif coll == "owner":
        o_off, o_own = 0, total
    else:
        o_off, o_own = total, 0

    return o_pr, o_in, o_pe, coll, o_off, o_own, o_dt


# ─────────────────────────────────────────────
#                    EDIT
# ─────────────────────────────────────────────

@router.post("/edit", response_model=EditDueResponse)
def edit_due(payload: EditDuePayload, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """
    EDIT logic (“row-local + adjust-latest”):
      • Date-only move: shift old→new with OLD amounts; freeze latest row.
      • Amount/split-only (same date): row-local reverse+apply; if editing non-latest, push net delta to latest.
      • Mixed (date + amount/split): shift first (freeze latest), then apply new on NEW date; if NEW not latest, push net delta to latest.
    """
    try:
        sched, loan, customer_id = _get_schedule_ctx(db, payload.schedule_id)

        print("payload is",payload)

        # OLD (from ledger if present)
        old_rows = _fetch_ledger_rows_for_schedule(db, payload.finance_id, payload.schedule_id, customer_id)
        if old_rows:
            o_pr, o_in, o_pe, o_off, o_own, o_coll, o_dt, o_group, old_pm = _summarize_ledger_rows(old_rows)
        else:
            # Fallback: derive from schedule if no previous ledger lines
            o_pr, o_in, o_pe, o_coll, o_off, o_own, o_dt = _derive_old_from_schedule_if_missing_ledger(
                sched, fallback_coll=None, fallback_off=None, fallback_own=None
            )
            o_group = None
            old_pm = None

        # NEW
        n_pr = int(payload.principal_paid if payload.principal_paid is not None else o_pr)
        n_in = int(payload.interest_paid  if payload.interest_paid  is not None else o_in)
        n_pe = int(payload.penalty        if payload.penalty        is not None else o_pe)
        n_dt = payload.paid_date if payload.paid_date is not None else (o_dt or sched.due_date)

        if min(n_pr, n_in, n_pe) < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        total_old = o_pr + o_in + o_pe
        total_new = n_pr + n_in + n_pe

        # NEW split
        if payload.collector == "both":
            if payload.office_amount is None or payload.owner_amount is None:
                raise HTTPException(status_code=400, detail="Provide office_amount and owner_amount for collector=both")
            if int(payload.office_amount) + int(payload.owner_amount) != total_new:
                raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total")
            n_off, n_own, n_coll = int(payload.office_amount), int(payload.owner_amount), "both"
        elif payload.collector == "office":
            n_off, n_own, n_coll = total_new, 0, "office"
        elif payload.collector == "owner":
            n_off, n_own, n_coll = 0, total_new, "owner"
        else:
            raise HTTPException(status_code=400, detail="Invalid collector (office|owner|both)")

        collector_enum = _to_collector_enum(n_coll)
        pay_mode_enum  = _to_paymode_enum(payload.pay_mode) if payload.pay_mode is not None else (old_pm or PayMode.cash)

        # Flags
        is_date_changed  = (o_dt is not None) and (n_dt != o_dt)
        is_amt_changed   = (total_new != total_old)
        is_split_changed = (n_coll != o_coll) or (n_coll == "both" and (n_off != o_off or n_own != o_own))

        latest = _latest_rollup_row(db, payload.finance_id)
        latest_date = latest.roll_date if latest else None

        # Apply business logic changes to rollup
        if is_date_changed or is_amt_changed or is_split_changed:
            # Step 1: Remove old payment from old date
            _apply_due_business_rollup_only(db, payload.finance_id, o_dt, -o_pr, -o_in, -o_pe)

            # Step 2: Add new payment to new date
            _apply_due_business_rollup_only(db, payload.finance_id, n_dt, n_pr, n_in, n_pe)

            # Step 3: Calculate NET amount in hand change and apply ONCE
            net_office_delta, net_owner_delta = _calculate_due_amount_deltas(
                o_pr, o_in, o_pe, n_pr, n_in, n_pe, o_coll, n_coll, o_off, o_own, n_off, n_own
            )

            # Apply net change to amount in hand (only if there's actual change)
            if net_office_delta != 0 or net_owner_delta != 0:
                AmountInHandService.apply_transaction_delta(
                    finance_id=payload.finance_id,
                    delta_office=net_office_delta,
                    delta_owner=net_owner_delta,
                    db=db,
                    source_description=f"Due edit: P={o_pr}→{n_pr}, I={o_in}→{n_in}, Pen={o_pe}→{n_pe}, {o_coll}→{n_coll}, dates {o_dt}→{n_dt}"
                )

        # else: nothing material changed → no rollup change

        # 1) update schedule
        sched.principal_paid = n_pr
        sched.interest_paid  = n_in
        sched.penalty        = n_pe
        sched.paid_date      = n_dt
        if payload.status is not None:
            try:
                sched.status = ScheduleStatus(payload.status)
            except Exception:
                sched.status = payload.status  # fallback if custom string
        db.add(sched)

        # 2) upsert ledger rows (reuse txn_group if present)
        due_number = _due_number_for(db, loan.loan_id, sched.due_date)
        hint_group = o_group

        g1 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=n_dt, source="principal", amount=n_pr,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=hint_group, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )
        g2 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=n_dt, source="interest", amount=n_in,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=g1, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )
        _ = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=n_dt, source="penalty", amount=n_pe,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=g2, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )

        db.commit()

        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)

        return EditDueResponse(status=200)

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


# ─────────────────────────────────────────────
#                   DELETE
# ─────────────────────────────────────────────

@router.delete("/delete", response_model=DeleteDueResponse)
def delete_due(schedule_id: int, payload: DeleteDuePayload, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """
    DELETE:
      • Reverse the day’s effect (row-local).
      • If deleted day != latest, add that negative delta to the latest row.
      • Delete ledger rows.
      • Reset schedule paid fields & status to pending.
    """
    try:


        print("delete payload is",payload)
        print("schedule is",schedule_id)
        sched, loan, customer_id = _get_schedule_ctx(db, schedule_id)

        # old from ledger if any, else fallback from schedule + payload-specified split
        old_rows = _fetch_ledger_rows_for_schedule(db, payload.finance_id, schedule_id, customer_id)
        if old_rows:
            o_pr, o_in, o_pe, o_off, o_own, o_coll, o_dt, _, _ = _summarize_ledger_rows(old_rows)
        else:
            o_pr = int(Decimal(sched.principal_paid or 0))
            o_in = int(Decimal(sched.interest_paid  or 0))
            o_pe = int(Decimal(sched.penalty        or 0))
            o_dt = sched.paid_date or sched.due_date
            total = o_pr + o_in + o_pe
            if total > 0:
                coll = (payload.collector or "office").lower()
                if coll == "both":
                    if payload.office_amount is None or payload.owner_amount is None:
                        raise HTTPException(status_code=400, detail="Provide office/owner split for delete when no ledger found")
                    if int(payload.office_amount) + int(payload.owner_amount) != total:
                        raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total for this due")
                    o_off, o_own, o_coll = int(payload.office_amount), int(payload.owner_amount), "both"
                elif coll == "owner":
                    o_off, o_own, o_coll = 0, total, "owner"
                else:
                    o_off, o_own, o_coll = total, 0, "office"
            else:
                o_off, o_own, o_coll = 0, 0, "office"

        # Remove from rollup and amount in hand
        if (o_pr + o_in + o_pe) != 0 and o_dt is not None:
            # Remove from business rollup
            _apply_due_business_rollup_only(db, payload.finance_id, o_dt, -o_pr, -o_in, -o_pe)

            # Calculate and reverse amount in hand changes
            if o_coll == "office":
                office_delta = -(o_pr + o_in + o_pe)  # Reverse: money goes out from office
                owner_delta = 0
            elif o_coll == "owner":
                office_delta = 0
                owner_delta = -(o_pr + o_in + o_pe)   # Reverse: money goes out from owner
            elif o_coll == "both":
                office_delta = -o_off  # Reverse office share
                owner_delta = -o_own   # Reverse owner share
            else:
                office_delta = -(o_pr + o_in + o_pe)
                owner_delta = 0

            # Apply reversed amount in hand changes
            AmountInHandService.apply_transaction_delta(
                finance_id=payload.finance_id,
                delta_office=office_delta,
                delta_owner=owner_delta,
                db=db,
                source_description=f"Due delete: -P={o_pr}, -I={o_in}, -Pen={o_pe} ({o_coll})"
            )

        # delete ledger rows
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == payload.finance_id,
                LedgerTxn.ref_id == schedule_id,
                LedgerTxn.customer_id == customer_id,
                LedgerTxn.direction == Direction.IN,
                LedgerTxn.source.in_(["principal", "interest", "penalty"]),
            ).delete(synchronize_session=False)

        # reset schedule
        old_removed = {"principal_paid": o_pr, "interest_paid": o_in, "penalty": o_pe, "paid_date": str(o_dt) if o_dt else None}
        sched.principal_paid = 0
        sched.interest_paid  = 0
        sched.penalty        = 0
        sched.paid_date      = None
        sched.status         = ScheduleStatus.pending
        db.add(sched)

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)

        return DeleteDueResponse(
            status=200,
            data={
                "deleted_schedule_id": schedule_id,
                "loan_id": loan.loan_id,
                "customer_id": customer_id,
                "removed": old_removed,
            },
        )

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
