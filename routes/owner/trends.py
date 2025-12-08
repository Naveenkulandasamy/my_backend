from __future__ import annotations

import re
import logging
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple, Union, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, func, desc, or_, case
from sqlalchemy.orm import Session

from database import get_db
from models import LedgerTxn as LT, RollupDaily as RD, Customer, Loan, ConsultingVehicle, ClosedLoan, Finance, Direction

router = APIRouter(prefix="/trends", tags=["Trends"])
logger = logging.getLogger("routes.owner.trends")

# ───────────────────────── metric mappings (deprecated, kept for reference) ─────────────────────────
# NOTE: We now calculate ALL metrics directly from ledger_txn instead of using rollup_daily
ROLL_COL = dict(
    profit    ="profit",
    interest  ="interest",
    dc        ="dc",
    loans     ="loans",
    principal ="principal",
    penalty   ="penalty",
    expense   ="expense",
    dues      ="due",
    new_customer ="new_cust",
    closed_customer ="closed_cust",
    vehicle_bought ="vehicle_bought",
    vehicle_sold ="vehicle_sold",
)

# For dues-bundling detection (matches ledger)
DUES_KEYS: Tuple[str, ...] = ("due", "pri", "principal", "int", "interest", "penalty")

# ───────────────────────── pydantic models ─────────────────────────
class Bar(BaseModel):
    bucket: str
    value: float

class CardTotals(BaseModel):
    interest: float
    dc: float
    loans: float
    principal: float
    penalty: float
    expense: float
    new_cust: int
    closed_cust: int
    vehicle_bought: int
    vehicle_sold: int
    dues: float
    profit: float

class SummaryPayload(BaseModel):
    gran: str
    bars: List[Bar]
    selected_bucket: str
    card_totals: CardTotals

class Row(BaseModel):
    txn_id: int
    txn_date: date
    customer: str | None
    hp_id: str | None
    amount: float
    source: str
    due: Optional[int] = None
    # string label so a compact bundle can show "1-20"
    due_text: Optional[str] = None
    # for expense rows (taken from LT.note)
    expense_type: Optional[str] = None
    # for loan rows
    loan_id: Optional[int] = None
    customer_id: Optional[int] = None
    txn_group: Optional[int] = None

# Bundle shape (used for interest + dues lists)
class DuesBundle(BaseModel):
    txn_group: int
    customer_id: int
    full_name: str | None
    hp_id: str | None
    collector: str | None
    txn_date: date                 # latest date inside the bundle
    due_range: str = ""
    dues: float = 0.0              # interest-only total (interest metric) OR principal+interest (dues metric)
    penalty: float = 0.0           # penalty separated for dues metric; stays 0 for interest metric
    source: str = "dues"           # "interest" or "dues"
    last_txn_id: int = 0
    rows: List[Row]                # compact: single total row with due_text like "1-20"

class MetricPayload(BaseModel):
    metric: str
    gran: str
    bars: List[Bar]
    selected_bucket: str
    rows: List[Union[Row, DuesBundle]]

# ───────────────────────── utils ─────────────────────────
def _enum_str(v) -> Optional[str]:
    if v is None:
        return None
    return str(getattr(v, "value", v))

def format_date_readable(d: date) -> str:
    """Format date as '9th Jul 25' instead of '2025-07-09'"""
    # Get the day with ordinal suffix
    day = d.day
    if 11 <= day <= 13:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')
    
    return f"{day}{suffix} {d.strftime('%b')} '{d.strftime('%y')}"

def filter_zero_bars(bars: List[Bar]) -> List[Bar]:
    """Filter out bars with zero values"""
    return [bar for bar in bars if bar.value != 0]

def dues_source_filter():
    """Return a SQLAlchemy filter that matches principal+interest+penalty ledger rows."""
    return or_(*[LT.source.ilike(f"%{k}%") for k in DUES_KEYS])

def bucket_range(bucket: str, gran: str) -> Tuple[date, date]:
    """
    Parse bucket string and return date range.
    Detects format automatically to handle granularity switches gracefully.
    """
    # Replace smart quotes with regular apostrophes for proper parsing
    original_bucket = bucket
    bucket = bucket.replace("'", "'").replace(""", "'").replace(""", "'")

    # 1. Try week format "W49-Dec'25" first (regardless of gran)
    if bucket.startswith("W") and "-" in bucket:
        try:
            w_part, m_part = bucket.split("-", 1)
            week_num = int(w_part[1:])
            year = 2000 + int(m_part[-2:])  # Get year from '25
            jan_1 = date(year, 1, 1)
            jan_1_weekday = jan_1.weekday()
            if jan_1_weekday <= 3:
                first_monday = jan_1 - timedelta(days=jan_1_weekday)
            else:
                first_monday = jan_1 + timedelta(days=(7 - jan_1_weekday))
            target_monday = first_monday + timedelta(weeks=week_num - 1)
            return target_monday, target_monday + timedelta(days=6)
        except (ValueError, IndexError):
            pass

    # 2. Try year-W format "2025-W50"
    if "-W" in bucket:
        try:
            year, week = map(int, bucket.split("-W"))
            mon = datetime.strptime(f"{year} {week} 1", "%G %V %u").date()
            return mon, mon + timedelta(days=6)
        except ValueError:
            pass

    # 3. Try day format "9th Jul '25"
    try:
        cleaned = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', bucket)
        d = datetime.strptime(cleaned, "%d %b '%y").date()
        return d, d
    except ValueError:
        pass

    # 4. Try ISO date format "2025-01-15"
    try:
        d = datetime.strptime(bucket, "%Y-%m-%d").date()
        return d, d
    except ValueError:
        pass
    
    # Handle month parsing with robust error handling
    try:
        first = datetime.strptime(bucket, "%b'%y").date().replace(day=1)
        nxt   = (first + timedelta(days=32)).replace(day=1)
        return first, nxt - timedelta(days=1)
    except ValueError as e:

        
        # Try alternative parsing approaches
        try:
            # Try without apostrophe
            first = datetime.strptime(bucket.replace("'", ""), "%b%y").date().replace(day=1)
            nxt = (first + timedelta(days=32)).replace(day=1)
            return first, nxt - timedelta(days=1)
        except ValueError:
            pass
        
        # Try other common formats
        try:
            # Try with dash
            first = datetime.strptime(bucket.replace("'", "-"), "%b-%y").date().replace(day=1)
            nxt = (first + timedelta(days=32)).replace(day=1)
            return first, nxt - timedelta(days=1)
        except ValueError:
            pass
        
        # Last resort: manual parsing
        try:
            parts = bucket.replace("'", "").strip()
            if len(parts) >= 5:  # e.g., "Sep24"
                month_str = parts[:3]
                year_str = parts[-2:]
                month_num = datetime.strptime(month_str, "%b").month
                year_num = 2000 + int(year_str)
                first = date(year_num, month_num, 1)
                nxt = (first + timedelta(days=32)).replace(day=1)
                return first, nxt - timedelta(days=1)
        except (ValueError, IndexError):
            pass
        
        # If all else fails, raise the original error with debug info
        raise ValueError(f"Cannot parse bucket '{original_bucket}' -> '{bucket}' with format %b'%y. Original error: {e}")

# ───────────────────────── bars builders ─────────────────────────
def build_bars_from_ledger(
    db: Session, fid: int, metric: str, gran: str,
    start: date | None, end: date | None
) -> List[Bar]:
    """Build bars directly from ledger_txn for ANY metric."""
    where = [LT.finance_id == fid]

    # Map metrics to their source patterns in ledger_txn
    source_patterns = {
        "interest": "%interest%",
        "principal": "%principal%",
        "penalty": "%penalty%",
        "dc": "dc",
        "loans": "loan",
    }

    # Add source filter based on metric
    if metric in source_patterns:
        where.append(LT.source.ilike(source_patterns[metric]))

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(LT.txn_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    if gran == "day":
        rows = db.execute(
            select(
                LT.txn_date,
                func.coalesce(func.sum(LT.amount), 0),
                func.count(LT.txn_id)
            )
            .where(*where)
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Filter out days with zero values and reverse to get chronological order
        all_rows = [(d, v) for d, v, count in rows if v != 0]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    if gran == "week":
        rows = db.execute(
            select(
                LT.week_year,
                func.coalesce(func.sum(LT.amount), 0),
                func.count(LT.txn_id)
            )
            .where(*where)
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        )
        bars = []
        for week_year, value, count in rows:
            if week_year and value != 0:  # Only include weeks with non-zero values
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # Month bars
    rows = db.execute(
        select(
            func.DATE_FORMAT(LT.txn_date, "%Y-%m"),
            func.coalesce(func.sum(LT.amount), 0)
        )
        .where(*where)
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    )
    bars = []
    for ym, v in rows:
        if v != 0:  # Only include months with non-zero values
            lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
            bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_profit_from_ledger(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build profit bars from ledger_txn (interest + dc + penalty - expense)."""
    where = [LT.finance_id == fid]

    if start and end:
        where.append(LT.txn_date.between(start, end))
    elif gran == "day":
        pass  # No date restriction - we'll limit after grouping

    # Use CASE to handle direction: IN = positive, OUT = negative
    interest_amount_case = case(
        (LT.direction == Direction.IN, LT.amount),
        (LT.direction == Direction.OUT, -LT.amount),
        else_=LT.amount
    )

    if gran == "day":
        # Get interest by day (considering direction for deposit interest paid/received)
        interest_rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(interest_amount_case), 0))
            .where(*where, LT.source.ilike("%interest%"))
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)
        ).all()

        # Get DC by day
        dc_rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, LT.source.ilike("%dc%"))
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)
        ).all()

        # Get penalty by day
        penalty_rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, LT.source.ilike("%penalty%"))
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)
        ).all()

        # Get expense by day
        expense_where = [*where, LT.source == "expense"] if hasattr(LT, "type") else [*where, LT.source == "expense"]
        expense_rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(LT.amount), 0))
            .where(*expense_where)
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)
        ).all()

        # Combine into profit (interest + dc + penalty - expense)
        date_interest = {d: v for d, v in interest_rows}
        date_dc = {d: v for d, v in dc_rows}
        date_penalty = {d: v for d, v in penalty_rows}
        date_expense = {d: v for d, v in expense_rows}
        all_dates = sorted(set(date_interest.keys()) | set(date_dc.keys()) | set(date_penalty.keys()) | set(date_expense.keys()), reverse=True)[:90]
        all_dates.reverse()

        bars = []
        for d in all_dates:
            profit = date_interest.get(d, 0) + date_dc.get(d, 0) + date_penalty.get(d, 0) - date_expense.get(d, 0)
            if profit != 0:
                bars.append(Bar(bucket=format_date_readable(d), value=float(profit)))
        return filter_zero_bars(bars)

    if gran == "week":
        # Get interest by week (considering direction for deposit interest paid/received)
        interest_rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(interest_amount_case), 0))
            .where(*where, LT.source.ilike("%interest%"))
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        ).all()

        # Get DC by week
        dc_rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, LT.source.ilike("%dc%"))
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        ).all()

        # Get penalty by week
        penalty_rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, LT.source.ilike("%penalty%"))
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        ).all()

        # Get expense by week
        expense_where = [*where, LT.source == "expense"] if hasattr(LT, "type") else [*where, LT.source == "expense"]
        expense_rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(LT.amount), 0))
            .where(*expense_where)
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        ).all()

        # Combine into profit (interest + dc + penalty - expense)
        week_interest = {w: v for w, v in interest_rows}
        week_dc = {w: v for w, v in dc_rows}
        week_penalty = {w: v for w, v in penalty_rows}
        week_expense = {w: v for w, v in expense_rows}
        all_weeks = sorted(set(week_interest.keys()) | set(week_dc.keys()) | set(week_penalty.keys()) | set(week_expense.keys()))

        bars = []
        for week_year in all_weeks:
            if week_year:
                profit = week_interest.get(week_year, 0) + week_dc.get(week_year, 0) + week_penalty.get(week_year, 0) - week_expense.get(week_year, 0)
                if profit != 0:
                    year = week_year // 100
                    week = week_year % 100
                    jan_1 = date(year, 1, 1)
                    first_week_date = jan_1 + timedelta(weeks=week-1)
                    month_name = first_week_date.strftime("%b")
                    year_short = str(year)[2:]
                    label = f"W{week}-{month_name}'{year_short}"
                    bars.append(Bar(bucket=label, value=float(profit)))
        return filter_zero_bars(bars)

    # Month bars (considering direction for deposit interest paid/received)
    interest_rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(interest_amount_case), 0))
        .where(*where, LT.source.ilike("%interest%"))
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    ).all()

    dc_rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(LT.amount), 0))
        .where(*where, LT.source.ilike("%dc%"))
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    ).all()

    penalty_rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(LT.amount), 0))
        .where(*where, LT.source.ilike("%penalty%"))
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    ).all()

    expense_where = [*where, LT.source == "expense"] if hasattr(LT, "type") else [*where, LT.source == "expense"]
    expense_rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(LT.amount), 0))
        .where(*expense_where)
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    ).all()

    # Combine into profit (interest + dc + penalty - expense)
    month_interest = {m: v for m, v in interest_rows}
    month_dc = {m: v for m, v in dc_rows}
    month_penalty = {m: v for m, v in penalty_rows}
    month_expense = {m: v for m, v in expense_rows}
    all_months = sorted(set(month_interest.keys()) | set(month_dc.keys()) | set(month_penalty.keys()) | set(month_expense.keys()))

    bars = []
    for ym in all_months:
        profit = month_interest.get(ym, 0) + month_dc.get(ym, 0) + month_penalty.get(ym, 0) - month_expense.get(ym, 0)
        if profit != 0:
            lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
            bars.append(Bar(bucket=lbl, value=float(profit)))
    return filter_zero_bars(bars)

def build_bars_dues_from_ledger(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Build dues bars from ledger_txn (principal + interest + penalty)."""
    where = [LT.finance_id == fid]

    if start and end:
        where.append(LT.txn_date.between(start, end))
    elif gran == "day":
        pass  # No explicit date restriction; limit later

    dues_filter = dues_source_filter()

    if gran == "day":
        rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, dues_filter)
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)
        ).all()
        all_rows = [(d, v) for d, v in rows if v != 0]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    if gran == "week":
        rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(LT.amount), 0))
            .where(*where, dues_filter)
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        )
        bars: List[Bar] = []
        for week_year, value in rows:
            if week_year and value != 0:
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # Month bars
    rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(LT.amount), 0))
        .where(*where, dues_filter)
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        if v != 0:
            lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
            bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_expense_from_ledger(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Bars for expense built directly from ledger_txn to avoid rollup staleness."""
    today = date.today()
    where = [LT.finance_id == fid]
    # strict expense filter
    if hasattr(LT, "type"):
        where.append(LT.type == "expense")
    else:
        where.append(LT.source == "expense")

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(LT.txn_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    # day bars
    if gran == "day":
        rows = db.execute(
            select(LT.txn_date, func.coalesce(func.sum(LT.amount), 0), func.count(LT.txn_id))
            .where(*where)
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Filter out days with zero values and reverse to get chronological order
        all_rows = [(d, v) for d, v, count in rows if v != 0]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    # week bars using week_year field
    if gran == "week":
        rows = db.execute(
            select(LT.week_year, func.coalesce(func.sum(LT.amount), 0), func.count(LT.txn_id))
            .where(*where)
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        )
        bars = []
        for week_year, value, count in rows:
            if week_year and value != 0:  # Only include weeks with non-zero values
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # month bars
    rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.coalesce(func.sum(LT.amount), 0))
        .where(*where)
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
        bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_new_customer_from_ledger(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Bars for new_customer built by counting new LOAN transactions."""
    today = date.today()
    where = [LT.finance_id == fid, LT.source.ilike("loan")]

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(LT.txn_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    # day bars
    if gran == "day":
        rows = db.execute(
            select(LT.txn_date, func.count(func.distinct(LT.customer_id)).label("customer_count"))
            .where(*where)
            .group_by(LT.txn_date)
            .order_by(LT.txn_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Reverse to get chronological order
        all_rows = [(d, v) for d, v in rows]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    # week bars
    if gran == "week":
        rows = db.execute(
            select(LT.week_year, func.count(func.distinct(LT.customer_id)).label("customer_count"))
            .where(*where)
            .group_by(LT.week_year)
            .order_by(LT.week_year)
        )
        bars = []
        for week_year, value in rows:
            if week_year:
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # month bars
    rows = db.execute(
        select(func.DATE_FORMAT(LT.txn_date, "%Y-%m"), func.count(func.distinct(LT.customer_id)).label("customer_count"))
        .where(*where)
        .group_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(LT.txn_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
        bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_closed_customer_from_closed_loans(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Bars for closed_customer built from closed_loans table using closed_date field."""
    today = date.today()
    where = [ClosedLoan.finance_id == fid, ClosedLoan.closed_date.is_not(None)]

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(ClosedLoan.closed_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    # day bars
    if gran == "day":
        rows = db.execute(
            select(ClosedLoan.closed_date, func.count().label("customer_count"))
            .where(*where)
            .group_by(ClosedLoan.closed_date)
            .order_by(ClosedLoan.closed_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Reverse to get chronological order
        all_rows = [(d, v) for d, v in rows]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    # week bars - use YEARWEEK function since ClosedLoan doesn't have week_year field
    if gran == "week":
        rows = db.execute(
            select(func.YEARWEEK(ClosedLoan.closed_date, 3), func.count().label("customer_count"))
            .where(*where)
            .group_by(func.YEARWEEK(ClosedLoan.closed_date, 3))
            .order_by(func.YEARWEEK(ClosedLoan.closed_date, 3))
        )
        bars = []
        for week_year, value in rows:
            if week_year:
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # month bars
    rows = db.execute(
        select(func.DATE_FORMAT(ClosedLoan.closed_date, "%Y-%m"), func.count().label("customer_count"))
        .where(*where)
        .group_by(func.DATE_FORMAT(ClosedLoan.closed_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ClosedLoan.closed_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
        bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_vehicle_bought_from_consulting(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Bars for vehicle_bought built by counting vehicles from bought_date."""
    today = date.today()
    where = [ConsultingVehicle.finance_id == fid, ConsultingVehicle.bought_date.is_not(None)]

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(ConsultingVehicle.bought_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    if gran == "day":
        rows = db.execute(
            select(ConsultingVehicle.bought_date, func.count().label("vehicle_count"))
            .where(*where)
            .group_by(ConsultingVehicle.bought_date)
            .order_by(ConsultingVehicle.bought_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Reverse to get chronological order
        all_rows = [(d, v) for d, v in rows]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    # week bars - use YEARWEEK function directly since ConsultingVehicle doesn't have week_year field
    if gran == "week":
        rows = db.execute(
            select(func.YEARWEEK(ConsultingVehicle.bought_date, 3), func.count().label("vehicle_count"))
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.bought_date, 3))
        )
        bars = []
        for week_year, value in rows:
            if week_year:
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # month bars
    rows = db.execute(
        select(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"), func.count().label("vehicle_count"))
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.bought_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
        bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

def build_bars_vehicle_sold_from_consulting(
    db: Session, fid: int, gran: str, start: date | None, end: date | None
) -> List[Bar]:
    """Bars for vehicle_sold built by counting vehicles from sold_date."""
    today = date.today()
    where = [ConsultingVehicle.finance_id == fid, ConsultingVehicle.sold_date.is_not(None)]

    # For months and weeks, show ALL historical data unless explicit start/end provided
    if start and end:
        where.append(ConsultingVehicle.sold_date.between(start, end))
    elif gran == "day":
        # For days, get last 90 available days with data (not necessarily consecutive)
        pass  # No date restriction - we'll limit after grouping

    # day bars
    if gran == "day":
        rows = db.execute(
            select(ConsultingVehicle.sold_date, func.count().label("vehicle_count"))
            .where(*where)
            .group_by(ConsultingVehicle.sold_date)
            .order_by(ConsultingVehicle.sold_date.desc())
            .limit(90)  # Get last 90 available days with data
        )
        # Reverse to get chronological order
        all_rows = [(d, v) for d, v in rows]
        all_rows.reverse()
        bars = [Bar(bucket=format_date_readable(d), value=float(v or 0)) for d, v in all_rows]
        return filter_zero_bars(bars)

    # week bars - use YEARWEEK function directly since ConsultingVehicle doesn't have week_year field
    if gran == "week":
        rows = db.execute(
            select(func.YEARWEEK(ConsultingVehicle.sold_date, 3), func.count().label("vehicle_count"))
            .where(*where)
            .group_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
            .order_by(func.YEARWEEK(ConsultingVehicle.sold_date, 3))
        )
        bars = []
        for week_year, value in rows:
            if week_year:
                year = week_year // 100
                week = week_year % 100
                jan_1 = date(year, 1, 1)
                first_week_date = jan_1 + timedelta(weeks=week-1)
                month_name = first_week_date.strftime("%b")
                year_short = str(year)[2:]
                label = f"W{week}-{month_name}'{year_short}"
                bars.append(Bar(bucket=label, value=float(value or 0)))
        return filter_zero_bars(bars)

    # month bars
    rows = db.execute(
        select(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"), func.count().label("vehicle_count"))
        .where(*where)
        .group_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
        .order_by(func.DATE_FORMAT(ConsultingVehicle.sold_date, "%Y-%m"))
    )
    bars: List[Bar] = []
    for ym, v in rows:
        lbl = datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b'%y")
        bars.append(Bar(bucket=lbl, value=float(v or 0)))
    return filter_zero_bars(bars)

# ───────────────────────── bundlers (COMPACT) ─────────────────────────
def _bundle_interest_only_compact(rows_iter: List[Tuple[LT, str, int]]) -> List[DuesBundle]:
    acc: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for lt, fn, hp in rows_iter:
        key = (lt.txn_group, lt.customer_id)
        b = acc.setdefault(
            key,
            {
                "txn_group": lt.txn_group,
                "customer_id": lt.customer_id,
                "full_name": fn,
                "hp_id": hp,
                "collector": _enum_str(lt.collector),
                "txn_date": lt.txn_date,
                "dues": 0.0,
                "last_txn_id": lt.txn_id or 0,
                "_due_set": set(),
            },
        )
        if lt.txn_date and lt.txn_date > b["txn_date"]:
            b["txn_date"] = lt.txn_date
        if lt.txn_id and lt.txn_id > b["last_txn_id"]:
            b["last_txn_id"] = lt.txn_id
        b["dues"] += float(lt.amount or 0)
        if lt.due is not None:
            b["_due_set"].add(lt.due)

    out: List[DuesBundle] = []
    for (_g, _c), raw in acc.items():
        due_nums = sorted(raw.pop("_due_set"))
        due_range = "" if not due_nums else (f"{due_nums[0]}" if len(due_nums) == 1 else f"{due_nums[0]}-{due_nums[-1]}")
        total_line = Row(
            txn_id=raw["last_txn_id"],
            txn_date=raw["txn_date"],
            customer=None,
            hp_id=None,
            amount=raw["dues"],
            source="interest",
            due=None,
            due_text=due_range,
            expense_type=None,
            loan_id=None,
            customer_id=raw["customer_id"],
            txn_group=raw["txn_group"],
        )
        out.append(
            DuesBundle(
                txn_group=raw["txn_group"],
                customer_id=raw["customer_id"],
                full_name=raw["full_name"],
                hp_id=raw["hp_id"],
                collector=raw["collector"],
                txn_date=raw["txn_date"],
                due_range=due_range,
                dues=raw["dues"],
                penalty=0.0,
                source="interest",
                last_txn_id=raw["last_txn_id"],
                rows=[total_line],
            )
        )
    out.sort(key=lambda b: (b.txn_date, b.last_txn_id), reverse=True)
    return out

def _bundle_dues_family_compact(rows_iter: List[Tuple[LT, str, int]]) -> List[DuesBundle]:
    acc: Dict[Tuple[int,int], Dict[str, Any]] = {}
    for lt, fn, hp in rows_iter:
        key = (lt.txn_group, lt.customer_id)
        b = acc.setdefault(
            key,
            {
                "txn_group": lt.txn_group,
                "customer_id": lt.customer_id,
                "full_name": fn,
                "hp_id": hp,
                "collector": _enum_str(lt.collector),
                "txn_date": lt.txn_date,
                "dues": 0.0,
                "penalty": 0.0,
                "last_txn_id": lt.txn_id or 0,
                "_due_set": set(),
            },
        )
        if lt.txn_date and lt.txn_date > b["txn_date"]:
            b["txn_date"] = lt.txn_date
        if lt.txn_id and lt.txn_id > b["last_txn_id"]:
            b["last_txn_id"] = lt.txn_id

        amt = float(lt.amount or 0)
        src = (lt.source or "").lower()
        if "penalty" in src:
            b["penalty"] += amt
        else:
            b["dues"] += amt

        if lt.due is not None:
            b["_due_set"].add(lt.due)

    out: List[DuesBundle] = []
    for (_g, _c), raw in acc.items():
        due_nums = sorted(raw.pop("_due_set"))
        due_range = "" if not due_nums else (f"{due_nums[0]}" if len(due_nums) == 1 else f"{due_nums[0]}-{due_nums[-1]}")
        total_line = Row(
            txn_id=raw["last_txn_id"],
            txn_date=raw["txn_date"],
            customer=None,
            hp_id=None,
            amount=raw["dues"],
            source="dues",
            due=None,
            due_text=due_range,
            expense_type=None,
            loan_id=None,
            customer_id=raw["customer_id"],
            txn_group=raw["txn_group"],
        )
        out.append(
            DuesBundle(
                txn_group=raw["txn_group"],
                customer_id=raw["customer_id"],
                full_name=raw["full_name"],
                hp_id=raw["hp_id"],
                collector=raw["collector"],
                txn_date=raw["txn_date"],
                due_range=due_range,
                dues=raw["dues"],
                penalty=raw.get("penalty", 0.0),
                source="dues",
                last_txn_id=raw["last_txn_id"],
                rows=[total_line],
            )
        )
    out.sort(key=lambda b: (b.txn_date, b.last_txn_id), reverse=True)
    return out

# ───────────────────────── core ─────────────────────────
def _metric_core(
    finance_id: int, metric: str, gran: str, bucket: str | None,
    rows_limit: int, start: date | None, end: date | None, db: Session
) -> MetricPayload:

    # bars: use ledger_txn for ALL metrics (single source of truth)
    if metric == "expense":
        bars = build_bars_expense_from_ledger(db, finance_id, gran, start, end)
    elif metric == "profit":
        bars = build_bars_profit_from_ledger(db, finance_id, gran, start, end)
    elif metric == "dues":
        bars = build_bars_dues_from_ledger(db, finance_id, gran, start, end)
    elif metric == "new_customer":
        bars = build_bars_new_customer_from_ledger(db, finance_id, gran, start, end)
    elif metric == "closed_customer":
        bars = build_bars_closed_customer_from_closed_loans(db, finance_id, gran, start, end)
    elif metric == "vehicle_bought":
        bars = build_bars_vehicle_bought_from_consulting(db, finance_id, gran, start, end)
    elif metric == "vehicle_sold":
        bars = build_bars_vehicle_sold_from_consulting(db, finance_id, gran, start, end)
    else:
        # Use ledger_txn for interest, principal, penalty, dc, loans, dues
        bars = build_bars_from_ledger(db, finance_id, metric, gran, start, end)

    if not bars:
        return MetricPayload(metric=metric, gran=gran, bars=[], selected_bucket="", rows=[])

    if start and end:
        range_start, range_end = start, end
        sel_bucket = ""
    else:
        sel_bucket = bucket or bars[-1].bucket
        range_start, range_end = bucket_range(sel_bucket, gran)

    # OUTER JOIN so expense rows without a customer aren't dropped
    # Special handling for loan-related metrics to get loan_id
    if metric in ["loans", "dc", "penalty", "new_customer", "closed_customer"]:
        base = (
            select(LT, Customer.full_name, Customer.hp_id, Loan.loan_id)
            .outerjoin(Customer, Customer.customer_id == LT.customer_id)
            .outerjoin(Loan, Loan.customer_id == LT.customer_id)
            .where(
                LT.finance_id == finance_id,
                LT.txn_date.between(range_start, range_end),
            )
            .order_by(desc(LT.txn_date), desc(LT.txn_id))
        )
    else:
        base = (
            select(LT, Customer.full_name, Customer.hp_id)
            .outerjoin(Customer, Customer.customer_id == LT.customer_id)
            .where(
                LT.finance_id == finance_id,
                LT.txn_date.between(range_start, range_end),
            )
            .order_by(desc(LT.txn_date), desc(LT.txn_id))
        )

    # clubbed interest (only interest rows)
    if metric == "interest":
        interest_stmt = base.where(LT.source.ilike("%interest%"))
        slice_rows = db.execute(interest_stmt.limit(rows_limit * 20)).all()
        bundles = _bundle_interest_only_compact(slice_rows)[:rows_limit]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=bundles)

    # clubbed dues (principal+interest (+ penalty separated)), compact
    if metric == "dues":
        dues_stmt = base.where(dues_source_filter())
        slice_rows = db.execute(dues_stmt.limit(rows_limit * 20)).all()
        bundles = _bundle_dues_family_compact(slice_rows)[:rows_limit]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=bundles)

    # EXPENSE: strict filter + include expense_type from LT.note
    if metric == "expense":
        stmt = base
        if hasattr(LT, "type"):
            stmt = stmt.where(LT.type == "expense")
        else:
            stmt = stmt.where(LT.source == "expense")
        rows_out = [
            Row(
                txn_id=lt.txn_id,
                txn_date=lt.txn_date,
                customer=fn,
                hp_id=hp,
                amount=float(lt.amount or 0),
                source=lt.source or "",
                due=lt.due,
                due_text=None,
                expense_type=lt.note,   # <<< added
                loan_id=None,
                customer_id=lt.customer_id,
                txn_group=lt.txn_group,
            )
            for lt, fn, hp in db.execute(stmt.limit(rows_limit))
        ]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=rows_out)

    # NEW_CUSTOMER: Show new loans from ledger_txn (source='loan')
    if metric == "new_customer":
        stmt = base.where(LT.source.ilike("loan"))
        rows_out = [
            Row(
                txn_id=lt.txn_id,
                txn_date=lt.txn_date,
                customer=fn,
                hp_id=hp,
                amount=float(lt.amount or 0),
                source=lt.source or "",
                due=lt.due,
                due_text=str(lt.due) if lt.due is not None else None,
                expense_type=None,
                loan_id=loan_id,
                customer_id=lt.customer_id,
                txn_group=lt.txn_group,
            )
            for lt, fn, hp, loan_id in db.execute(stmt.limit(rows_limit))
        ]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=rows_out)

    # CLOSED_CUSTOMER: Get loan details from closed_loans table
    if metric == "closed_customer":
        closed_loans_data = db.execute(
            select(ClosedLoan, Loan.loan_amount, Customer.full_name, Customer.hp_id)
            .join(Loan, Loan.loan_id == ClosedLoan.loan_id)
            .join(Customer, Customer.customer_id == ClosedLoan.customer_id)
            .where(
                ClosedLoan.finance_id == finance_id,
                ClosedLoan.closed_date.between(range_start, range_end),
                ClosedLoan.closed_date.is_not(None)
            )
            .order_by(desc(ClosedLoan.closed_date))
            .limit(rows_limit)
        ).all()

        loan_rows = [
            Row(
                txn_id=0,  # No txn_id for closed loans
                txn_date=closed_loan.closed_date,
                customer=fn,
                hp_id=hp,
                amount=float(loan_amount or 0),
                source="loan",
                due=None,
                due_text=None,
                expense_type=None,
                loan_id=closed_loan.loan_id,
                customer_id=closed_loan.customer_id,
                txn_group=None,
            )
            for closed_loan, loan_amount, fn, hp in closed_loans_data
        ]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=loan_rows)

    # VEHICLE_BOUGHT: Get vehicle details from ConsultingVehicle table
    if metric == "vehicle_bought":
        vehicle_data = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.bought_date.between(range_start, range_end),
                ConsultingVehicle.bought_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.bought_date))
            .limit(rows_limit)
        ).all()
        
        vehicle_rows = [
            Row(
                txn_id=0,  # No transaction ID for vehicles
                txn_date=vehicle[0].bought_date,
                customer=f"{vehicle[0].vehicle_num} - {vehicle[0].vehicle_model}",
                hp_id=None,
                amount=float(vehicle[0].buy_price or 0),
                source="vehicle_bought",
                due=None,
                due_text=None,
                expense_type=None,
                loan_id=None,
                customer_id=vehicle[0].id,  # Using vehicle ID as identifier
                txn_group=None,
            )
            for vehicle in vehicle_data
        ]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=vehicle_rows)

    # VEHICLE_SOLD: Get vehicle details from ConsultingVehicle table
    if metric == "vehicle_sold":
        vehicle_data = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.between(range_start, range_end),
                ConsultingVehicle.sold_date.is_not(None)
            )
            .order_by(desc(ConsultingVehicle.sold_date))
            .limit(rows_limit)
        ).all()
        
        vehicle_rows = [
            Row(
                txn_id=0,  # No transaction ID for vehicles
                txn_date=vehicle[0].sold_date,
                customer=f"{vehicle[0].vehicle_num} - {vehicle[0].vehicle_model}",
                hp_id=None,
                amount=float(vehicle[0].sold_price or 0),
                source="vehicle_sold",
                due=None,
                due_text=None,
                expense_type=None,
                loan_id=None,
                customer_id=vehicle[0].id,  # Using vehicle ID as identifier
                txn_group=None,
            )
            for vehicle in vehicle_data
        ]
        return MetricPayload(metric=metric, gran=gran, bars=bars,
                             selected_bucket=sel_bucket, rows=vehicle_rows)

    # flat, filtered rows for remaining metrics
    like_map = {
        "loans": "loan",
        "principal": "%principal%",
        "penalty": "%penalty%",
        "dc": "dc",
    }
    pattern = like_map.get(metric, f"%{metric}%")
    stmt = base.where(LT.source.ilike(pattern))

    if metric in ["loans", "dc", "penalty"]:
        rows_out = [
            Row(
                txn_id=lt.txn_id,
                txn_date=lt.txn_date,
                customer=fn,
                hp_id=hp,
                amount=float(lt.amount or 0),
                source=lt.source or "",
                due=lt.due,
                due_text=str(lt.due) if lt.due is not None else None,
                expense_type=None,
                loan_id=loan_id,
                customer_id=lt.customer_id,
                txn_group=lt.txn_group,
            )
            for lt, fn, hp, loan_id in db.execute(stmt.limit(rows_limit))
        ]
    else:
        rows_out = [
            Row(
                txn_id=lt.txn_id,
                txn_date=lt.txn_date,
                customer=fn,
                hp_id=hp,
                amount=float(lt.amount or 0),
                source=lt.source or "",
                due=lt.due,
                due_text=str(lt.due) if lt.due is not None else None,
                expense_type=None,
                loan_id=None,
                customer_id=lt.customer_id,
                txn_group=lt.txn_group,
            )
            for lt, fn, hp in db.execute(stmt.limit(rows_limit))
        ]

    return MetricPayload(metric=metric, gran=gran, bars=bars,
                         selected_bucket=sel_bucket, rows=rows_out)

# ───────────────────────── endpoints ─────────────────────────
@router.get("/summary", response_model=SummaryPayload)
async def trends_summary(
    finance_id: int = Query(...),
    gran       : str = Query("month", pattern="^(day|week|month)$"),
    bucket     : Optional[str] = Query(None),
    start      : Optional[date] = Query(None),
    end        : Optional[date] = Query(None),
    db         : Session = Depends(get_db),
):
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"
    logger.info(
        "TRENDS: summary request finance_id=%s finance_name=%s ",
        finance_id,
        finance_name
    )

    # Use ledger_txn for profit bars (single source of truth)
    bars = build_bars_profit_from_ledger(db, finance_id, gran, start, end)
    if not bars:
        zeros = {k: 0 for k in (
            "interest","dc","loans","principal","penalty",
            "expense","new_cust","closed_cust","vehicle_bought","vehicle_sold","dues","profit")}
        return SummaryPayload(gran=gran, bars=[], selected_bucket="",
                              card_totals=CardTotals(**zeros))

    if start and end:
        range_start, range_end = start, end
        sel_bucket = ""
    else:
        sel_bucket = bucket or bars[-1].bucket
        range_start, range_end = bucket_range(sel_bucket, gran)

    # Calculate card totals from ledger_txn (single source of truth)
    base_where = [LT.finance_id == finance_id, LT.txn_date.between(range_start, range_end)]

    # Interest - consider direction (IN = positive, OUT = negative for deposit interest paid)
    interest_amount_case = case(
        (LT.direction == Direction.IN, LT.amount),
        (LT.direction == Direction.OUT, -LT.amount),
        else_=LT.amount
    )
    interest_sum = db.execute(
        select(func.coalesce(func.sum(interest_amount_case), 0))
        .where(*base_where, LT.source.ilike("%interest%"))
    ).scalar() or 0

    # DC (new customers)
    dc_sum = db.execute(
        select(func.coalesce(func.sum(LT.amount), 0))
        .where(*base_where, LT.source.ilike("dc"))
    ).scalar() or 0

    new_cust_count = db.execute(
        select(func.count(func.distinct(LT.customer_id)))
        .where(*base_where, LT.source.ilike("loan"))
    ).scalar() or 0

    # Loans
    loans_sum = db.execute(
        select(func.coalesce(func.sum(LT.amount), 0))
        .where(*base_where, LT.source.ilike("loan"))
    ).scalar() or 0

    # Principal
    principal_sum = db.execute(
        select(func.coalesce(func.sum(LT.amount), 0))
        .where(*base_where, LT.source.ilike("%principal%"))
    ).scalar() or 0

    # Penalty
    penalty_sum = db.execute(
        select(func.coalesce(func.sum(LT.amount), 0))
        .where(*base_where, LT.source.ilike("%penalty%"))
    ).scalar() or 0

    # Expense
    expense_where = [*base_where, LT.source == "expense"] if hasattr(LT, "type") else [*base_where, LT.source == "expense"]
    expense_sum = db.execute(
        select(func.coalesce(func.sum(LT.amount), 0))
        .where(*expense_where)
    ).scalar() or 0

    # Closed customers (from closed_loans table)
    closed_cust_count = db.execute(
        select(func.count(ClosedLoan.id))
        .where(
            ClosedLoan.finance_id == finance_id,
            ClosedLoan.closed_date.between(range_start, range_end),
            ClosedLoan.closed_date.is_not(None)
        )
    ).scalar() or 0

    # Vehicles bought/sold
    vehicle_bought_count = db.execute(
        select(func.count(ConsultingVehicle.id))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.bought_date.between(range_start, range_end),
            ConsultingVehicle.bought_date.is_not(None)
        )
    ).scalar() or 0

    vehicle_sold_count = db.execute(
        select(func.count(ConsultingVehicle.id))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.sold_date.between(range_start, range_end),
            ConsultingVehicle.sold_date.is_not(None)
        )
    ).scalar() or 0

    # Dues (principal + interest)
    dues_sum = principal_sum + interest_sum + penalty_sum

    # Profit (interest + dc + penalty - expense)
    profit_sum = interest_sum + dc_sum + penalty_sum - expense_sum

    cards = CardTotals(
        interest=float(interest_sum),
        dc=float(dc_sum),
        loans=float(loans_sum),
        principal=float(principal_sum),
        penalty=float(penalty_sum),
        expense=float(expense_sum),
        new_cust=int(new_cust_count),
        closed_cust=int(closed_cust_count),
        vehicle_bought=int(vehicle_bought_count),
        vehicle_sold=int(vehicle_sold_count),
        dues=float(dues_sum),
        profit=float(profit_sum),
    )

   
    return SummaryPayload(gran=gran, bars=bars,
                          selected_bucket=sel_bucket, card_totals=cards)

@router.get("/metric")
async def trends_metric(
    finance_id: int = Query(...),
    metric     : str = Query(...,
        pattern="^(interest|dc|loans|principal|penalty|expense|dues|new_customer|closed_customer|vehicle_bought|vehicle_sold)$"),
    gran       : str = Query("month", pattern="^(day|week|month)$"),
    bucket     : Optional[str] = Query(None),
    rows_limit : int = Query(50, le=1000, description="Max 1000 rows per request"),
    start      : Optional[date] = Query(None),
    end        : Optional[date] = Query(None),
    db         : Session = Depends(get_db),
):
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"

    # Use the requested rows_limit (already validated to max 1000)
    # Note: Interest and dues queries fetch rows_limit * 20 from DB for bundling (max 20,000 rows)

    logger.info(
        "TRENDS: metric request finance_id=%s finance_name=%s metric=%s bucket=%s rows_limit=%s",
        finance_id,
        finance_name,
        metric,
        bucket,
        rows_limit,
    )

    try:
        result = _metric_core(finance_id, metric, gran, bucket,
                              rows_limit, start, end, db)
        # Convert to dict to avoid Pydantic validation issues
        return result.model_dump() if hasattr(result, 'model_dump') else result
    except Exception as e:
        logger.error("Error in trends_metric: %s", e, exc_info=True)
        raise
