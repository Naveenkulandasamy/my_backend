# services/rollup_monthly.py
from datetime import date
from calendar import monthrange
from sqlalchemy import func, and_
from sqlalchemy.orm import Session

from rollup_monthly import RollupMonthly
from models import RollupDaily  # your existing model shown in the prompt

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
        principal=int(agg.principal or 0),
        interest=int(agg.interest or 0),
        penalty=int(agg.penalty or 0),
        expense=int(agg.expense or 0),
        profit=int(agg.profit or 0),  # monthly profit = SUM(daily.profit)
        amount_in_hand=int(agg.amount_in_hand or 0),  # if you want "last day only", replace with separate query
        office=int(agg.office or 0),
        owner=int(agg.owner or 0),
        due=int(agg.due or 0),
        new_cust=int(agg.new_cust or 0),
        closed_cust=int(agg.closed_cust or 0),
        vehicle_bought=int(agg.vehicle_bought or 0),
        vehicle_sold=int(agg.vehicle_sold or 0),
        vehicle_expense=int(agg.vehicle_expense or 0),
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
