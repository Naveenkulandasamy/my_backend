from datetime import date
from typing import Optional, List, Dict
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, case, and_
from sqlalchemy.orm import Session
from database import get_db
from models import Loan, LoanSchedule, CustomerPhone, Customer, Finance, LoanStatus, Vehicle

router = APIRouter(prefix="/client", tags=["Ledger"])

@router.get("/all_loans")
async def loans_by_phone(
    phone_no: str = Query(..., description="Customer phone number"),
    db: Session = Depends(get_db),
):
    today = date.today()

    cust_ids = [
        cid for (cid,) in db.execute(
            select(CustomerPhone.customer_id).where(CustomerPhone.phone_no == phone_no)
        ).all()
    ]
    if not cust_ids:
        return {"status": 200, "data": []}  

    # Load customers (to get finance_id) & map
    customers = db.execute(
        select(Customer.customer_id, Customer.finance_id)
        .where(Customer.customer_id.in_(cust_ids))
    ).all()
    if not customers:
        return {"status": 200, "data": []}

    cust_to_fin: Dict[int, int] = {c.customer_id: c.finance_id for c in customers}
    fin_ids = list({c.finance_id for c in customers})

    fin_rows = db.execute(
        select(Finance.finance_id, Finance.name, Finance.address_id)
        .where(Finance.finance_id.in_(fin_ids))
    ).all()
    fin_map = {f.finance_id: (f.finance_id, f.name, f.address_id) for f in fin_rows}

    # Get loans with vehicle information
    loans = db.execute(
        select(
            Loan.loan_id,
            Loan.customer_id,
            Loan.term_months,
            Loan.status,
            Loan.loan_amount,
            Loan.interest_rate,
            Loan.balloon_date,
            Vehicle.registration_no.label("vehicle_number"),
            Vehicle.vehicle_type,
            Vehicle.vehicle_model
        )
        .join(Vehicle, Loan.customer_id == Vehicle.customer_id)
        .where(Loan.customer_id.in_(cust_ids))# Only active loans
    ).all()
    
    if not loans:
        return {"status": 200, "data": []}

    loan_ids = [l.loan_id for l in loans]

    PENDING = "pending"
    PAID = "paid"

    sched_aggs = db.execute(
        select(
            LoanSchedule.loan_id.label("loan_id"),
            func.max(LoanSchedule.principal_due + LoanSchedule.interest_due).label("due_amount"),
            func.sum(
                case(
                    (LoanSchedule.status != PENDING,
                     LoanSchedule.principal_paid + LoanSchedule.interest_paid + LoanSchedule.penalty),
                    else_=0,
                )
            ).label("paid_amount"),
            func.sum(
                case(
                    (and_(LoanSchedule.status == PENDING, LoanSchedule.due_date <= today), 1),
                    else_=0,
                )
            ).label("pending_dues"),
            func.sum(
                case(
                    (and_(LoanSchedule.due_date <= today, LoanSchedule.status != PAID),
                     (LoanSchedule.principal_due + LoanSchedule.interest_due)
                     - (LoanSchedule.principal_paid + LoanSchedule.interest_paid)),
                    else_=0,
                )
            ).label("pending_amount"),
            func.min(
                case(
                    (and_(LoanSchedule.status == PENDING, LoanSchedule.due_date > today),
                     LoanSchedule.due_date),
                    else_=None,
                )
            ).label("next_due_date"),
        )
        .where(LoanSchedule.loan_id.in_(loan_ids))
        .group_by(LoanSchedule.loan_id)
    ).all()

    agg_map = {row.loan_id: row for row in sched_aggs}

    data: List[dict] = []
    for l in loans:
        finance_id = cust_to_fin.get(l.customer_id)
        fin_id, fin_name, fin_location = fin_map.get(finance_id, (finance_id, None, None))
        agg = agg_map.get(l.loan_id)
        status="closed" if l.status == LoanStatus.closed else "active"
       

        item = {
            "finance_id": fin_id,
            "finance_name": fin_name,
            "finance_location": fin_location,
            "customer_id": l.customer_id,
            "loan_id": l.loan_id,
            "vehicle_number": l.vehicle_number,
            "vehicle_type": l.vehicle_type,
            "vehicle_model": l.vehicle_model,
            "loan_amount": float(l.loan_amount or 0),
            "interest_rate": float(l.interest_rate or 0),
            "loan_date": l.balloon_date.strftime("%d %b %Y") if l.balloon_date else None,
            "term_months": l.term_months,
            "status": status,
            "due_amount": float(getattr(agg, "due_amount", 0) or 0),
            "paid_amount": float(agg.paid_amount or 0) if agg else 0.0,
            "pending_amount": float(agg.pending_amount or 0) if agg else 0.0,
            "pending_dues": int(agg.pending_dues or 0) if agg else 0,
            "next_due_date": agg.next_due_date.strftime("%d %b %Y") if agg and agg.next_due_date else None,
        }

        data.append(item)


        print("data", data)



    return {"status": 200, "data": data}


@router.get("/dashboard_summary")
async def dashboard_summary(
    phone_no: str = Query(..., description="Customer phone number"),
    db: Session = Depends(get_db),
):
    today = date.today()
    current_month = today.month
    current_year = today.year

    cust_ids = [
        cid for (cid,) in db.execute(
            select(CustomerPhone.customer_id).where(CustomerPhone.phone_no == phone_no)
        ).all()
    ]
    if not cust_ids:
        return {"status": 200, "data": {"total_loans": 0, "active_loans": 0, "current_month_due": 0}}

    # Get total loans count
    total_loans = db.execute(
        select(func.count(Loan.loan_id))
        .where(Loan.customer_id.in_(cust_ids))
    ).scalar()

    # Get active loans count
    active_loans = db.execute(
        select(func.count(Loan.loan_id))
        .where(Loan.customer_id.in_(cust_ids))
        .where(Loan.status != LoanStatus.closed)
    ).scalar()

    # Get current month due amount
    active_loan_ids = [
        lid for (lid,) in db.execute(
            select(Loan.loan_id)
            .where(Loan.customer_id.in_(cust_ids))
            .where(Loan.status != LoanStatus.closed)
        ).all()
    ]

    current_month_due = 0
    if active_loan_ids:
        current_month_due = db.execute(
            select(func.sum(
                (LoanSchedule.principal_due + LoanSchedule.interest_due)
                - (LoanSchedule.principal_paid + LoanSchedule.interest_paid)
            ))
            .where(LoanSchedule.loan_id.in_(active_loan_ids))
            .where(func.extract('month', LoanSchedule.due_date) == current_month)
            .where(func.extract('year', LoanSchedule.due_date) == current_year)
            .where(LoanSchedule.status == 'pending')
        ).scalar() or 0

    return {
        "status": 200, 
        "data": {
            "total_loans": int(total_loans or 0),
            "active_loans": int(active_loans or 0),
            "current_month_due": float(current_month_due)
        }
    }


@router.get("/loan_history")
async def loan_history(
    phone_no: str = Query(..., description="Customer phone number"),
    db: Session = Depends(get_db),
):
    

    return {"status": 200, "data": []}

