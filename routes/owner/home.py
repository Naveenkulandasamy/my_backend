
import os
from datetime import date,timedelta
from calendar import monthrange
import logging
from typing import Dict, List
from fastapi.responses import JSONResponse
import boto3
from botocore.config import Config
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, case
from sqlalchemy.orm import Session

from database import get_db
from models import (
    RollupDaily,
    LedgerTxn,
    Loan,
    Customer,
    DueReminder,Finance,AutoConsultingDoc,
    ConsultingVehicle,
    ClosedLoan,
    Direction,
)

router = APIRouter(prefix="/home", tags=["Home"])
logger = logging.getLogger("routes.owner.home")



AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")
S3_BASE_PATH = "auto_consulting_docs"

VIEW_TTL = 900

# Force regional, virtual-hosted–style, SigV4
s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)


def _last_5_groups(db: Session, finance_id: int, sources: List[str]):
    grouped = (
        db.query(
            LedgerTxn.txn_group.label("grp"),
            func.max(LedgerTxn.txn_date).label("latest"),
        )
        .filter(
            LedgerTxn.finance_id == finance_id,
            LedgerTxn.source.in_(sources),
        )
        .group_by(LedgerTxn.txn_group)
        .order_by(func.max(LedgerTxn.txn_date).desc())
        .limit(5)
        .subquery()
    )
    return select(grouped.c.grp)


def _mtd_window(today: date) -> tuple[date, date, date, date]:

    curr_start = today.replace(day=1)
    curr_end = today

    # previous month period with same day cutoff
    last_month_end = today.replace(day=1) - timedelta(days=1)
    prev_year, prev_month = last_month_end.year, last_month_end.month
    prev_start = date(prev_year, prev_month, 1)
    prev_last_day = monthrange(prev_year, prev_month)[1]
    prev_end = date(prev_year, prev_month, min(today.day, prev_last_day))
    return curr_start, curr_end, prev_start, prev_end

def _as_float_dict(row) -> Dict[str, float]:
    return {k: float(v or 0) for k, v in row._asdict().items()}

def _pct_change(curr: float, prev: float):

    if prev == 0 and curr == 0:
        return 0.0
    if prev == 0:
        return 0.0  # For first month scenario, show 0% instead of 100%
    pct = ((curr - prev) / prev) * 100.0
    return round(pct, 1)


def _calculate_dashboard_from_ledger(db: Session, finance_id: int, start_date: date, end_date: date) -> Dict[str, float]:
    """
    Calculate dashboard metrics directly from ledger_txn table (FINANCE MODE ONLY).

    Metrics calculated from ledger:
    - interest, penalty, dc, expense: SUM from ledger by source
    - due: SUM of principal + interest from ledger
    - profit: interest + dc + penalty - expense
    - total_loan: SUM of loan disbursements
    - new_loan: COUNT of new loans (source='loan')

    Metrics from other tables:
    - closed_loan: COUNT from closed_loans table
    """

    base_where = [
        LedgerTxn.finance_id == finance_id,
        LedgerTxn.txn_date.between(start_date, end_date)
    ]

    # Interest - consider direction (IN = positive, OUT = negative for deposit interest paid)
    interest_amount_case = case(
        (LedgerTxn.direction == Direction.IN, LedgerTxn.amount),
        (LedgerTxn.direction == Direction.OUT, -LedgerTxn.amount),
        else_=LedgerTxn.amount
    )
    interest = db.execute(
        select(func.coalesce(func.sum(interest_amount_case), 0))
        .where(*base_where, LedgerTxn.source.ilike("%interest%"))
    ).scalar() or 0

    # Penalty
    penalty = db.execute(
        select(func.coalesce(func.sum(LedgerTxn.amount), 0))
        .where(*base_where, LedgerTxn.source.ilike("%penalty%"))
    ).scalar() or 0

    # DC
    dc = db.execute(
        select(func.coalesce(func.sum(LedgerTxn.amount), 0))
        .where(*base_where, LedgerTxn.source == "dc")
    ).scalar() or 0

    # Expense
    expense = db.execute(
        select(func.coalesce(func.sum(LedgerTxn.amount), 0))
        .where(*base_where, LedgerTxn.source == "expense")
    ).scalar() or 0

    # Total Loan (disbursements)
    total_loan = db.execute(
        select(func.coalesce(func.sum(LedgerTxn.amount), 0))
        .where(*base_where, LedgerTxn.source == "loan")
    ).scalar() or 0

    # New Loans count (count distinct txn_groups with source='loan')
    new_loan = db.execute(
        select(func.count(func.distinct(LedgerTxn.txn_group)))
        .where(*base_where, LedgerTxn.source == "loan")
    ).scalar() or 0

    # Closed Loans count - from closed_loans table
    closed_loan = db.execute(
        select(func.count(ClosedLoan.id))
        .where(
            ClosedLoan.finance_id == finance_id,
            ClosedLoan.closed_date.between(start_date, end_date)
        )
    ).scalar() or 0

    # Due (principal + interest from ledger)
    due = db.execute(
        select(func.coalesce(func.sum(LedgerTxn.amount), 0))
        .where(*base_where, LedgerTxn.source.in_(["principal", "interest"]))
    ).scalar() or 0

    # Calculated fields
    profit = float(interest) + float(dc) + float(penalty) - float(expense)

    return {
        "interest": float(interest),
        "penalty": float(penalty),
        "due": float(due),
        "expenditure": float(expense),
        "dc": float(dc),
        "profit": profit,
        "total_loan": float(total_loan),
        "closed_loan": float(closed_loan),
        "new_loan": float(new_loan),
    }



VALID_TYPES = {
            "loan_client": "Loan_client_dp",
            "loan_guarantor": "Loan_guarantor_dp",
            "loan_vehicle_data": "Loan_Rc_Books",
            "auto_consulting_vehicle": "auto_consulting_vehicles",
            "auto_consulting_exp_bills": "auto_consulting_expenses",
            "auto_consulting_docs": "auto_consulting_docs",
            "profile_pic": "profile_pics",  # Used for owner_pic
        }


@router.get("/show_all")
async def home_page(
    finance_id: int,
    db: Session = Depends(get_db),
):
    try:
        owner_data = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = owner_data.name if owner_data and owner_data.name else "Unknown"
        logger.info("HOME: dashboard request finance_id=%s finance_name=%s", finance_id, finance_name)
        today = date.today()
        curr_start, curr_end, prev_start, prev_end = _mtd_window(today)

        # Calculate dashboard metrics directly from ledger_txn (single source of truth)
        # Current month-to-date
        dashboard = _calculate_dashboard_from_ledger(db, finance_id, curr_start, curr_end)

        # Previous month-to-date (same day cutoff)
        dashboard_prev = _calculate_dashboard_from_ledger(db, finance_id, prev_start, prev_end)

        # Build comparison block for each field (Finance mode only - no vehicle fields)
        fields = [
            "interest",
            "penalty",
            "due",
            "expenditure",
            "dc",
            "profit",
            "total_loan",
            "closed_loan",
            "new_loan",
        ]
        mtd_comparison = {
            "periods": {
                "current": {"from": curr_start.isoformat(), "to": curr_end.isoformat()},
                "previous": {"from": prev_start.isoformat(), "to": prev_end.isoformat()},
            },
            "fields": {},
        }
        for f in fields:
            curr_val = dashboard.get(f, 0.0)
            prev_val = dashboard_prev.get(f, 0.0)
            mtd_comparison["fields"][f] = {
                "current": curr_val,
                "previous": prev_val,
                "delta": curr_val - prev_val,
                "pct_change": _pct_change(curr_val, prev_val),
            }


        dues_groups = _last_5_groups(db, finance_id, ["principal", "interest", "penalty"])
        dues_rows = (
            db.query(
                LedgerTxn.txn_group,
                LedgerTxn.customer_id,
                func.min(LedgerTxn.due).label("min_due"),
                func.max(LedgerTxn.due).label("max_due"),
                func.sum(LedgerTxn.amount).label("amount_paid"),
                func.max(LedgerTxn.txn_date).label("paid_date"),
            )
            .filter(
                LedgerTxn.finance_id == finance_id,            # ← ensure same finance
                LedgerTxn.txn_group.in_(dues_groups),
                LedgerTxn.customer_id.isnot(None),             # ← drop NULL customer_id
            )
            .group_by(LedgerTxn.txn_group, LedgerTxn.customer_id)
            .all()
        )

        cust_ids = {r.customer_id for r in dues_rows}           # now no None
        cust_map: Dict[int, Customer] = {
            c.customer_id: c
            for c in db.query(Customer).filter(Customer.customer_id.in_(cust_ids))
        }

        recent_dues = []
        for r in dues_rows:
            c = cust_map.get(r.customer_id)                     # ← safe lookup
            if not c:
                continue
            due_range = f"{r.min_due}" if r.min_due == r.max_due else f"{r.min_due}-{r.max_due}"
            recent_dues.append(
                {
                    "name": c.full_name,
                    "hp_id": c.hp_id,
                    "due_number": due_range,
                    "due_paid": float(r.amount_paid or 0),
                    "date": r.paid_date,
                    "customer_id":c.customer_id,
                    "txn_grp":r.txn_group
                }
            )

        loan_groups = _last_5_groups(db, finance_id, ["loan", "dc"])
        loan_rows = (
            db.query(
                LedgerTxn.txn_group,
                LedgerTxn.customer_id,
                func.max(Loan.loan_id).label("loan_id"),
                func.sum(case((LedgerTxn.source == "loan", LedgerTxn.amount), else_=0)).label("loan_amount"),
                func.sum(case((LedgerTxn.source == "dc",   LedgerTxn.amount), else_=0)).label("dc_amount"),
                func.max(LedgerTxn.txn_date).label("date"),
            )
            .filter(
                LedgerTxn.finance_id == finance_id,            # ← ensure same finance
                LedgerTxn.txn_group.in_(loan_groups),
                LedgerTxn.customer_id.isnot(None), 
                LedgerTxn.customer_id==Loan.customer_id            # ← drop NULL customer_id
            )
            .group_by(LedgerTxn.txn_group, LedgerTxn.customer_id)
            .all()
        )

        missing = {r.customer_id for r in loan_rows} - cust_map.keys()
        if missing:
            cust_map.update({
                c.customer_id: c
                for c in db.query(Customer).filter(Customer.customer_id.in_(missing))
            })

        recent_loans = []
        for r in loan_rows:
            c = cust_map.get(r.customer_id)                     # ← safe lookup
            if not c:
                continue
            recent_loans.append({
                "name": c.full_name,
                "hp_id": c.hp_id,
                "customer_id":c.customer_id,
                "loan_id":r.loan_id,
                "loan_amount": float(r.loan_amount or 0),
                "dc_amount": float(r.dc_amount or 0),
                "date": r.date,
            })


        # ── 4. TODAY’S REMINDERS (unchanged) ─────────────────────────────────
        rem_hp_ids = [
            row.hp_id
            for row in (
                db.query(DueReminder.hp_id)
                .filter(
                    DueReminder.finance_id == finance_id,
                    DueReminder.remind_date == today,
                )
                .group_by(DueReminder.hp_id)
                .all()
            )
        ]
        reminders = []
        
        if rem_hp_ids:
            for c in db.query(Customer).filter(
                Customer.finance_id == finance_id, Customer.hp_id.in_(rem_hp_ids)
            ):
                reminders.append({"hp_id": c.hp_id, "name": c.full_name})

        # ── 5. RECENT BOUGHT & SOLD VEHICLES (Consulting Mode) ────────────
        recent_bought = (
            db.query(ConsultingVehicle)
            .filter(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.status == "unsold",
            )
            .order_by(ConsultingVehicle.bought_date.desc())
            .limit(5)
            .all()
        )

        recent_sold = (
            db.query(ConsultingVehicle)
            .filter(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.status == "sold",
            )
            .order_by(ConsultingVehicle.sold_date.desc())
            .limit(5)
            .all()
        )

        recent_bought_vehicles = [
            {
                "vehicle_id": v.id,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "vehicle_num": v.vehicle_num,
                "bought_amount": int(v.buy_price or 0),
                "date": v.bought_date.isoformat() if v.bought_date else None,
            }
            for v in recent_bought
        ]

        recent_sold_vehicles = [
            {
                "vehicle_id": v.id,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "vehicle_num": v.vehicle_num,
                "sold_amount": int(v.sold_price or 0),
                "date": v.sold_date.isoformat() if v.sold_date else None,
            }
            for v in recent_sold
        ]

        # ── RESPONSE ────────────────────────────────────────────────────────



        def _extract_key(image_url: str | None) -> str | None:
            if not image_url:
                return None
            s = image_url.strip()
            if s.startswith("http://") or s.startswith("https://"):
                from urllib.parse import urlparse
                p = urlparse(s)
                return p.path.lstrip("/") or None
            return s or None

        def _presign_get(key: str | None) -> str | None:
            if not key:
                return None
            return s3_client.generate_presigned_url(
                "get_object",
                Params={"Bucket": S3_BUCKET, "Key": key},
                ExpiresIn=VIEW_TTL,
                HttpMethod="GET",
            )

        def _build_key_from_doc(doc: AutoConsultingDoc) -> str | None:
            raw = _extract_key(doc.image_url)
            if not raw:
                return None
            if "/" in raw:
                return raw
            folder = VALID_TYPES.get(doc.type, "profile_pics")
            return f"{folder}/{doc.type}/{raw}"

        def _presigned_list_for_doc_ids(ids: list[int]) -> list[str]:
            if not ids:
                return []
            docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
            by_id = {d.id: d for d in docs}
            out = []
            for i in ids:
                d = by_id.get(i)
                if not d:
                    continue
                key = _build_key_from_doc(d)
                url = _presign_get(key)
                if url:
                    out.append(url)
            return out



        owner_pic_ids = owner_data.owner_dp if owner_data else []
        owner_name_raw = owner_data.owner_name if owner_data else []
        
        # Extract owner name from structure like [{"Naveeen": 8667427956}]
        extracted_owner_name = None
        if owner_name_raw and isinstance(owner_name_raw, list) and len(owner_name_raw) > 0:
            if isinstance(owner_name_raw[0], dict):
                # Get the first key from the dictionary
                extracted_owner_name = list(owner_name_raw[0].keys())[0]
        
        owner_pic_urls = _presigned_list_for_doc_ids(owner_pic_ids)



        return {
            "dashboard": dashboard,
            "mtd_comparison": mtd_comparison,
            "recent_dues": recent_dues,
            "recent_loans": recent_loans,
            "reminder": reminders,
            "owner_pic":owner_pic_urls,
            "owner_name": extracted_owner_name,
            "recent_bought_vehicles": recent_bought_vehicles,
            "recent_sold_vehicles": recent_sold_vehicles
        }

    except HTTPException:
        # Preserve intended HTTP status/response for known errors
        raise
    except Exception as e:
        logging.exception("Unexpected error in /show_all")
        # As requested: return status 200 even on unexpected errors
        return JSONResponse(
            status_code=200,
            content={"status": "error", "message": str(e)},
        )
