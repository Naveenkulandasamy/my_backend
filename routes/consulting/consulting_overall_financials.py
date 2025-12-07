"""
Consulting Monthly/Yearly Rollups
Returns monthly summary for consulting mode (mirrors /financials/overall in finance).
"""
from calendar import monthrange
from datetime import date, datetime, timezone
from typing import Dict, Any, List, Optional

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database import get_db
from models import (
    ConsultingRollupMonthly,
    ConsultingVehicle,
    VehicleExpense,
    ConsultingExpense,
    ConsultingBrokerCommission,
    CommissionStatus,
)

router = APIRouter(prefix="/consulting/financials", tags=["Consulting Financials"])


def _month_bounds(y: int, m: int) -> tuple[date, date]:
    return date(y, m, 1), date(y, m, monthrange(y, m)[1])


def recompute_consulting_month(
    db: Session, finance_id: int, year: int, month: int
) -> ConsultingRollupMonthly:
    """
    Recompute a single consulting month from source tables.

    Profit Calculation Logic:
    - Gross Profit = SUM(sold_price - buy_price) for vehicles SOLD that month (by sold_date)
    - Vehicle Expense = SUM(amount) from vehicle_expenses WHERE settled_date in month AND is_settled=True
    - Quick Expense = SUM(expense) from consulting_expenses WHERE txn_date in month
    - Brokerage = SUM(paid_amount) for commissions PAID that month (by paid_date, status=paid)
    - Net Profit = Gross Profit - Vehicle Expense - Quick Expense - Brokerage
    """
    start, end = _month_bounds(year, month)

    # Vehicles BOUGHT this month (by bought_date)
    bought_q = db.execute(
        select(
            func.count(ConsultingVehicle.id),
            func.coalesce(func.sum(ConsultingVehicle.buy_price), 0),
        ).where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.bought_date.between(start, end),
        )
    ).one()
    vehicles_bought_count = bought_q[0] or 0
    vehicles_bought_amount = int(bought_q[1] or 0)

    # Vehicles SOLD this month (by sold_date) - get sold_price and buy_price for gross profit
    sold_q = db.execute(
        select(
            func.count(ConsultingVehicle.id),
            func.coalesce(func.sum(ConsultingVehicle.sold_price), 0),
            func.coalesce(func.sum(ConsultingVehicle.buy_price), 0),  # buy_price of sold vehicles
        ).where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.sold_date.is_not(None),
            ConsultingVehicle.sold_date.between(start, end),
        )
    ).one()
    vehicles_sold_count = sold_q[0] or 0
    vehicles_sold_amount = int(sold_q[1] or 0)
    sold_vehicles_buy_amount = int(sold_q[2] or 0)

    # Gross Profit = sold_price - buy_price for vehicles sold this month
    gross_profit = vehicles_sold_amount - sold_vehicles_buy_amount

    # Vehicle Expense - based on settled_date and is_settled=True
    vehicle_expense = db.execute(
        select(func.coalesce(func.sum(VehicleExpense.amount), 0))
        .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
        .where(
            ConsultingVehicle.finance_id == finance_id,
            VehicleExpense.is_settled == True,
            VehicleExpense.settled_date.is_not(None),
            VehicleExpense.settled_date.between(start, end),
        )
    ).scalar() or 0

    # Quick Expense - based on txn_date
    quick_expense = db.execute(
        select(func.coalesce(func.sum(ConsultingExpense.expense), 0)).where(
            ConsultingExpense.finance_id == finance_id,
            ConsultingExpense.txn_date.between(start, end),
        )
    ).scalar() or 0

    # Brokerage - based on paid_date (settlement date), only count PAID commissions
    brokerage = db.execute(
        select(func.coalesce(func.sum(ConsultingBrokerCommission.paid_amount), 0))
        .where(
            ConsultingBrokerCommission.finance_id == finance_id,
            ConsultingBrokerCommission.status == CommissionStatus.paid,
            ConsultingBrokerCommission.paid_date.is_not(None),
            func.DATE(ConsultingBrokerCommission.paid_date).between(start, end),
        )
    ).scalar() or 0

    total_expense = int(vehicle_expense) + int(quick_expense) + int(brokerage)

    # Net Profit = Gross Profit - All Expenses
    profit = gross_profit - total_expense

    row = db.get(
        ConsultingRollupMonthly, {"finance_id": finance_id, "year": year, "month": month}
    )
    if row:
        row.vehicles_bought_count = vehicles_bought_count
        row.vehicles_sold_count = vehicles_sold_count
        row.vehicles_bought_amount = vehicles_bought_amount
        row.vehicles_sold_amount = vehicles_sold_amount
        row.vehicle_expense = int(vehicle_expense)
        row.quick_expense = int(quick_expense)
        row.brokerage = int(brokerage)
        row.total_expense = total_expense
        row.profit = profit
    else:
        row = ConsultingRollupMonthly(
            finance_id=finance_id,
            year=year,
            month=month,
            vehicles_bought_count=vehicles_bought_count,
            vehicles_sold_count=vehicles_sold_count,
            vehicles_bought_amount=vehicles_bought_amount,
            vehicles_sold_amount=vehicles_sold_amount,
            vehicle_expense=int(vehicle_expense),
            quick_expense=int(quick_expense),
            brokerage=int(brokerage),
            total_expense=total_expense,
            profit=profit,
        )
        db.add(row)

    return row


def full_recompute_consulting_all_months(db: Session, finance_id: int, year: int) -> None:
    """Recompute all months for a finance/year."""
    for m in range(1, 13):
        recompute_consulting_month(db, finance_id, year, m)
    db.commit()


@router.get("/overall")
def get_consulting_monthly_rollup(
    finance_id: int = Query(...),
    year: Optional[int] = Query(None, description="Defaults to current running year"),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    tz_now = datetime.now(timezone.utc)
    current_year = tz_now.year

    # Get years from multiple sources to ensure we capture all data
    year_set = set()

    # From rollup table
    rollup_years = db.execute(
        select(ConsultingRollupMonthly.year)
        .where(ConsultingRollupMonthly.finance_id == finance_id)
        .distinct()
    ).scalars().all()
    year_set.update(rollup_years)

    # From vehicles (bought_date and sold_date)
    vehicle_years = db.execute(
        select(func.year(ConsultingVehicle.bought_date))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.bought_date.is_not(None)
        )
        .distinct()
    ).scalars().all()
    year_set.update([y for y in vehicle_years if y])

    sold_years = db.execute(
        select(func.year(ConsultingVehicle.sold_date))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.sold_date.is_not(None)
        )
        .distinct()
    ).scalars().all()
    year_set.update([y for y in sold_years if y])

    # Always include current year
    year_set.add(current_year)

    available_years: List[int] = sorted(year_set, reverse=True)

    if year is None:
        year = available_years[0] if available_years else current_year

    # Recompute the entire year before returning (keeps rollup fresh after any write)
    full_recompute_consulting_all_months(db, finance_id, year)

    rows: List[ConsultingRollupMonthly] = (
        db.query(ConsultingRollupMonthly)
        .filter(
            ConsultingRollupMonthly.finance_id == finance_id,
            ConsultingRollupMonthly.year == year,
        )
        .order_by(ConsultingRollupMonthly.month.asc())
        .all()
    )

    months: List[Dict[str, int]] = []
    totals = {
        "profit": 0,
        "vehicles_bought": 0,
        "vehicles_sold": 0,
        "vehicles_bought_amount": 0,
        "vehicles_sold_amount": 0,
        "vehicle_expense": 0,
        "quick_expense": 0,
        "brokerage": 0,
        "total_expense": 0,
    }

    for r in rows:
        item = {
            "month": r.month,
            "profit": r.profit or 0,
            "vehicles_bought": r.vehicles_bought_count or 0,
            "vehicles_sold": r.vehicles_sold_count or 0,
            "vehicles_bought_amount": r.vehicles_bought_amount or 0,
            "vehicles_sold_amount": r.vehicles_sold_amount or 0,
            "vehicle_expense": r.vehicle_expense or 0,
            "quick_expense": r.quick_expense or 0,
            "brokerage": r.brokerage or 0,
            "total_expense": r.total_expense or 0,
        }
        months.append(item)
        for k in totals:
            totals[k] += item[k]

    agg = (
        db.query(
            func.coalesce(func.sum(ConsultingRollupMonthly.profit), 0).label("profit"),
            func.coalesce(
                func.sum(ConsultingRollupMonthly.vehicles_bought_count), 0
            ).label("vehicles_bought"),
            func.coalesce(
                func.sum(ConsultingRollupMonthly.vehicles_sold_count), 0
            ).label("vehicles_sold"),
            func.coalesce(
                func.sum(ConsultingRollupMonthly.vehicles_bought_amount), 0
            ).label("vehicles_bought_amount"),
            func.coalesce(
                func.sum(ConsultingRollupMonthly.vehicles_sold_amount), 0
            ).label("vehicles_sold_amount"),
            func.coalesce(
                func.sum(ConsultingRollupMonthly.vehicle_expense), 0
            ).label("vehicle_expense"),
            func.coalesce(func.sum(ConsultingRollupMonthly.quick_expense), 0).label(
                "quick_expense"
            ),
            func.coalesce(func.sum(ConsultingRollupMonthly.brokerage), 0).label(
                "brokerage"
            ),
            func.coalesce(func.sum(ConsultingRollupMonthly.total_expense), 0).label(
                "total_expense"
            ),
        )
        .filter(
            ConsultingRollupMonthly.finance_id == finance_id,
            ConsultingRollupMonthly.year == year,
        )
        .one()
    )

    year_totals = {
        "profit": int(agg.profit or 0),
        "vehicles_bought": int(agg.vehicles_bought or 0),
        "vehicles_sold": int(agg.vehicles_sold or 0),
        "vehicles_bought_amount": int(agg.vehicles_bought_amount or 0),
        "vehicles_sold_amount": int(agg.vehicles_sold_amount or 0),
        "vehicle_expense": int(agg.vehicle_expense or 0),
        "quick_expense": int(agg.quick_expense or 0),
        "brokerage": int(agg.brokerage or 0),
        "total_expense": int(agg.total_expense or 0),
    }

    return {
        "status": 200,
        "data": {
            "finance_id": finance_id,
            "available_years": available_years,
            "months": months,
            "totals": totals,
            "year_totals": year_totals,
        },
    }
