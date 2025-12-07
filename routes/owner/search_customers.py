
import re
from typing import List, Optional, Dict
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, or_, func, desc, literal
from sqlalchemy.orm import Session, joinedload

from database import get_db
from models import Customer, Vehicle, Loan, LoanStatus

router = APIRouter(prefix="/search", tags=["Loans"])


class ActiveLoanHit(BaseModel):
    full_name: str
    loan_amount: float
    hp_id: str
    vehicle: Optional[str] = None
    vehicle_no: Optional[str] = None
    due_amount: float
    customer_id:int
    loan_id:int


# Updated response model to include pagination info
class ActiveLoanResponse(BaseModel):
    status: int
    data: List[ActiveLoanHit]
    total_count: Optional[int] = None
    has_more: Optional[bool] = None


@router.get("/active_customers", response_model=ActiveLoanResponse)
async def search_active_loans(
    finance_id: int = Query(..., description="Finance / tenant ID"),
    q: str = Query(..., min_length=1, description="name | HP ID | vehicle no | vehicle name/model"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    db: Session = Depends(get_db),

):
    try:
        raw = q.strip()
        compact = raw.replace(" ", "").lower()
        like_txt = f"%{raw}%"

        cust_sel = (
            select(Customer.customer_id, Customer.hp_id, Customer.full_name)
            .where(Customer.finance_id == finance_id)
        )

        conds = [Customer.full_name.ilike(like_txt)]
        # Search hp_id dynamically - if input contains digits, search for patterns
        if re.search(r'\d', raw):
            # Extract just the numeric part for flexible matching
            digits = ''.join(filter(str.isdigit, raw))
            if digits:
                # Search for hp_ids containing these digits
                conds.append(Customer.hp_id.like(f'%{digits}%'))
        
        # Also add exact match if it's pure digits
        if raw.isdigit():
            conds.append(Customer.hp_id == raw)

        # vehicle number (registration) - compact/space-insensitive
        conds.append(
            select(literal(1)).select_from(Vehicle)
            .where(
                Vehicle.customer_id == Customer.customer_id,
                func.lower(func.replace(Vehicle.registration_no, " ", "")).like(f"%{compact}%"),
            ).exists()
        )

        # vehicle name / model
        conds.append(
            select(literal(1)).select_from(Vehicle)
            .where(
                Vehicle.customer_id == Customer.customer_id,
                or_(
                    Vehicle.vehicle_name.ilike(like_txt),
                    Vehicle.vehicle_model.ilike(like_txt),
                ),
            ).exists()
        )

        # Get total count for pagination
        count_query = (
            select(func.count(Customer.customer_id))
            .where(Customer.finance_id == finance_id)
            .where(or_(*conds))
        )
        total_count = db.execute(count_query).scalar()

        # Apply pagination
        cust_rows = db.execute(
            cust_sel.where(or_(*conds))
            .offset(offset)
            .limit(limit)
        ).all()
        
        if not cust_rows:
            return ActiveLoanResponse(
                status=200, 
                data=[],
                total_count=total_count,
                has_more=False
            )

        cust_ids = [r.customer_id for r in cust_rows]
        cust_map = {r.customer_id: (r.full_name, r.hp_id) for r in cust_rows}

        # -------- STEP 2: latest loan per customer (excluding closed loans) --------
        active_loans = (
            db.query(Loan)
            .options(joinedload(Loan.customer))
            .filter(
                Loan.customer_id.in_(cust_ids),
                Loan.status != LoanStatus.closed,
            )
            .order_by(Loan.loan_id.desc())   # newest first
            .all()
        )
        latest_active: Dict[int, Loan] = {}
        for ln in active_loans:
            # keep first encountered (newest) per customer
            latest_active.setdefault(ln.customer_id, ln)

        if not latest_active:
            return ActiveLoanResponse(
                status=200, 
                data=[],
                total_count=total_count,
                has_more=offset + limit < total_count
            )

        # -------- STEP 3: first vehicle per customer (if any) --------
        veh_rows = (
            db.query(Vehicle)
            .filter(Vehicle.customer_id.in_(cust_ids))
            .order_by(Vehicle.customer_id.asc(), Vehicle.vehicle_id.asc())
            .all()
        )
        first_vehicle: Dict[int, Vehicle] = {}
        for v in veh_rows:
            first_vehicle.setdefault(v.customer_id, v)

        # -------- STEP 4: assemble results --------
        results: List[ActiveLoanHit] = []
        for cid, ln in latest_active.items():
            full_name, hp_id = cust_map.get(cid, ("", ""))
            veh = first_vehicle.get(cid)

            vehicle_label = None
            if veh:
                if veh.vehicle_name and veh.vehicle_model:
                    vehicle_label = f"{veh.vehicle_name} {veh.vehicle_model}"
                else:
                    vehicle_label = veh.vehicle_name or veh.vehicle_model

            results.append(
                ActiveLoanHit(
                    customer_id=cid,
                    loan_id=ln.loan_id,
                    full_name=full_name,
                    loan_amount=float(ln.loan_amount or 0.0),
                    hp_id=hp_id,
                    vehicle=vehicle_label,
                    vehicle_no=(veh.registration_no if veh else None),
                    due_amount=float(ln.dc or 0.0),  # your semantics for "due"
                )
            )

        # Calculate if there are more results
        has_more = offset + limit < total_count

        return ActiveLoanResponse(
            status=200, 
            data=results,
            total_count=total_count,
            has_more=has_more
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


