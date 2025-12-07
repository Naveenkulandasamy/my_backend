from datetime import date
from typing import List,Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy import case, func, and_,or_
from sqlalchemy.orm import Session
from pydantic import BaseModel, condecimal
from database import get_db
from models import Loan, LoanSchedule, ScheduleStatus

router = APIRouter(prefix="/loan_schedule", tags=["LoanSchedule"])
today = date.today()



@router.get("/list")
async def list_schedules(
    loan_id: int = Query(..., description="Loan ID"),
    db: Session = Depends(get_db),
):
    try:
        if not db.query(Loan).filter_by(loan_id=loan_id).first():
            raise HTTPException(404, "Loan not found")


        seq_map = {
            sid: idx + 1
            for idx, (sid,) in enumerate(
                db.query(LoanSchedule.schedule_id)
                  .filter(LoanSchedule.loan_id == loan_id)
                  .order_by(LoanSchedule.schedule_id)            # oldest → newest
                  .all()
            )
        }

        # late‑days expression (unchanged) -------------------------------------
        late_days_expr = case(
            (
                and_(
                    LoanSchedule.status == ScheduleStatus.overdue,
                    LoanSchedule.due_date < today,
                ),
                func.datediff(today, LoanSchedule.due_date),
            ),
            (
                and_(
                    LoanSchedule.status != ScheduleStatus.pending,
                    LoanSchedule.paid_date.isnot(None),
                    LoanSchedule.paid_date > LoanSchedule.due_date,
                ),
                func.datediff(LoanSchedule.paid_date, LoanSchedule.due_date),
            ),
            else_=0,
        )

                # 1️⃣  row-filter: include every schedule whose due_date is today or earlier
        # COMMENTED OUT: Previous logic that filtered schedules by due_date or status
        rows = (
            db.query(LoanSchedule, late_days_expr.label("late_days"))
            .filter(
                LoanSchedule.loan_id == loan_id,
                or_(
                    LoanSchedule.due_date <= today,                  # dues up‑to‑today
                    LoanSchedule.status != ScheduleStatus.pending    # or already paid/closed
                )
            )
            .order_by(LoanSchedule.schedule_id.desc())               # newest first for UI
            .all()
        )
        
        # Get ALL schedules for table_view (ordered by schedule_id ascending 1,2,3,4...)
        all_rows = (
            db.query(LoanSchedule, late_days_expr.label("late_days"))
            .filter(LoanSchedule.loan_id == loan_id)
            .order_by(LoanSchedule.schedule_id.asc())               # ascending order: 1,2,3,4...
            .all()
        )

        # 2️⃣  pick *one* reference row (oldest instalment) for principal/interest due
        first_row: LoanSchedule | None = (
            db.query(LoanSchedule)
            .filter(LoanSchedule.loan_id == loan_id)
            .order_by(LoanSchedule.schedule_id)        # oldest
            .first()
        )

        if not first_row:
            raise HTTPException(404, "No schedules found")

        # 3️⃣  build table_view data with ALL schedules
        overall_late_days = 0
        table_view_data = []
        for s, ld in all_rows:
            overall_late_days += int(ld or 0)
            row_data = {
                "id":             s.schedule_id,
                "schedule_id": seq_map[s.schedule_id],  # 1,2,3…
                "due_date":       s.due_date,
                "principal_due":  float(s.principal_due),
                "interest_due":   float(s.interest_due),
                "principal_paid": float(s.principal_paid),
                "interest_paid":  float(s.interest_paid),
                "penalty":        float(s.penalty),
                "status":         s.status.value,
                "paid_date":      s.paid_date,
                "late_days":      int(ld or 0),
            }
            
            # Add total_amount for all rows with status other than pending
            if s.status.value != 'pending':
                row_data["total_amount"] = float(s.principal_paid) + float(s.interest_paid) + float(s.penalty)
            
            table_view_data.append(row_data)

        # 4️⃣  build card_view data with only PAID schedules in descending order
        paid_rows = (
            db.query(LoanSchedule, late_days_expr.label("late_days"))
            .filter(
                LoanSchedule.loan_id == loan_id,
                LoanSchedule.status != ScheduleStatus.pending  # only paid schedules
            )
            .order_by(LoanSchedule.schedule_id.desc())  # descending order (newest first)
            .all()
        )

        card_view_data = []
        for s, ld in paid_rows:
            row_data = {
                "id":             s.schedule_id,
                "schedule_id": seq_map[s.schedule_id],  # 1,2,3…
                "due_date":       s.due_date,
                "principal_due":  float(s.principal_due),
                "interest_due":   float(s.interest_due),
                "principal_paid": float(s.principal_paid),
                "interest_paid":  float(s.interest_paid),
                "penalty":        float(s.penalty),
                "status":         s.status.value,
                "paid_date":      s.paid_date,
                "late_days":      int(ld or 0),
            }
            
            # Add total_amount for all rows with status other than pending
            if s.status.value != 'pending':
                row_data["total_amount"] = float(s.principal_paid) + float(s.interest_paid) + float(s.penalty)
            
            card_view_data.append(row_data)

        # 5️⃣ Calculate how many dues should be paid by today
        # Using same logic as pending_dues.py for consistency
        dues_should_be_paid_count = (
            db.query(LoanSchedule)
            .filter(
                LoanSchedule.loan_id == loan_id,
                LoanSchedule.status == ScheduleStatus.pending,
                LoanSchedule.due_date <= today
            )
            .count()
        )

        # 6️⃣  due_summary built from *first_row* + running total of late_days
        due_summary = {
            "principal_due":     float(first_row.principal_due),
            "interest_due":      float(first_row.interest_due),
            "total_due":         float(first_row.principal_due) + float(first_row.interest_due),
            "overall_late_days": overall_late_days,
            "dues_should_be_paid": dues_should_be_paid_count,
            "pending_count": dues_should_be_paid_count,  # Add pending count for consistency with view pending
        }
        print("duesummmmmmmm",due_summary)

        print("table_view_data", table_view_data)
        print("card_view_data", card_view_data)

        return {
            "status":      200,
            "table_view":  table_view_data,
            "card_view":   card_view_data,
            "due_summary": due_summary,
        }


    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))



