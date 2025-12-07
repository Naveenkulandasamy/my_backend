"""
Consulting Mode Trends API
Provides profit trends grouped by period with vehicle counts, expenses, and broker commissions
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, func, desc, and_
from sqlalchemy.orm import Session

from database import get_db
from models import ConsultingVehicle, VehicleExpense, Finance, ConsultingBrokerCommission, ConsultingExpense, ConsultingLedgerTxn

router = APIRouter(prefix="/consulting/trends", tags=["Consulting Trends"])
logger = logging.getLogger("routes.consulting.trends")


# ───────────────────────── Pydantic Models ─────────────────────────
class Bar(BaseModel):
    bucket: str
    value: float


class ConsultingCardTotals(BaseModel):
    profit: float
    vehicle_bought_count: int
    vehicle_bought_amount: float
    vehicle_sold_count: int
    vehicle_sold_amount: float
    total_expenses: float
    vehicle_expense: float = 0
    brokerage: float = 0


class ConsultingSummaryPayload(BaseModel):
    gran: str
    bars: List[Bar]
    selected_bucket: str
    card_totals: ConsultingCardTotals


class VehicleRow(BaseModel):
    vehicle_id: int
    vehicle_num: str
    vehicle_model: str
    buy_price: float
    sold_price: float
    profit: float
    bought_date: Optional[date]
    sold_date: Optional[date]
    total_expenses: float
    dealer_name: Optional[str]
    workshop_name: Optional[str]


class ExpenseRow(BaseModel):
    expense_id: int
    vehicle_id: int
    vehicle_num: str
    expense_type: str
    amount: float
    expense_date: date
    is_settled: bool


class ConsultingMetricPayload(BaseModel):
    metric: str
    gran: str
    bars: List[Bar]
    selected_bucket: str
    rows: List[Any]


# ───────────────────────── Utils ─────────────────────────
def format_date_readable(d: date) -> str:
    """Format date as '9th Jul 25' instead of '2025-07-09'"""
    day = d.day
    if 11 <= day <= 13:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')
    return f"{day}{suffix} {d.strftime('%b')} '{d.strftime('%y')}"


def bucket_range(bucket: str, gran: str) -> Tuple[date, date]:
    """Parse bucket string to date range"""
    import re

    original_bucket = bucket
    bucket = bucket.replace("'", "'").replace(""", "'").replace(""", "'")

    if gran == "day":
        try:
            cleaned = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', bucket)
            d = datetime.strptime(cleaned, "%d %b '%y").date()
            return d, d
        except ValueError:
            d = datetime.strptime(bucket, "%Y-%m-%d").date()
            return d, d

    if gran == "week":
        if bucket.startswith("W"):
            w_part, m_part = bucket.split("-", 1)
            week_num = int(w_part[1:])
            year = 2000 + int(m_part[-2:])
            jan_1 = date(year, 1, 1)
            jan_1_weekday = jan_1.weekday()
            if jan_1_weekday <= 3:
                first_monday = jan_1 - timedelta(days=jan_1_weekday)
            else:
                first_monday = jan_1 + timedelta(days=(7 - jan_1_weekday))
            target_monday = first_monday + timedelta(weeks=week_num - 1)
            return target_monday, target_monday + timedelta(days=6)
        year, week = map(int, bucket.split("-W"))
        mon = datetime.strptime(f"{year} {week} 1", "%G %V %u").date()
        return mon, mon + timedelta(days=6)

    # Month parsing
    try:
        first = datetime.strptime(bucket, "%b'%y").date().replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        return first, nxt - timedelta(days=1)
    except ValueError:
        try:
            first = datetime.strptime(bucket.replace("'", ""), "%b%y").date().replace(day=1)
            nxt = (first + timedelta(days=32)).replace(day=1)
            return first, nxt - timedelta(days=1)
        except ValueError:
            raise ValueError(f"Cannot parse bucket '{original_bucket}'")


def get_week_label(week_year: int) -> str:
    """Convert week_year (YYYYWW format) to label like W28-Jul'25"""
    year = week_year // 100
    week = week_year % 100
    jan_1 = date(year, 1, 1)
    first_week_date = jan_1 + timedelta(weeks=week-1)
    month_name = first_week_date.strftime("%b")
    year_short = str(year)[2:]
    return f"W{week}-{month_name}'{year_short}"


def get_month_label(ym: str) -> str:
    """Convert YYYY-MM to label like Jul'25"""
    return datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")


# ───────────────────────── Profit Calculation ─────────────────────────
def calculate_profit_for_period(
    db: Session, fid: int, range_start: date, range_end: date
) -> float:
    """
    Calculate profit for a period (same formula as yearly summary):
    Profit = Sum of (sold_price - buy_price) for vehicles sold in period
             - Sum of vehicle expenses by settled_date (is_settled=True) in period
             - Sum of quick link expenses by txn_date in period
             - Sum of broker commissions for vehicles sold in period
    """
    # Get sum of (sold_price - buy_price) for vehicles sold in this period
    sold_profit = db.execute(
        select(
            func.coalesce(func.sum(ConsultingVehicle.sold_price - ConsultingVehicle.buy_price), 0)
        )
        .where(
            ConsultingVehicle.finance_id == fid,
            ConsultingVehicle.sold_date.between(range_start, range_end),
            ConsultingVehicle.sold_date.is_not(None)
        )
    ).scalar() or 0

    # Get sum of VEHICLE expenses by settled_date (is_settled=True) in this period
    # Same formula as yearly summary: vehicle_expenses table with settled_date and is_settled=True
    vehicle_expense_total = db.execute(
        select(func.coalesce(func.sum(VehicleExpense.amount), 0))
        .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
        .where(
            ConsultingVehicle.finance_id == fid,
            VehicleExpense.is_settled == True,
            VehicleExpense.settled_date.is_not(None),
            VehicleExpense.settled_date.between(range_start, range_end)
        )
    ).scalar() or 0

    # Get sum of QUICK LINK expenses by txn_date in this period
    quick_expense_total = db.execute(
        select(func.coalesce(func.sum(ConsultingExpense.expense), 0))
        .where(
            ConsultingExpense.finance_id == fid,
            ConsultingExpense.txn_date.between(range_start, range_end)
        )
    ).scalar() or 0

    # Total expenses = vehicle expenses + quick link expenses
    expense_total = float(vehicle_expense_total) + float(quick_expense_total)

    # Get sum of broker commissions PAID in this period (based on paid_date, not vehicle sold_date)
    # Only count paid commissions (status=paid) where paid_date falls in range
    from models import CommissionStatus
    broker_total = db.execute(
        select(func.coalesce(func.sum(ConsultingBrokerCommission.paid_amount), 0))
        .where(
            ConsultingBrokerCommission.finance_id == fid,
            ConsultingBrokerCommission.status == CommissionStatus.paid,
            ConsultingBrokerCommission.paid_date.is_not(None),
            func.DATE(ConsultingBrokerCommission.paid_date).between(range_start, range_end)
        )
    ).scalar() or 0

    profit = float(sold_profit) - expense_total - float(broker_total)
    return profit


# ───────────────────────── Bars Builders ─────────────────────────
def build_profit_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """
    Build profit bars grouped by period.
    Profit = (sold_price - buy_price) for sold vehicles - expenses by expense_date - broker commissions
    """
    bars = []

    from models import CommissionStatus

    if gran == "day":
        # Get all unique dates that have sold vehicles
        sold_dates = db.execute(
            select(ConsultingVehicle.sold_date)
            .where(
                ConsultingVehicle.finance_id == fid,
                ConsultingVehicle.sold_date.is_not(None),
                *([ConsultingVehicle.sold_date.between(start, end)] if start and end else [])
            )
            .group_by(ConsultingVehicle.sold_date)
            .order_by(ConsultingVehicle.sold_date.desc())
            .limit(90)
        ).scalars().all()

        # Get vehicle expense dates by settled_date (is_settled=True)
        vehicle_expense_dates = db.execute(
            select(VehicleExpense.settled_date)
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == fid,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
            )
            .group_by(VehicleExpense.settled_date)
        ).scalars().all()

        # Get quick link expense dates
        quick_expense_dates = db.execute(
            select(ConsultingExpense.txn_date)
            .where(
                ConsultingExpense.finance_id == fid,
                *([ConsultingExpense.txn_date.between(start, end)] if start and end else [])
            )
            .group_by(ConsultingExpense.txn_date)
        ).scalars().all()

        # Get broker commission paid dates
        broker_paid_dates = db.execute(
            select(func.DATE(ConsultingBrokerCommission.paid_date))
            .where(
                ConsultingBrokerCommission.finance_id == fid,
                ConsultingBrokerCommission.status == CommissionStatus.paid,
                ConsultingBrokerCommission.paid_date.is_not(None),
                *([func.DATE(ConsultingBrokerCommission.paid_date).between(start, end)] if start and end else [])
            )
            .group_by(func.DATE(ConsultingBrokerCommission.paid_date))
        ).scalars().all()

        all_dates = sorted(set(sold_dates) | set(vehicle_expense_dates) | set(quick_expense_dates) | set(d for d in broker_paid_dates if d))

        for d in all_dates:
            profit = calculate_profit_for_period(db, fid, d, d)
            if profit != 0:
                bars.append(Bar(bucket=format_date_readable(d), value=profit))

    elif gran == "week":
        # Get all weeks that have sold vehicles
        sold_weeks = db.execute(
            select(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
            .where(
                ConsultingVehicle.finance_id == fid,
                ConsultingVehicle.sold_date.is_not(None),
                *([ConsultingVehicle.sold_date.between(start, end)] if start and end else [])
            )
            .group_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
        ).scalars().all()

        # Get weeks with vehicle expenses by settled_date (is_settled=True)
        vehicle_expense_weeks = db.execute(
            select(func.YEARWEEK(VehicleExpense.settled_date, 3))
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == fid,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
            )
            .group_by(func.YEARWEEK(VehicleExpense.settled_date, 3))
        ).scalars().all()

        # Get weeks with quick link expenses
        quick_expense_weeks = db.execute(
            select(func.YEARWEEK(ConsultingExpense.txn_date, 3))
            .where(
                ConsultingExpense.finance_id == fid,
                *([ConsultingExpense.txn_date.between(start, end)] if start and end else [])
            )
            .group_by(func.YEARWEEK(ConsultingExpense.txn_date, 3))
        ).scalars().all()

        # Get weeks with broker commission payments
        broker_paid_weeks = db.execute(
            select(func.YEARWEEK(ConsultingBrokerCommission.paid_date, 3))
            .where(
                ConsultingBrokerCommission.finance_id == fid,
                ConsultingBrokerCommission.status == CommissionStatus.paid,
                ConsultingBrokerCommission.paid_date.is_not(None),
                *([func.DATE(ConsultingBrokerCommission.paid_date).between(start, end)] if start and end else [])
            )
            .group_by(func.YEARWEEK(ConsultingBrokerCommission.paid_date, 3))
        ).scalars().all()

        all_weeks = sorted(set(w for w in sold_weeks if w) | set(w for w in vehicle_expense_weeks if w) | set(w for w in quick_expense_weeks if w) | set(w for w in broker_paid_weeks if w))

        for week_year in all_weeks:
            label = get_week_label(week_year)
            range_start, range_end = bucket_range(label, "week")
            profit = calculate_profit_for_period(db, fid, range_start, range_end)
            if profit != 0:
                bars.append(Bar(bucket=label, value=profit))

    else:  # month
        # Get all months that have sold vehicles
        sold_months = db.execute(
            select(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
            .where(
                ConsultingVehicle.finance_id == fid,
                ConsultingVehicle.sold_date.is_not(None),
                *([ConsultingVehicle.sold_date.between(start, end)] if start and end else [])
            )
            .group_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
        ).scalars().all()

        # Get months with vehicle expenses by settled_date (is_settled=True)
        vehicle_expense_months = db.execute(
            select(func.DATE_FORMAT(VehicleExpense.settled_date, "%Y-%m"))
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == fid,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
            )
            .group_by(func.DATE_FORMAT(VehicleExpense.settled_date, "%Y-%m"))
        ).scalars().all()

        # Get months with quick link expenses
        quick_expense_months = db.execute(
            select(func.DATE_FORMAT(ConsultingExpense.txn_date, "%Y-%m"))
            .where(
                ConsultingExpense.finance_id == fid,
                *([ConsultingExpense.txn_date.between(start, end)] if start and end else [])
            )
            .group_by(func.DATE_FORMAT(ConsultingExpense.txn_date, "%Y-%m"))
        ).scalars().all()

        # Get months with broker commission payments
        broker_paid_months = db.execute(
            select(func.DATE_FORMAT(ConsultingBrokerCommission.paid_date, "%Y-%m"))
            .where(
                ConsultingBrokerCommission.finance_id == fid,
                ConsultingBrokerCommission.status == CommissionStatus.paid,
                ConsultingBrokerCommission.paid_date.is_not(None),
                *([func.DATE(ConsultingBrokerCommission.paid_date).between(start, end)] if start and end else [])
            )
            .group_by(func.DATE_FORMAT(ConsultingBrokerCommission.paid_date, "%Y-%m"))
        ).scalars().all()

        all_months = sorted(set(m for m in sold_months if m) | set(m for m in vehicle_expense_months if m) | set(m for m in quick_expense_months if m) | set(m for m in broker_paid_months if m))

        for ym in all_months:
            label = get_month_label(ym)
            range_start, range_end = bucket_range(label, "month")
            profit = calculate_profit_for_period(db, fid, range_start, range_end)
            if profit != 0:
                bars.append(Bar(bucket=label, value=profit))

    return bars


def build_vehicle_sold_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for count of vehicles sold by sold_date"""
    where = [
        ConsultingVehicle.finance_id == fid,
        ConsultingVehicle.sold_date.is_not(None)
    ]
    if start and end:
        where.append(ConsultingVehicle.sold_date.between(start, end))

    if gran == "day":
        rows = db.execute(
            select(
                ConsultingVehicle.sold_date,
                func.count().label("count")
            )
            .where(*where)
            .group_by(ConsultingVehicle.sold_date)
            .order_by(ConsultingVehicle.sold_date)
        ).all()
        return [Bar(bucket=format_date_readable(d), value=float(v)) for d, v in rows if v > 0]

    if gran == "week":
        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingVehicle.sold_date, 3),
                func.count().label("count")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
        ).all()
        return [Bar(bucket=get_week_label(wy), value=float(v)) for wy, v in rows if wy and v > 0]

    # Month
    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"),
            func.count().label("count")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
    ).all()
    return [Bar(bucket=get_month_label(ym), value=float(v)) for ym, v in rows if ym and v > 0]


def build_vehicle_bought_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for count of vehicles bought by bought_date"""
    where = [
        ConsultingVehicle.finance_id == fid,
        ConsultingVehicle.bought_date.is_not(None)
    ]
    if start and end:
        where.append(ConsultingVehicle.bought_date.between(start, end))

    if gran == "day":
        rows = db.execute(
            select(
                ConsultingVehicle.bought_date,
                func.count().label("count")
            )
            .where(*where)
            .group_by(ConsultingVehicle.bought_date)
            .order_by(ConsultingVehicle.bought_date)
        ).all()
        return [Bar(bucket=format_date_readable(d), value=float(v)) for d, v in rows if v > 0]

    if gran == "week":
        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingVehicle.bought_date, 3),
                func.count().label("count")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
        ).all()
        return [Bar(bucket=get_week_label(wy), value=float(v)) for wy, v in rows if wy and v > 0]

    # Month
    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"),
            func.count().label("count")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
    ).all()
    return [Bar(bucket=get_month_label(ym), value=float(v)) for ym, v in rows if ym and v > 0]


def build_vehicle_sold_amount_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for sum of sold_price by sold_date"""
    where = [
        ConsultingVehicle.finance_id == fid,
        ConsultingVehicle.sold_date.is_not(None)
    ]
    if start and end:
        where.append(ConsultingVehicle.sold_date.between(start, end))

    if gran == "day":
        rows = db.execute(
            select(
                ConsultingVehicle.sold_date,
                func.sum(ConsultingVehicle.sold_price).label("total")
            )
            .where(*where)
            .group_by(ConsultingVehicle.sold_date)
            .order_by(ConsultingVehicle.sold_date)
        ).all()
        return [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in rows if d and v and v > 0]

    if gran == "week":
        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingVehicle.sold_date, 3),
                func.sum(ConsultingVehicle.sold_price).label("total")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
        ).all()
        return [Bar(bucket=get_week_label(wy), value=float(v or 0)) for wy, v in rows if wy and v and v > 0]

    # Month
    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"),
            func.sum(ConsultingVehicle.sold_price).label("total")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
    ).all()
    return [Bar(bucket=get_month_label(ym), value=float(v or 0)) for ym, v in rows if ym and v and v > 0]


def build_vehicle_bought_amount_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for sum of buy_price by bought_date"""
    where = [
        ConsultingVehicle.finance_id == fid,
        ConsultingVehicle.bought_date.is_not(None)
    ]
    if start and end:
        where.append(ConsultingVehicle.bought_date.between(start, end))

    if gran == "day":
        rows = db.execute(
            select(
                ConsultingVehicle.bought_date,
                func.sum(ConsultingVehicle.buy_price).label("total")
            )
            .where(*where)
            .group_by(ConsultingVehicle.bought_date)
            .order_by(ConsultingVehicle.bought_date)
        ).all()
        return [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in rows if d and v and v > 0]

    if gran == "week":
        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingVehicle.bought_date, 3),
                func.sum(ConsultingVehicle.buy_price).label("total")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
        ).all()
        return [Bar(bucket=get_week_label(wy), value=float(v or 0)) for wy, v in rows if wy and v and v > 0]

    # Month
    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"),
            func.sum(ConsultingVehicle.buy_price).label("total")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
    ).all()
    return [Bar(bucket=get_month_label(ym), value=float(v or 0)) for ym, v in rows if ym and v and v > 0]


def build_expense_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for ONLY consulting expenses (normal business expenses), NOT vehicle expenses"""

    if gran == "day":
        where = [ConsultingExpense.finance_id == fid]
        if start and end:
            where.append(ConsultingExpense.txn_date.between(start, end))

        rows = db.execute(
            select(
                ConsultingExpense.txn_date,
                func.sum(ConsultingExpense.expense).label("total")
            )
            .where(*where)
            .group_by(ConsultingExpense.txn_date)
            .order_by(ConsultingExpense.txn_date)
        ).all()

        return [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in rows if d and v and v > 0]

    if gran == "week":
        where = [ConsultingExpense.finance_id == fid]
        if start and end:
            where.append(ConsultingExpense.txn_date.between(start, end))

        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingExpense.txn_date, 3),
                func.sum(ConsultingExpense.expense).label("total")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingExpense.txn_date, 3))
        ).all()

        return [Bar(bucket=get_week_label(wy), value=float(v or 0)) for wy, v in rows if wy and v and v > 0]

    # Month
    where = [ConsultingExpense.finance_id == fid]
    if start and end:
        where.append(ConsultingExpense.txn_date.between(start, end))

    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingExpense.txn_date, "%Y-%m"),
            func.sum(ConsultingExpense.expense).label("total")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingExpense.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingExpense.txn_date, "%Y-%m"))
    ).all()

    return [Bar(bucket=get_month_label(ym), value=float(v or 0)) for ym, v in rows if ym and v and v > 0]


def build_vehicle_expense_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for vehicle expenses by settled_date (is_settled=True) - same formula as yearly summary"""

    if gran == "day":
        rows = db.execute(
            select(
                VehicleExpense.settled_date,
                func.sum(VehicleExpense.amount).label("total")
            )
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == fid,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
            )
            .group_by(VehicleExpense.settled_date)
            .order_by(VehicleExpense.settled_date)
        ).all()

        return [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in rows if d and v and v > 0]

    if gran == "week":
        rows = db.execute(
            select(
                func.YEARWEEK(VehicleExpense.settled_date, 3),
                func.sum(VehicleExpense.amount).label("total")
            )
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == fid,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
            )
            .group_by(func.YEARWEEK(VehicleExpense.settled_date, 3))
        ).all()

        return [Bar(bucket=get_week_label(wy), value=float(v or 0)) for wy, v in rows if wy and v and v > 0]

    # Month
    rows = db.execute(
        select(
            func.DATE_FORMAT(VehicleExpense.settled_date, "%Y-%m"),
            func.sum(VehicleExpense.amount).label("total")
        )
        .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
        .where(
            ConsultingVehicle.finance_id == fid,
            VehicleExpense.is_settled == True,
            VehicleExpense.settled_date.is_not(None),
            *([VehicleExpense.settled_date.between(start, end)] if start and end else [])
        )
        .group_by(func.DATE_FORMAT(VehicleExpense.settled_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(VehicleExpense.settled_date, "%Y-%m"))
    ).all()

    return [Bar(bucket=get_month_label(ym), value=float(v or 0)) for ym, v in rows if ym and v and v > 0]


def build_brokerage_bars(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build bars for broker commissions based on paid_date (when commission was settled)"""
    from models import CommissionStatus

    if gran == "day":
        where = [
            ConsultingBrokerCommission.finance_id == fid,
            ConsultingBrokerCommission.status == CommissionStatus.paid,
            ConsultingBrokerCommission.paid_date.is_not(None)
        ]
        if start and end:
            where.append(func.DATE(ConsultingBrokerCommission.paid_date).between(start, end))

        rows = db.execute(
            select(
                func.DATE(ConsultingBrokerCommission.paid_date),
                func.sum(ConsultingBrokerCommission.paid_amount).label("total")
            )
            .where(*where)
            .group_by(func.DATE(ConsultingBrokerCommission.paid_date))
            .order_by(func.DATE(ConsultingBrokerCommission.paid_date))
        ).all()

        return [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in rows if d and v and v > 0]

    if gran == "week":
        where = [
            ConsultingBrokerCommission.finance_id == fid,
            ConsultingBrokerCommission.status == CommissionStatus.paid,
            ConsultingBrokerCommission.paid_date.is_not(None)
        ]
        if start and end:
            where.append(func.DATE(ConsultingBrokerCommission.paid_date).between(start, end))

        rows = db.execute(
            select(
                func.YEARWEEK(ConsultingBrokerCommission.paid_date, 3),
                func.sum(ConsultingBrokerCommission.paid_amount).label("total")
            )
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingBrokerCommission.paid_date, 3))
        ).all()

        return [Bar(bucket=get_week_label(wy), value=float(v or 0)) for wy, v in rows if wy and v and v > 0]

    # Month
    where = [
        ConsultingBrokerCommission.finance_id == fid,
        ConsultingBrokerCommission.status == CommissionStatus.paid,
        ConsultingBrokerCommission.paid_date.is_not(None)
    ]
    if start and end:
        where.append(func.DATE(ConsultingBrokerCommission.paid_date).between(start, end))

    rows = db.execute(
        select(
            func.DATE_FORMAT(ConsultingBrokerCommission.paid_date, "%Y-%m"),
            func.sum(ConsultingBrokerCommission.paid_amount).label("total")
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingBrokerCommission.paid_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingBrokerCommission.paid_date, "%Y-%m"))
    ).all()

    return [Bar(bucket=get_month_label(ym), value=float(v or 0)) for ym, v in rows if ym and v and v > 0]


# ───────────────────────── Card Totals Calculation ─────────────────────────
def calculate_card_totals(
    db: Session, fid: int, range_start: date, range_end: date
) -> ConsultingCardTotals:
    """
    Calculate card totals for a date range (same formula as yearly summary):
    - profit: (sold_price - buy_price) for sold vehicles - all expenses - broker commissions
    - vehicle_sold_count: count of vehicles sold by sold_date
    - vehicle_sold_amount: sum of sold_price by sold_date
    - vehicle_bought_count: count of vehicles bought by bought_date
    - vehicle_bought_amount: sum of buy_price by bought_date
    - total_expenses: sum of quick link expenses by txn_date
    - vehicle_expense: sum of vehicle expenses by settled_date (is_settled=True)
    """
    # Vehicles sold in range
    sold_stats = db.execute(
        select(
            func.count().label("count"),
            func.coalesce(func.sum(ConsultingVehicle.sold_price), 0).label("sold_amount"),
            func.coalesce(func.sum(ConsultingVehicle.sold_price - ConsultingVehicle.buy_price), 0).label("gross_profit")
        )
        .where(
            ConsultingVehicle.finance_id == fid,
            ConsultingVehicle.sold_date.between(range_start, range_end),
            ConsultingVehicle.sold_date.is_not(None)
        )
    ).first()

    # Vehicles bought in range
    bought_stats = db.execute(
        select(
            func.count().label("count"),
            func.coalesce(func.sum(ConsultingVehicle.buy_price), 0).label("amount")
        )
        .where(
            ConsultingVehicle.finance_id == fid,
            ConsultingVehicle.bought_date.between(range_start, range_end),
            ConsultingVehicle.bought_date.is_not(None)
        )
    ).first()

    # Vehicle expenses by settled_date (is_settled=True) - same formula as yearly summary
    vehicle_expense_total = db.execute(
        select(func.coalesce(func.sum(VehicleExpense.amount), 0))
        .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
        .where(
            ConsultingVehicle.finance_id == fid,
            VehicleExpense.is_settled == True,
            VehicleExpense.settled_date.is_not(None),
            VehicleExpense.settled_date.between(range_start, range_end)
        )
    ).scalar() or 0

    # Quick link expenses by txn_date in range
    quick_expense_total = db.execute(
        select(func.coalesce(func.sum(ConsultingExpense.expense), 0))
        .where(
            ConsultingExpense.finance_id == fid,
            ConsultingExpense.txn_date.between(range_start, range_end)
        )
    ).scalar() or 0

    # Broker commissions PAID in this period (based on paid_date, not vehicle sold_date)
    from models import CommissionStatus
    broker_total = db.execute(
        select(func.coalesce(func.sum(ConsultingBrokerCommission.paid_amount), 0))
        .where(
            ConsultingBrokerCommission.finance_id == fid,
            ConsultingBrokerCommission.status == CommissionStatus.paid,
            ConsultingBrokerCommission.paid_date.is_not(None),
            func.DATE(ConsultingBrokerCommission.paid_date).between(range_start, range_end)
        )
    ).scalar() or 0

    # Combined expenses for profit calculation
    combined_expenses = float(vehicle_expense_total) + float(quick_expense_total)

    # Profit = gross profit from sold vehicles - all expenses - broker commissions
    profit = float(sold_stats.gross_profit or 0) - combined_expenses - float(broker_total)

    return ConsultingCardTotals(
        profit=profit,
        vehicle_sold_count=int(sold_stats.count or 0),
        vehicle_sold_amount=float(sold_stats.sold_amount or 0),
        vehicle_bought_count=int(bought_stats.count or 0),
        vehicle_bought_amount=float(bought_stats.amount or 0),
        total_expenses=float(quick_expense_total),  # Only consulting/business expenses
        vehicle_expense=float(vehicle_expense_total),  # Only vehicle/workshop expenses
        brokerage=float(broker_total)  # Broker commissions
    )


# ───────────────────────── Endpoints ─────────────────────────
@router.get("/summary", response_model=ConsultingSummaryPayload)
async def consulting_trends_summary(
    finance_id: int = Query(...),
    gran: str = Query("month", pattern="^(day|week|month)$"),
    bucket: Optional[str] = Query(None),
    start: Optional[date] = Query(None),
    end: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Get consulting trends summary.
    Profit = (sold_price - buy_price) for sold vehicles - expenses by expense_date - broker commissions
    """
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"
    logger.info(
        "CONSULTING TRENDS: summary request finance_id=%s finance_name=%s gran=%s",
        finance_id, finance_name, gran
    )

    # Build profit bars
    bars = build_profit_bars(db, finance_id, gran, start, end)

    if not bars:
        zeros = ConsultingCardTotals(
            profit=0,
            vehicle_bought_count=0,
            vehicle_bought_amount=0,
            vehicle_sold_count=0,
            vehicle_sold_amount=0,
            total_expenses=0,
            vehicle_expense=0,
            brokerage=0
        )
        return ConsultingSummaryPayload(
            gran=gran, bars=[], selected_bucket="", card_totals=zeros
        )

    # Determine date range
    if start and end:
        range_start, range_end = start, end
        sel_bucket = ""
    else:
        sel_bucket = bucket or bars[-1].bucket
        range_start, range_end = bucket_range(sel_bucket, gran)

    # Calculate card totals
    card_totals = calculate_card_totals(db, finance_id, range_start, range_end)

    return ConsultingSummaryPayload(
        gran=gran,
        bars=bars,
        selected_bucket=sel_bucket,
        card_totals=card_totals
    )


@router.get("/metric")
async def consulting_trends_metric(
    finance_id: int = Query(...),
    metric: str = Query(..., pattern="^(profit|vehicle_bought|vehicle_sold|vehicle_bought_amount|vehicle_sold_amount|expenses|vehicle_expense|brokerage)$"),
    gran: str = Query("month", pattern="^(day|week|month)$"),
    bucket: Optional[str] = Query(None),
    rows_limit: int = Query(50, le=1000),
    start: Optional[date] = Query(None),
    end: Optional[date] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Get detailed rows for a specific metric.
    - profit: List sold vehicles with profit details
    - vehicle_bought: List bought vehicles by bought_date (count)
    - vehicle_sold: List sold vehicles by sold_date (count)
    - vehicle_bought_amount: Bought vehicles by amount
    - vehicle_sold_amount: Sold vehicles by amount
    - expenses: List expenses by expense_date
    - brokerage: List broker commissions
    """
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    logger.info(
        "CONSULTING TRENDS: metric request finance_id=%s metric=%s gran=%s bucket=%s",
        finance_id, metric, gran, bucket
    )

    # Build appropriate bars
    if metric == "profit":
        bars = build_profit_bars(db, finance_id, gran, start, end)
    elif metric == "vehicle_bought":
        bars = build_vehicle_bought_bars(db, finance_id, gran, start, end)
    elif metric == "vehicle_sold":
        bars = build_vehicle_sold_bars(db, finance_id, gran, start, end)
    elif metric == "expenses":
        bars = build_expense_bars(db, finance_id, gran, start, end)
    elif metric == "vehicle_expense":
        bars = build_vehicle_expense_bars(db, finance_id, gran, start, end)
    elif metric == "brokerage":
        bars = build_brokerage_bars(db, finance_id, gran, start, end)
    elif metric == "vehicle_sold_amount":
        bars = build_vehicle_sold_amount_bars(db, finance_id, gran, start, end)
    elif metric == "vehicle_bought_amount":
        bars = build_vehicle_bought_amount_bars(db, finance_id, gran, start, end)
    else:
        bars = []

    if not bars:
        return {
            "metric": metric,
            "gran": gran,
            "bars": [],
            "selected_bucket": "",
            "rows": []
        }

    # Determine date range
    if start and end:
        range_start, range_end = start, end
        sel_bucket = ""
    else:
        sel_bucket = bucket or bars[-1].bucket
        range_start, range_end = bucket_range(sel_bucket, gran)

    rows = []

    if metric == "profit" or metric == "vehicle_sold":
        # Get sold vehicles by sold_date in range
        vehicles = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.between(range_start, range_end),
                ConsultingVehicle.sold_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.sold_date))
            .limit(rows_limit)
        ).scalars().all()

        for v in vehicles:
            # Get expenses for this vehicle within the date range
            vehicle_expenses = db.execute(
                select(func.coalesce(func.sum(VehicleExpense.amount), 0))
                .where(
                    VehicleExpense.vehicle_id == v.id,
                    VehicleExpense.expense_date.between(range_start, range_end)
                )
            ).scalar() or 0

            # Get broker commission for this vehicle
            broker_commission = db.execute(
                select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
                .where(ConsultingBrokerCommission.vehicle_id == v.id)
            ).scalar() or 0

            gross_profit = float(v.sold_price or 0) - float(v.buy_price or 0)
            net_profit = gross_profit - float(vehicle_expenses) - float(broker_commission)

            rows.append({
                "vehicle_id": v.id,
                "vehicle_num": v.vehicle_num,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "buy_price": float(v.buy_price or 0),
                "sold_price": float(v.sold_price or 0),
                "profit": float(net_profit),
                "bought_date": v.bought_date.isoformat() if v.bought_date else None,
                "sold_date": v.sold_date.isoformat() if v.sold_date else None,
                "total_expenses": float(vehicle_expenses),
                "broker_commission": float(broker_commission),
                "dealer_name": v.dealer_name
            })

    elif metric == "vehicle_bought":
        # Get bought vehicles by bought_date in range
        vehicles = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.bought_date.between(range_start, range_end),
                ConsultingVehicle.bought_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.bought_date))
            .limit(rows_limit)
        ).scalars().all()

        for v in vehicles:
            rows.append({
                "vehicle_id": v.id,
                "vehicle_num": v.vehicle_num,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "buy_price": float(v.buy_price or 0),
                "sold_price": float(v.sold_price or 0) if v.sold_price else None,
                "profit": None,
                "bought_date": v.bought_date.isoformat() if v.bought_date else None,
                "sold_date": v.sold_date.isoformat() if v.sold_date else None,
                "total_expenses": float(v.total_expenses or 0),
                "dealer_name": v.dealer_name
            })

    elif metric == "expenses":
        # Get ONLY consulting/business expenses (NOT vehicle expenses)
        consulting_expenses = db.execute(
            select(ConsultingExpense)
            .where(
                ConsultingExpense.finance_id == finance_id,
                ConsultingExpense.txn_date.between(range_start, range_end)
            )
            .order_by(desc(ConsultingExpense.txn_date))
            .limit(rows_limit)
        ).scalars().all()

        for exp in consulting_expenses:
            rows.append({
                "expense_id": exp.id,
                "vehicle_id": None,
                "vehicle_num": None,
                "expense_type": exp.expense_type,
                "amount": float(exp.expense or 0),
                "expense_date": exp.txn_date.isoformat() if exp.txn_date else None,
                "is_settled": True,
                "settled_date": exp.txn_date.isoformat() if exp.txn_date else None,
                "source": "consulting",
                "note": exp.note,
                "collector": exp.collector.value if exp.collector else None
            })

    elif metric == "vehicle_expense":
        # Get vehicle expenses by settled_date (is_settled=True) - same formula as yearly summary
        vehicle_expenses_list = db.execute(
            select(VehicleExpense, ConsultingVehicle)
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                VehicleExpense.settled_date.between(range_start, range_end)
            )
            .order_by(desc(VehicleExpense.settled_date))
            .limit(rows_limit)
        ).all()

        for expense, vehicle in vehicle_expenses_list:
            rows.append({
                "expense_id": expense.id,
                "vehicle_id": vehicle.id,
                "vehicle_num": vehicle.vehicle_num,
                "vehicle_name": vehicle.vehicle_name,
                "expense_type": expense.expense_type,
                "amount": float(expense.amount or 0),
                "expense_date": expense.expense_date.isoformat() if expense.expense_date else None,
                "settled_date": expense.settled_date.isoformat() if expense.settled_date else None,
                "is_settled": expense.is_settled,
                "workshop_name": expense.workshop_name,
                "note": expense.note,
                "source": "vehicle_expense"
            })

    elif metric == "brokerage":
        # Get broker commissions PAID in date range (based on paid_date)
        from models import ConsultingBroker, CommissionStatus
        brokerages = db.execute(
            select(ConsultingBrokerCommission, ConsultingVehicle, ConsultingBroker)
            .join(ConsultingVehicle, ConsultingVehicle.id == ConsultingBrokerCommission.vehicle_id)
            .join(ConsultingBroker, ConsultingBroker.id == ConsultingBrokerCommission.broker_id)
            .where(
                ConsultingBrokerCommission.finance_id == finance_id,
                ConsultingBrokerCommission.status == CommissionStatus.paid,
                ConsultingBrokerCommission.paid_date.is_not(None),
                func.DATE(ConsultingBrokerCommission.paid_date).between(range_start, range_end)
            )
            .order_by(desc(ConsultingBrokerCommission.paid_date))
            .limit(rows_limit)
        ).all()

        for commission, vehicle, broker in brokerages:
            rows.append({
                "brokerage_id": commission.id,
                "vehicle_id": vehicle.id,
                "vehicle_num": vehicle.vehicle_num,
                "vehicle_name": vehicle.vehicle_name,
                "broker_name": broker.broker_name,
                "commission_amount": float(commission.commission_amount or 0),
                "paid_amount": float(commission.paid_amount or 0),
                "paid_date": commission.paid_date.isoformat() if commission.paid_date else None,
                "sold_date": vehicle.sold_date.isoformat() if vehicle.sold_date else None,
                "sold_price": float(vehicle.sold_price or 0),
                "note": commission.note
            })

    elif metric == "vehicle_sold_amount":
        # Same rows as vehicle_sold, but bar chart shows amounts instead of counts
        vehicles = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.between(range_start, range_end),
                ConsultingVehicle.sold_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.sold_date))
            .limit(rows_limit)
        ).scalars().all()

        for v in vehicles:
            # Get expenses for this vehicle
            vehicle_expenses = db.execute(
                select(func.coalesce(func.sum(VehicleExpense.amount), 0))
                .where(
                    VehicleExpense.vehicle_id == v.id,
                    VehicleExpense.expense_date.between(range_start, range_end)
                )
            ).scalar() or 0

            # Get broker commission for this vehicle
            broker_commission = db.execute(
                select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
                .where(ConsultingBrokerCommission.vehicle_id == v.id)
            ).scalar() or 0

            gross_profit = float(v.sold_price or 0) - float(v.buy_price or 0)
            net_profit = gross_profit - float(vehicle_expenses) - float(broker_commission)

            rows.append({
                "vehicle_id": v.id,
                "vehicle_num": v.vehicle_num,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "buy_price": float(v.buy_price or 0),
                "sold_price": float(v.sold_price or 0),
                "profit": float(net_profit),
                "bought_date": v.bought_date.isoformat() if v.bought_date else None,
                "sold_date": v.sold_date.isoformat() if v.sold_date else None,
                "total_expenses": float(vehicle_expenses),
                "broker_commission": float(broker_commission),
                "dealer_name": v.dealer_name
            })

    elif metric == "vehicle_bought_amount":
        # Same rows as vehicle_bought, but bar chart shows amounts instead of counts
        vehicles = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.bought_date.between(range_start, range_end),
                ConsultingVehicle.bought_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.bought_date))
            .limit(rows_limit)
        ).scalars().all()

        for v in vehicles:
            rows.append({
                "vehicle_id": v.id,
                "vehicle_num": v.vehicle_num,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "buy_price": float(v.buy_price or 0),
                "sold_price": float(v.sold_price or 0) if v.sold_price else None,
                "profit": None,
                "bought_date": v.bought_date.isoformat() if v.bought_date else None,
                "sold_date": v.sold_date.isoformat() if v.sold_date else None,
                "total_expenses": float(v.total_expenses or 0),
                "dealer_name": v.dealer_name
            })

    return {
        "metric": metric,
        "gran": gran,
        "bars": [{"bucket": b.bucket, "value": b.value} for b in bars],
        "selected_bucket": sel_bucket,
        "rows": rows
    }
