from datetime import date, timedelta, datetime
from decimal import Decimal, ROUND_FLOOR
from typing import List, Dict, Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, condecimal
from sqlalchemy.orm import Session
from sqlalchemy import func
from database import get_db
from models import (
    Loan, LoanSchedule, LoanStatus, ScheduleStatus,
    LedgerTxn, RollupDaily, Direction, Customer
)

router = APIRouter(prefix="/loans", tags=["loans"])


# ─────────────── Helpers ───────────────

def _split_integer_rupees(total: Decimal, n: int) -> List[Decimal]:
    """
    Split `total` across `n` items as integer rupees:
      - first n-1 get floor(total/n)
      - last gets the exact remainder (so sum == total)
    Returns Decimals with 2 places.
    """
    if n <= 0:
        return []
    base_int = (total / n).to_integral_value(rounding=ROUND_FLOOR)
    sum_first = base_int * (n - 1)
    last_share = (total - sum_first).quantize(Decimal("0.01"))
    shares: List[Decimal] = [Decimal(base_int).quantize(Decimal("0.00"))] * (n - 1)
    shares.append(last_share.quantize(Decimal("0.00")))
    return shares


def _due_number_for(db: Session, loan_id: int, sched_due_date: date) -> int:
    """
    1-based due number = count of *all* schedules for this loan
    whose due_date <= current schedule's due_date (any status).
    Ensures numbering continues from previous statuses (e.g., starts at 5 if 4 dues already exist).
    """
    return db.query(LoanSchedule).filter(
        LoanSchedule.loan_id == loan_id,
        LoanSchedule.due_date <= sched_due_date
    ).count()


# ─────────────── Schemas ───────────────


class PreviewClosurePayload(BaseModel):
    loan_id: int
    principal: int
    interest: int
    penalty:  int
    paid_date: date                                      # client-provided
    collector: str
    finance_id: int
    pay_mode: str
    office_amount: Optional[int] = None                 # used when collector == "both"
    owner_amount:  Optional[int] = None                 # used when collector == "both"

class CloseClosurePayload(PreviewClosurePayload):
    new_status: "LoanStatus"                            # target loan.status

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
    data: Dict[str, Any]   # { "rows": List[ClosureRow], "summary": ClosureSummary }

class CloseClosureResponse(BaseModel):
    status: int
    data: Dict[str, Any]   # adds txn_group, new_status too


# ─────────────── Routes ───────────────

@router.post("/preview_loan_closure", response_model=PreviewClosureResponse)
def preview_loan_closure(payload: PreviewClosurePayload, db: Session = Depends(get_db)):
    try:
        loan = db.get(Loan, payload.loan_id)
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        # pending schedules oldest-first
        pending: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .filter(
                LoanSchedule.loan_id == payload.loan_id,
                LoanSchedule.status == ScheduleStatus.pending,
            )
            .order_by(LoanSchedule.due_date.asc(), LoanSchedule.schedule_id.asc())
            .all()
        )
        if not pending:
            raise HTTPException(status_code=404, detail="No pending schedules for this loan")

        n = len(pending)

        total_principal = Decimal(payload.principal)
        total_interest  = Decimal(payload.interest)
        total_penalty   = Decimal(payload.penalty)

        if total_principal < 0 or total_interest < 0 or total_penalty < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        p_shares = _split_integer_rupees(total_principal, n)
        i_shares = _split_integer_rupees(total_interest,  n)

        rows: List[ClosureRow] = []
        for idx, sched in enumerate(pending):
            due_dt   = sched.due_date
            paid_dt  = payload.paid_date
            penalty  = (total_penalty.quantize(Decimal("0.00")) if idx == n - 1 else Decimal("0.00"))
            total    = (p_shares[idx] + i_shares[idx] + penalty).quantize(Decimal("0.00"))
            due_no   = _due_number_for(db, payload.loan_id, due_dt)

            rows.append(ClosureRow(
                schedule_id=sched.schedule_id,
                due_number=due_no,
                due_date=due_dt,
                paid_date=paid_dt,
                principal=p_shares[idx],
                interest=i_shares[idx],
                penalty=penalty,
                total=total,
            ))

        summary = ClosureSummary(
            filling_dues_count=n,
            totals_principal=sum(r.principal for r in rows),
            totals_interest =sum(r.interest  for r in rows),
            totals_penalty  =sum(r.penalty   for r in rows),
            totals_grand    =sum(r.total     for r in rows),
        )

        return PreviewClosureResponse(
            status=200,
            data={"rows": [r.dict() for r in rows], "summary": summary.dict()}
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


@router.post("/close_loan_closure", response_model=CloseClosureResponse)
def close_loan_closure(payload: CloseClosurePayload, db: Session = Depends(get_db)):
    try:
        loan = db.get(Loan, payload.loan_id)
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        pending: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .filter(
                LoanSchedule.loan_id == payload.loan_id,
                LoanSchedule.status == ScheduleStatus.pending,
            )
            .order_by(LoanSchedule.due_date.asc(), LoanSchedule.schedule_id.asc())
            .all()
        )
        if not pending:
            raise HTTPException(status_code=404, detail="No pending schedules for this loan")

        n = len(pending)

        total_principal = Decimal(payload.principal)
        total_interest  = Decimal(payload.interest)
        total_penalty   = Decimal(payload.penalty)

        if total_principal < 0 or total_interest < 0 or total_penalty < 0:
            raise HTTPException(status_code=400, detail="Amounts cannot be negative")

        p_shares = _split_integer_rupees(total_principal, n)
        i_shares = _split_integer_rupees(total_interest,  n)

        # Build output rows & write to DB
        rows_out: List[ClosureRow] = []
        for idx, sched in enumerate(pending):
            due_dt  = sched.due_date
            paid_dt = payload.paid_date
            pen     = (total_penalty.quantize(Decimal("0.00")) if idx == n - 1 else Decimal("0.00"))

            sched.penalty       = pen

            # mark as paid with given paid_date
             # (remove these 3 lines if you do NOT want to mark paid)
            sched.principal_paid = p_shares[idx]
            sched.interest_paid  = i_shares[idx]
            sched.paid_date      = paid_dt
            sched.status         = ScheduleStatus.paid

            db.add(sched)

            total   = (p_shares[idx] + i_shares[idx] + pen).quantize(Decimal("0.00"))
            due_no  = _due_number_for(db, payload.loan_id, due_dt)

            rows_out.append(ClosureRow(
                schedule_id=sched.schedule_id,
                due_number=due_no,
                due_date=due_dt,
                paid_date=paid_dt,
                principal=p_shares[idx],
                interest=i_shares[idx],
                penalty=pen,
                total=total,
            ))

        # Update the loan status
        loan.status = payload.new_status
        db.add(loan)

        # ───── Ledger + Rollup (exact logic adapted) ─────
        txn_group = int(datetime.now().strftime("%Y%m%d%H%M%S"))

        combined_total = sum((r.principal + r.interest + r.penalty) for r in rows_out)

        # Determine office/owner share per *entry*
        if payload.collector == "office":
            office_share = int(combined_total)
            owner_share  = 0
        elif payload.collector == "owner":
            office_share = 0
            owner_share  = int(combined_total)
        else:
            office_share = payload.office_amount or 0
            owner_share  = payload.owner_amount  or 0

        # Ledger entries by component
        # Customer ID for ledger: from loan
        customer_id = loan.customer_id

        for r in rows_out:
            # principal
            if r.principal > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    direction=Direction.IN,
                    amount=r.principal,
                    source="principal",
                    ref_id=r.schedule_id,
                    customer_id=customer_id,
                    note="",
                    collector=payload.collector,
                    pay_mode=payload.pay_mode,
                    office_amount=office_share,
                    owner_amount=owner_share,
                ))
            # interest
            if r.interest > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    direction=Direction.IN,
                    amount=r.interest,
                    source="interest",
                    ref_id=r.schedule_id,
                    customer_id=customer_id,
                    note="",
                    collector=payload.collector,
                    pay_mode=payload.pay_mode,
                    office_amount=office_share,
                    owner_amount=owner_share,
                ))
            # penalty (only last row will have > 0)
            if r.penalty and r.penalty > 0:
                db.add(LedgerTxn(
                    finance_id=payload.finance_id,
                    txn_group=txn_group,
                    due=r.due_number,
                    txn_date=r.paid_date,
                    direction=Direction.IN,
                    amount=r.penalty,
                    source="penalty",
                    ref_id=r.schedule_id,
                    customer_id=customer_id,
                    note="",
                    collector=payload.collector,
                    pay_mode=payload.pay_mode,
                    office_amount=office_share,
                    owner_amount=owner_share,
                ))

        # RollupDaily
        roll_date = payload.paid_date
        rollup = db.get(RollupDaily, (payload.finance_id, roll_date))
        if not rollup:
            prev = (
                db.query(RollupDaily)
                .filter(
                    RollupDaily.finance_id == payload.finance_id,
                    RollupDaily.roll_date < roll_date
                )
                .order_by(RollupDaily.roll_date.desc())
                .first()
            )
            prev_amt = prev.amount_in_hand if prev else 0
            rollup = RollupDaily(
                finance_id=payload.finance_id,
                roll_date=roll_date,
                principal=0,
                interest=0,
                penalty=0,
                profit=0,
                amount_in_hand=prev_amt,
                office=0,
                owner=0,
                due=0,
            )
            db.add(rollup)

        tot_p = sum(r.principal for r in rows_out)
        tot_i = sum(r.interest  for r in rows_out)
        tot_pen = sum(r.penalty for r in rows_out)
        tot_amt = (tot_p + tot_i + tot_pen)

        rollup.principal      += int(tot_p)
        rollup.interest       += int(tot_i)
        rollup.penalty        += int(tot_pen)
        rollup.profit         += int(tot_i + tot_pen)
        rollup.amount_in_hand += int(tot_amt)

        if payload.collector == "office":
            rollup.office += int(tot_amt)
        elif payload.collector == "owner":
            rollup.owner  += int(tot_amt)
        else:
            rollup.office += payload.office_amount or 0
            rollup.owner  += payload.owner_amount  or 0

        # In your snippet: due += principal + interest (no penalty)
        rollup.due += int(tot_p + tot_i)

        # propagate increments to subsequent days
        subsequent = (
            db.query(RollupDaily)
            .filter(
                RollupDaily.finance_id == payload.finance_id,
                RollupDaily.roll_date > roll_date
            )
            .order_by(RollupDaily.roll_date.asc())
            .all()
        )
        if subsequent:
            for rday in subsequent:
                rday.amount_in_hand += int(tot_amt)
                if payload.collector == "office":
                    rday.office += int(tot_amt)
                elif payload.collector == "owner":
                    rday.owner += int(tot_amt)
                else:
                    rday.office += payload.office_amount or 0
                    rday.owner  += payload.owner_amount  or 0

        # Final commit
        db.commit()

        summary = ClosureSummary(
            filling_dues_count=n,
            totals_principal=tot_p,
            totals_interest=tot_i,
            totals_penalty=tot_pen,
            totals_grand=tot_amt,
        )

        return CloseClosureResponse(
            status=200,
            data={
                "loan_id": loan.loan_id,
                "affected_rows": n,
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
