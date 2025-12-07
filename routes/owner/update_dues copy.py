from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Dict, Any, List, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, condecimal
from sqlalchemy.orm import Session, joinedload

# import your real deps/models/enums
from database import get_db
from models import (
    LoanSchedule, Loan, LedgerTxn, RollupDaily,
    Direction, Collector, PayMode, ScheduleStatus
)

router = APIRouter(prefix="/update_dues", tags=["dues"])



class EditDuePayload(BaseModel):
    schedule_id: int
    finance_id: int
    principal_paid: Optional[int] = None
    interest_paid:  Optional[int] = None
    penalty:        Optional[int] = None
    paid_date:      Optional[date] = None
    status:         Optional[str] = None
    collector: str               
    office_amount: Optional[int] = None  
    owner_amount:  Optional[int] = None  

    # When ledger rows must be created, pick a pay_mode
    pay_mode: Optional[str] = None


class EditDueResponse(BaseModel):
    status: int



class DeleteDuePayload(BaseModel):
    finance_id: int
    # optional override of split if ledger rows not present (edge case)
    # when deleting, we try to read split from ledger rows first.
    collector: Optional[str] = None
    office_amount: Optional[int] = None
    owner_amount: Optional[int] = None


class DeleteDueResponse(BaseModel):
    status: int
    data: Dict[str, Any]


# ─────────────────────────────────────────────
#           Internal helpers
# ─────────────────────────────────────────────

def _get_schedule_ctx(db: Session, schedule_id: int):
    print("schedule_id", schedule_id)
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
    # create with carry forward from previous day’s amount_in_hand
    prev = (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )
    prev_amt = prev.amount_in_hand if prev else 0
    roll = RollupDaily(
        finance_id=finance_id,
        roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=int(prev_amt), office=0, owner=0, due=0, new_cust=0, closed_cust=0
    )
    db.add(roll)
    return roll


def _propagate_running_fields(db: Session, finance_id: int, from_date: date,
                              delta_total: int, delta_office: int, delta_owner: int):
    """
    Apply deltas to all subsequent rollup rows (those strictly after from_date).
    Only the running fields propagate: amount_in_hand, office, owner.
    """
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
                         d_pr: Decimal, d_in: Decimal, d_pe: Decimal,
                         coll: str,
                         off_share_signed: int, own_share_signed: int):

    d_pr_i  = int(d_pr)
    d_in_i  = int(d_in)
    d_pe_i  = int(d_pe)
    d_amt_i = d_pr_i + d_in_i + d_pe_i

    # base-row change
    row = _ensure_rollup(db, finance_id, on_date)
    row.principal      += d_pr_i
    row.interest       += d_in_i
    row.penalty        += d_pe_i
    row.profit         += int(d_in_i + d_pe_i)
    row.amount_in_hand += d_amt_i
    row.due            += int(d_pr_i + d_in_i)

    if coll == Collector.office:
        row.office += d_amt_i
        delta_office, delta_owner = d_amt_i, 0
    elif coll == Collector.owner:
        row.owner  += d_amt_i
        delta_office, delta_owner = 0, d_amt_i
    else:
        row.office += int(off_share_signed)
        row.owner  += int(own_share_signed)
        delta_office, delta_owner = int(off_share_signed), int(own_share_signed)

    _propagate_running_fields(db, finance_id, on_date, d_amt_i, delta_office, delta_owner)


def _due_number_for(db: Session, loan_id: int, sched_due_date: date) -> int:
    return db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan_id,
        LoanSchedule.due_date <= sched_due_date
    ).count()


def _fetch_any_ledger(db: Session, finance_id: int, schedule_id: int, customer_id: int) -> Optional[str]:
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
        .first()
    )


def _upsert_ledger(db: Session, *, finance_id: int, customer_id: int, schedule_id: int,
                   due_number: int, txn_date: date, source: str, amount: Decimal,
                   office_share_total: int, owner_share_total: int,
                   txn_group_hint: Optional[int], pay_mode: Optional[str]) -> Optional[int]:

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
    if amount is None or amount == 0:
        if row:
            db.delete(row)
        return txn_group_hint

    if row:
        row.txn_date = txn_date
        row.amount = amount
        row.due = due_number
        row.office_amount = int(office_share_total)
        row.owner_amount  = int(owner_share_total)
        db.add(row)
        return int(row.txn_group or txn_group_hint or int(datetime.now().strftime("%Y%m%d%H%M%S")))
    else:
        txn_group = txn_group_hint or int(datetime.now().strftime("%Y%m%d%H%M%S"))
        db.add(LedgerTxn(
            finance_id=finance_id,
            txn_group=txn_group,
            due=due_number,
            txn_date=txn_date,
            created_at=datetime.now(),
            direction=Direction.IN,
            amount=amount,
            source=source,
            ref_id=schedule_id,
            customer_id=customer_id,
            note="",
            collector=None,  # keep light
            pay_mode=pay_mode or PayMode.cash,
            office_amount=int(office_share_total),
            owner_amount=int(owner_share_total),
        ))
        return txn_group



@router.post("/edit", response_model=EditDueResponse)
def edit_due(payload: EditDuePayload, db: Session = Depends(get_db)):

    try:


        sched, loan, customer_id = _get_schedule_ctx(db, payload.schedule_id)

        # old values (source of truth before change)
        old_pr = Decimal(sched.principal_paid or 0)
        old_in = Decimal(sched.interest_paid  or 0)
        old_pe = Decimal(sched.penalty        or 0)
        old_dt = sched.paid_date or sched.due_date

        # new values (if not sent, keep old)
        new_pr = Decimal(payload.principal_paid) if payload.principal_paid is not None else old_pr
        new_in = Decimal(payload.interest_paid)  if payload.interest_paid  is not None else old_in
        new_pe = Decimal(payload.penalty)        if payload.penalty        is not None else old_pe
        new_dt = payload.paid_date if payload.paid_date is not None else old_dt

        if new_pr < 0 or new_in < 0 or new_pe < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        # split from frontend (MANDATORY)
        total_new_int = int(new_pr + new_in + new_pe)
        print("collector",payload.collector)
        if payload.collector == Collector.both:
            if payload.office_amount is None or payload.owner_amount is None:
                raise HTTPException(status_code=400, detail="Provide office_amount and owner_amount for collector=both")
            if int(payload.office_amount) + int(payload.owner_amount) != total_new_int:
                raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total of this due")
            office_total = int(payload.office_amount)
            owner_total  = int(payload.owner_amount)
        elif payload.collector == Collector.office:
            office_total, owner_total = total_new_int, 0
        else:
            office_total, owner_total = 0, total_new_int

        # UPDATE schedule first
        sched.principal_paid = new_pr
        sched.interest_paid  = new_in
        sched.penalty        = new_pe
        sched.paid_date      = new_dt
        if payload.status is not None:
            sched.status = payload.status
        db.add(sched)

        # due number (from due_date)
        due_number = _due_number_for(db, loan.loan_id, sched.due_date)

        # LEDGER: update/create/delete 3 component rows, force NEW split for this due
        existing_any = _fetch_any_ledger(db, payload.finance_id, payload.schedule_id, customer_id)
        hint_group = int(existing_any.txn_group) if existing_any and existing_any.txn_group else None

        g1 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="principal", amount=new_pr,
            office_share_total=office_total, owner_share_total=owner_total,
            txn_group_hint=hint_group, pay_mode=payload.pay_mode
        )
        g2 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="interest", amount=new_in,
            office_share_total=office_total, owner_share_total=owner_total,
            txn_group_hint=g1, pay_mode=payload.pay_mode
        )
        g3 = _upsert_ledger(
            db, finance_id=payload.finance_id, customer_id=customer_id, schedule_id=payload.schedule_id,
            due_number=due_number, txn_date=new_dt, source="penalty", amount=new_pe,
            office_share_total=office_total, owner_share_total=owner_total,
            txn_group_hint=g2, pay_mode=payload.pay_mode
        )
        txn_group_used = g3 or g2 or g1

        # ROLLUP: ALWAYS do two-step to also handle split change on same date.
        # Step 1) remove old amounts from old_dt with OLD split:
        if (old_pr + old_in + old_pe) != 0:
            # derive old split from old ledger rows; if not found, assume all-office
            old_row = _fetch_any_ledger(db, payload.finance_id, payload.schedule_id, customer_id)
            if old_row:
                # we used to store per-row office_amount/owner_amount = due total; read them
                old_off_total = int(old_row.office_amount or 0)
                old_own_total = int(old_row.owner_amount  or 0)
                if old_off_total and not old_own_total:
                    old_coll = Collector.office
                elif old_own_total and not old_off_total:
                    old_coll = Collector.owner
                else:
                    old_coll = Collector.both
            else:
                old_total_int = int(old_pr + old_in + old_pe)
                old_off_total, old_own_total, old_coll = old_total_int, 0, Collector.office

            _apply_rollup_change(
                db, payload.finance_id, old_dt,
                d_pr = -old_pr, d_in = -old_in, d_pe = -old_pe,
                coll = old_coll,
                off_share_signed = -old_off_total,
                own_share_signed = -old_own_total
            )

        # Step 2) add new amounts to new_dt with NEW split from frontend:
        if (new_pr + new_in + new_pe) != 0:
            _apply_rollup_change(
                db, payload.finance_id, new_dt,
                d_pr = new_pr, d_in = new_in, d_pe = new_pe,
                coll = payload.collector,
                off_share_signed = office_total,
                own_share_signed = owner_total
            )

        db.commit()

        return EditDueResponse(
            status=200
        )

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Error editing due: {exc}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


@router.delete("/delete", response_model=DeleteDueResponse)
def delete_due(schedule_id: int,
               payload: DeleteDuePayload,
               db: Session = Depends(get_db)):

    try:
        sched, loan, customer_id = _get_schedule_ctx(db, schedule_id)

        old_pr = Decimal(sched.principal_paid or 0)
        old_in = Decimal(sched.interest_paid  or 0)
        old_pe = Decimal(sched.penalty        or 0)
        old_dt = sched.paid_date or sched.due_date

        # find old split from ledger if possible
        any_row = _fetch_any_ledger(db, payload.finance_id, schedule_id, customer_id)
        if any_row:
            old_off_total = int(any_row.office_amount or 0)
            old_own_total = int(any_row.owner_amount  or 0)
            if old_off_total and not old_own_total:
                old_coll = Collector.office
            elif old_own_total and not old_off_total:
                old_coll = Collector.owner
            else:
                old_coll = Collector.both
        else:
            # fallback to payload-sent split; else default office
            total_int = int(old_pr + old_in + old_pe)
            if payload.collector == Collector.both:
                if payload.office_amount is None or payload.owner_amount is None:
                    raise HTTPException(status_code=400, detail="Provide office/owner split for delete when no ledger found")
                if int(payload.office_amount) + int(payload.owner_amount) != total_int:
                    raise HTTPException(status_code=400, detail="office_amount + owner_amount must equal total of this due")
                old_off_total, old_own_total, old_coll = int(payload.office_amount), int(payload.owner_amount), Collector.both
            elif payload.collector == Collector.owner:
                old_off_total, old_own_total, old_coll = 0, total_int, Collector.owner
            else:
                old_off_total, old_own_total, old_coll = total_int, 0, Collector.office

        # delete ledger rows first
        rows = (
            db.query(LedgerTxn)
            .filter(
                LedgerTxn.finance_id == payload.finance_id,
                LedgerTxn.ref_id == schedule_id,
                LedgerTxn.customer_id == customer_id,
                LedgerTxn.direction == Direction.IN,
                LedgerTxn.source.in_(["principal", "interest", "penalty"]),
            )
            .all()
        )
        for r in rows:
            db.delete(r)

        # rollup: remove old on old_dt and propagate negatives
        if (old_pr + old_in + old_pe) != 0:
            _apply_rollup_change(
                db, payload.finance_id, old_dt,
                d_pr = -old_pr, d_in = -old_in, d_pe = -old_pe,
                coll = old_coll,
                off_share_signed = -old_off_total,
                own_share_signed = -old_own_total
            )

        # finally delete schedule
        db.delete(sched)
        db.commit()

        return DeleteDueResponse(
            status=200,
            data={
                "deleted_schedule_id": schedule_id,
                "loan_id": loan.loan_id,
                "customer_id": customer_id,
                "removed": {"principal_paid": str(old_pr), "interest_paid": str(old_in), "penalty": str(old_pe), "paid_date": str(old_dt)},
                "ledger_rows_deleted": len(rows),
            },
        )

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
