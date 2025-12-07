# update_dues.py  (full file)

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Dict, Any, List, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

from database import get_db
from models import (
    LoanSchedule, Loan, LedgerTxn, RollupDaily,
    Direction, Collector, PayMode, ScheduleStatus
)

router = APIRouter(prefix="/update_dues", tags=["dues"])


# ─────────────────────────────────────────────
#                 Schemas
# ─────────────────────────────────────────────

class EditDuePayload(BaseModel):
    schedule_id: int
    finance_id: int
    principal_paid: Optional[int] = None
    interest_paid:  Optional[int] = None
    penalty:        Optional[int] = None
    paid_date:      Optional[date] = None
    status:         Optional[str] = None

    collector: str                  # "office" | "owner" | "both"
    office_amount: Optional[int] = None
    owner_amount:  Optional[int] = None

    pay_mode: Optional[str] = None  # "cash" | "online" | "cheque"


class EditDueResponse(BaseModel):
    status: int


class DeleteDuePayload(BaseModel):
    finance_id: int
    # Optional: only used as fallback if no ledger rows were found for the schedule
    collector: Optional[str] = None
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


def _ensure_rollup(db: Session, finance_id: int, roll_date: date) -> "RollupDaily":
    roll = db.get(RollupDaily, (finance_id, roll_date))
    if roll:
        return roll
    # create with carry-forward from previous day’s amount_in_hand
    prev = (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )
    prev_amt = int(prev.amount_in_hand) if prev else 0
    roll = RollupDaily(
        finance_id=finance_id,
        roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=prev_amt, office=0, owner=0, due=0, new_cust=0, closed_cust=0
    )
    db.add(roll)
    return roll


def _propagate_running_fields(db: Session, finance_id: int, from_date: date,
                              delta_total: int, delta_office: int, delta_owner: int):
    """Propagate amount_in_hand, office, owner to all subsequent days (strictly after from_date)."""
    subsequent = (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date > from_date)
        .order_by(RollupDaily.roll_date.asc())
        .all()
    )
    for r in subsequent:
        r.amount_in_hand += delta_total
        r.office += delta_office
        r.owner  += delta_owner


def _apply_rollup_change(db: Session, finance_id: int, on_date: date,
                         d_pr: int, d_in: int, d_pe: int,
                         coll: str,
                         off_share_signed: int, own_share_signed: int):
    """
    Apply a delta on a specific date row, then propagate running fields forward.
    All args must be INTS (we convert before calling).
    """
    d_pr_i  = int(d_pr or 0)
    d_in_i  = int(d_in or 0)
    d_pe_i  = int(d_pe or 0)
    d_amt_i = d_pr_i + d_in_i + d_pe_i

    row = _ensure_rollup(db, finance_id, on_date)

    row.principal      += d_pr_i
    row.interest       += d_in_i
    row.penalty        += d_pe_i
    row.profit         += int(d_in_i + d_pe_i)
    row.amount_in_hand += d_amt_i
    row.due            += int(d_pr_i + d_in_i)

    # split to office/owner for THIS date row
    if coll == "office":
        delta_office, delta_owner = d_amt_i, 0
        row.office += d_amt_i
    elif coll == "owner":
        delta_office, delta_owner = 0, d_amt_i
        row.owner += d_amt_i
    elif coll == "both":
        delta_office, delta_owner = int(off_share_signed or 0), int(own_share_signed or 0)
        row.office += delta_office
        row.owner  += delta_owner
    else:
        # fallback to office
        delta_office, delta_owner = d_amt_i, 0
        row.office += d_amt_i

    # propagate running fields forward
    _propagate_running_fields(db, finance_id, on_date, d_amt_i, delta_office, delta_owner)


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


def _summarize_ledger_rows(rows: List[LedgerTxn]) -> Tuple[int,int,int,int,int,str,Optional[date],Optional[int]]:
    """
    Returns: (total_pr, total_in, total_pe, office_total, owner_total, coll_str, txn_date, txn_group)
    - Assumes all rows for a schedule’s prior entry share the same txn_date and collector.
    - If collector varies, we still derive coll by totals: office_only / owner_only / both / office(default).
    """
    if not rows:
        return 0,0,0,0,0,"office", None, None

    total_pr = int(sum(int(r.amount or 0) for r in rows if r.source == "principal"))
    total_in = int(sum(int(r.amount or 0) for r in rows if r.source == "interest"))
    total_pe = int(sum(int(r.amount or 0) for r in rows if r.source == "penalty"))
    office_total = int(sum(int(r.office_amount or 0) for r in rows))
    owner_total  = int(sum(int(r.owner_amount  or 0) for r in rows))

    # collector label from totals
    if office_total > 0 and owner_total == 0:
        coll = "office"
    elif owner_total > 0 and office_total == 0:
        coll = "owner"
    elif office_total > 0 and owner_total > 0:
        coll = "both"
    else:
        coll = "office"  # safe default

    txn_date  = rows[0].txn_date
    txn_group = rows[0].txn_group
    return total_pr, total_in, total_pe, office_total, owner_total, coll, txn_date, txn_group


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
    Returns the txn_group used/kept.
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
            db.delete(row)
            return int(row.txn_group) if row.txn_group else txn_group_hint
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
            note="",
            collector=collector_enum,
            pay_mode=pay_mode,
            office_amount=int(office_share_total),
            owner_amount=int(owner_share_total),
        ))
        return txn_group


# ─────────────────────────────────────────────
#                    EDIT
# ─────────────────────────────────────────────

@router.post("/edit", response_model=EditDueResponse)
def edit_due(payload: EditDuePayload, db: Session = Depends(get_db)):
    """
    EDIT logic (exactly as requested):
    1) Read all ledger rows for schedule_id → old data (pr, int, pen, collector, split, txn_date).
    2) Remove old effect from RollupDaily (base date row + propagate).
    3) Update LoanSchedule fields with new values/date/status.
    4) Upsert ledger rows for new values (reuse txn_group when possible).
    5) Apply new effect to RollupDaily (base date row + propagate).
    """
    try:
        sched, loan, customer_id = _get_schedule_ctx(db, payload.schedule_id)

        # 1) old ledger rows and summary
        old_rows = _fetch_ledger_rows_for_schedule(db, payload.finance_id, payload.schedule_id, customer_id)
        o_pr, o_in, o_pe, o_off, o_own, o_coll, o_dt, o_group = _summarize_ledger_rows(old_rows)

        # 2) remove old from rollup
        if (o_pr + o_in + o_pe) != 0 and o_dt is not None:
            _apply_rollup_change(
                db, payload.finance_id, o_dt,
                d_pr = -o_pr, d_in = -o_in, d_pe = -o_pe,
                coll = o_coll,
                off_share_signed = -o_off,
                own_share_signed = -o_own
            )

        # 3) compute new values from payload (fallback to schedule)
        new_pr = int(payload.principal_paid if payload.principal_paid is not None else int(Decimal(sched.principal_paid or 0)))
        new_in = int(payload.interest_paid  if payload.interest_paid  is not None else int(Decimal(sched.interest_paid  or 0)))
        new_pe = int(payload.penalty        if payload.penalty        is not None else int(Decimal(sched.penalty        or 0)))
        new_dt = payload.paid_date if payload.paid_date is not None else (sched.paid_date or sched.due_date)

        if min(new_pr, new_in, new_pe) < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        total_new = new_pr + new_in + new_pe
        # validate/derive new split from collector + payload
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
            raise HTTPException(status_code=400, detail="Invalid collector")

        collector_enum = _to_collector_enum(n_coll)
        pay_mode_enum  = _to_paymode_enum(payload.pay_mode)

        # 3b) update schedule itself
        sched.principal_paid = new_pr
        sched.interest_paid  = new_in
        sched.penalty        = new_pe
        sched.paid_date      = new_dt
        if payload.status is not None:
            # Accept both enum value or raw string
            try:
                sched.status = ScheduleStatus(payload.status)
            except Exception:
                # fallback to string storage if your model supports raw string; else raise
                sched.status = payload.status  # (your model is Enum; prefer raising if invalid)
        db.add(sched)

        # 4) upsert NEW ledger rows (keep old txn_group if present)
        due_number = _due_number_for(db, loan.loan_id, sched.due_date)
        hint_group = o_group

        g1 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="principal", amount=new_pr,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=hint_group, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )
        g2 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="interest", amount=new_in,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=g1, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )
        g3 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="penalty", amount=new_pe,
            office_share_total=n_off, owner_share_total=n_own,
            txn_group_hint=g2, pay_mode=pay_mode_enum, collector_enum=collector_enum
        )
        txn_group_used = g3 or g2 or g1  # not persisted on schedule; rows carry it

        # 5) apply NEW onto rollup (base date + propagate)
        if total_new != 0:
            _apply_rollup_change(
                db, payload.finance_id, new_dt,
                d_pr = new_pr, d_in = new_in, d_pe = new_pe,
                coll = n_coll,
                off_share_signed = n_off,
                own_share_signed = n_own
            )

        db.commit()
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
def delete_due(schedule_id: int, payload: DeleteDuePayload, db: Session = Depends(get_db)):
    """
    DELETE logic (as requested):
    - read all ledger rows by ref_id → old data
    - remove old effect from rollup (base date + propagate)
    - delete those ledger rows
    - reset schedule paid fields (do NOT delete schedule row itself)
    """
    try:
        sched, loan, customer_id = _get_schedule_ctx(db, schedule_id)

        # 1) old ledger rows & summary
        old_rows = _fetch_ledger_rows_for_schedule(db, payload.finance_id, schedule_id, customer_id)
        o_pr, o_in, o_pe, o_off, o_own, o_coll, o_dt, o_group = _summarize_ledger_rows(old_rows)

        # If no ledger rows found, fallback to schedule values (rare/legacy)
        if (o_pr + o_in + o_pe) == 0:
            o_pr = int(Decimal(sched.principal_paid or 0))
            o_in = int(Decimal(sched.interest_paid  or 0))
            o_pe = int(Decimal(sched.penalty        or 0))
            o_dt = sched.paid_date or sched.due_date
            if o_pr + o_in + o_pe != 0:
                # derive collector from payload fallback or default office
                if payload.collector == "both":
                    if payload.office_amount is None or payload.owner_amount is None:
                        raise HTTPException(status_code=400, detail="Provide office/owner split for delete when no ledger found")
                    if int(payload.office_amount) + int(payload.owner_amount) != (o_pr + o_in + o_pe):
                        raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total of this due")
                    o_off, o_own, o_coll = int(payload.office_amount), int(payload.owner_amount), "both"
                elif payload.collector == "owner":
                    o_off, o_own, o_coll = 0, (o_pr + o_in + o_pe), "owner"
                else:
                    o_off, o_own, o_coll = (o_pr + o_in + o_pe), 0, "office"

        # 2) remove old from rollup
        if (o_pr + o_in + o_pe) != 0 and o_dt is not None:
            _apply_rollup_change(
                db, payload.finance_id, o_dt,
                d_pr = -o_pr, d_in = -o_in, d_pe = -o_pe,
                coll = o_coll,
                off_share_signed = -o_off,
                own_share_signed = -o_own
            )

        # 3) delete ledger rows for this schedule_id
        if old_rows:
            db.query(LedgerTxn).filter(
                LedgerTxn.finance_id == payload.finance_id,
                LedgerTxn.ref_id == schedule_id,
                LedgerTxn.customer_id == customer_id,
                LedgerTxn.direction == Direction.IN,
                LedgerTxn.source.in_(["principal", "interest", "penalty"]),
            ).delete(synchronize_session=False)

        # 4) reset schedule paid fields (keep the schedule row)
        old_removed = {"principal_paid": o_pr, "interest_paid": o_in, "penalty": o_pe, "paid_date": str(o_dt) if o_dt else None}
        sched.principal_paid = 0
        sched.interest_paid  = 0
        sched.penalty        = 0
        sched.paid_date      = None
        sched.status         = ScheduleStatus.pending  # reset to pending
        db.add(sched)

        db.commit()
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
