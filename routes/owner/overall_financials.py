# routes/monthly.py
from datetime import datetime, timezone,date
from zoneinfo import ZoneInfo
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Depends, Query,HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func
from database import get_db
from models import RollupMonthly  # your model
from pydantic import BaseModel
from sqlalchemy.orm import Session
from calendar import monthrange
from database import get_db
from models import RollupMonthly, RollupDaily

router = APIRouter(prefix="/financials", tags=["Charts"])

@router.get("/overall")
def get_monthly_rollup(
    finance_id: int = Query(...),
    year: Optional[int] = Query(None, description="Defaults to current running year"),
    
    db: Session = Depends(get_db),
) -> Dict[str, Any]:

    tz: str = "Asia/Kolkata"
    year_rows = (
        db.query(RollupMonthly.year)
        .filter(RollupMonthly.finance_id == finance_id)
        .distinct()
        .order_by(RollupMonthly.year.desc())
        .all()
    )
    available_years: List[int] = [y for (y,) in year_rows]

    # pick year
    if year is None:
        try:
            year = datetime.now(ZoneInfo(tz)).year
        except Exception:
            year = datetime.now(timezone.utc).year

    # fetch months for selected year
    rows: List[RollupMonthly] = (
        db.query(RollupMonthly)
        .filter(RollupMonthly.finance_id == finance_id, RollupMonthly.year == year)
        .order_by(RollupMonthly.month.asc())
        .all()
    )

    months: List[Dict[str, int]] = []
    totals = {
        "profit": 0, "interest": 0, "dc": 0, "penalty": 0,
        "loans": 0, "vehicle_sold": 0,"expense":0
    }

    for r in rows:
        item = {
            "month": r.month,
            "profit": r.profit or 0,
            "interest": r.interest or 0,
            "dc": r.dc or 0,
            "penalty": r.penalty or 0,
            "loans": r.loans or 0,
            "vehicle_sold": r.vehicle_sold or 0,
            "expense":r.expense or 0
        }
        months.append(item)
        for k in totals:
            totals[k] += item[k]

    # SQL aggregated year totals (fast & exact)
    agg = (
        db.query(
            func.coalesce(func.sum(RollupMonthly.profit), 0).label("profit"),
            func.coalesce(func.sum(RollupMonthly.interest), 0).label("interest"),
            func.coalesce(func.sum(RollupMonthly.dc), 0).label("dc"),
            func.coalesce(func.sum(RollupMonthly.penalty), 0).label("penalty"),
            func.coalesce(func.sum(RollupMonthly.loans), 0).label("loans"),
            func.coalesce(func.sum(RollupMonthly.expense), 0).label("expense"),
            func.coalesce(func.sum(RollupMonthly.vehicle_sold), 0).label("vehicle_sold"),
        )
        .filter(RollupMonthly.finance_id == finance_id, RollupMonthly.year == year)
        .one()
    )

    year_totals = {
        "total_profit": int(agg.profit or 0),
        "total_interest": int(agg.interest or 0),
        "total_dc": int(agg.dc or 0),
        "total_penalty": int(agg.penalty or 0),
        "total_loans": int(agg.loans or 0),
        "total_expense": int(agg.expense or 0),
        "total_vehicle_sold": int(agg.vehicle_sold or 0),
    }

    return {
        "status": 200,
        "data": {
            "finance_id": finance_id,
            "available_years": available_years,  
            "months": months,
            "totals": totals,          # sum of months returned
            "year_totals": year_totals # full-year cards
        },
    }


def _month_bounds(y: int, m: int) -> tuple[date, date]:
    return date(y, m, 1), date(y, m, monthrange(y, m)[1])

def _ym_from_roll_date(d: date) -> tuple[int, int]:
    return d.year, d.month

def recompute_month_from_daily(db: Session, finance_id: int, year: int, month: int) -> RollupMonthly:
    start, end = _month_bounds(year, month)

    agg = (
        db.query(
            func.coalesce(func.sum(RollupDaily.loans), 0).label("loans"),
            func.coalesce(func.sum(RollupDaily.dc), 0).label("dc"),
            func.coalesce(func.sum(RollupDaily.principal), 0).label("principal"),
            func.coalesce(func.sum(RollupDaily.interest), 0).label("interest"),
            func.coalesce(func.sum(RollupDaily.penalty), 0).label("penalty"),
            func.coalesce(func.sum(RollupDaily.expense), 0).label("expense"),
            func.coalesce(func.sum(RollupDaily.profit), 0).label("profit"),
            func.coalesce(func.sum(RollupDaily.amount_in_hand), 0).label("amount_in_hand"),
            func.coalesce(func.sum(RollupDaily.office), 0).label("office"),
            func.coalesce(func.sum(RollupDaily.owner), 0).label("owner"),
            func.coalesce(func.sum(RollupDaily.due), 0).label("due"),
            func.coalesce(func.sum(RollupDaily.new_cust), 0).label("new_cust"),
            func.coalesce(func.sum(RollupDaily.closed_cust), 0).label("closed_cust"),
            func.coalesce(func.sum(RollupDaily.vehicle_bought), 0).label("vehicle_bought"),
            func.coalesce(func.sum(RollupDaily.vehicle_sold), 0).label("vehicle_sold"),
            func.coalesce(func.sum(RollupDaily.vehicle_expense), 0).label("vehicle_expense"),
        )
        .filter(
            RollupDaily.finance_id == finance_id,
            RollupDaily.roll_date.between(start, end),
        )
        .one()
    )

    # Upsert into RollupMonthly
    row = (
        db.query(RollupMonthly)
        .filter(
            RollupMonthly.finance_id == finance_id,
            RollupMonthly.year == year,
            RollupMonthly.month == month,
        ).one_or_none()
    )

    payload = dict(
        loans=int(agg.loans or 0),
        dc=int(agg.dc or 0),
        interest=int(agg.interest or 0),
        penalty=int(agg.penalty or 0),
        expense=int(agg.expense or 0),
        profit=int(agg.profit or 0),  # monthly profit = SUM(daily.profit)
        due=int(agg.due or 0),
        vehicle_bought=int(agg.vehicle_bought or 0),
        vehicle_sold=int(agg.vehicle_sold or 0),
    )

    if row is None:
        row = RollupMonthly(finance_id=finance_id, year=year, month=month, **payload)
        db.add(row)
    else:
        for k, v in payload.items():
            setattr(row, k, v)

    db.commit()
    db.refresh(row)
    return row

def recompute_month_from_roll_date(db: Session, finance_id: int, roll_date: date) -> RollupMonthly:
    y, m = _ym_from_roll_date(roll_date)
    return recompute_month_from_daily(db, finance_id, y, m)

# ─────────────────────────────────────────────
#         BACKGROUND RECOMPUTE FUNCTION
# ─────────────────────────────────────────────

def full_recompute_all_months(finance_id: int):
    """
    REUSABLE BACKGROUND FUNCTION
    
    Recomputes ALL months for a finance_id from scratch.
    Call this function with BackgroundTasks.add_task() from any route.
    
    Usage:
        from routes.owner.overall_financials import full_recompute_all_months
        background_tasks.add_task(full_recompute_all_months, finance_id)
    """
    try:
        print(f"BACKGROUND: Starting full recompute for finance_id={finance_id}")
        
        # Create new DB session for background task
        from database import get_db
        db = next(get_db())
        
        try:
            # Find earliest and latest dates with data
            earliest_row = (
                db.query(RollupDaily.roll_date)
                .filter(RollupDaily.finance_id == finance_id)
                .order_by(RollupDaily.roll_date.asc())
                .first()
            )
            
            if not earliest_row:
                print(f"BACKGROUND: No rollup data found for finance_id={finance_id}")
                return
                
            earliest_date = earliest_row[0]
            latest_date = date.today()
            
            print(f"BACKGROUND: Recomputing from {earliest_date} to {latest_date}")
            
            # Get all unique year-month combinations to recompute
            current_date = earliest_date.replace(day=1)  # Start from first day of month
            months_processed = 0
            
            while current_date <= latest_date:
                year = current_date.year
                month = current_date.month
                
                print(f"BACKGROUND: Recomputing {year}-{month:02d}")
                
                # Call the recompute function directly (we're already in the same module)
                recompute_month_from_daily(db, finance_id, year, month)
                months_processed += 1
                
                # Move to next month
                if month == 12:
                    current_date = current_date.replace(year=year + 1, month=1)
                else:
                    current_date = current_date.replace(month=month + 1)
            
            db.commit()
            print(f"BACKGROUND: Successfully recomputed {months_processed} months for finance_id={finance_id}")
            
        except Exception as e:
            db.rollback()
            print(f"BACKGROUND: Error during recompute for finance_id={finance_id}: {str(e)}")
            raise
        finally:
            db.close()
            
    except Exception as e:
        print(f"BACKGROUND: Critical error in full_recompute_all_months: {str(e)}")
        # Don't raise - background tasks should not crash the main process


class RecomputeMonthlyIn(BaseModel):
    finance_id: int
    roll_date: date | None = None
    year: int | None = None
    month: int | None = None

@router.post("/monthly/recompute")
def recompute_monthly(payload: RecomputeMonthlyIn, db: Session = Depends(get_db)):
    if payload.roll_date:
        row = recompute_month_from_roll_date(db, payload.finance_id, payload.roll_date)
    else:
        if payload.year is None or payload.month is None:
            raise HTTPException(400, "Provide either roll_date or (year and month).")
        row = recompute_month_from_daily(db, payload.finance_id, payload.year, payload.month)

    return {
        "status": 200,
        "data": {
            "finance_id": row.finance_id,
            "year": row.year,
            "month": row.month,
            "totals": {
                "profit": row.profit,
                "interest": row.interest,
                "dc": row.dc,
                "penalty": row.penalty,
                "principal": row.principal,
                "due": row.due,
                "expense": row.expense,
                "amount_in_hand": row.amount_in_hand,
                "office": row.office,
                "owner": row.owner,
                "new_cust": row.new_cust,
                "closed_cust": row.closed_cust,
                "vehicle_bought": row.vehicle_bought,
                "vehicle_sold": row.vehicle_sold,
                "vehicle_expense": row.vehicle_expense,
            },
        },
    }
