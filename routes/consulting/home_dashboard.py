"""
Consulting Mode Home Dashboard API
===================================

This endpoint provides dashboard data for owners in consulting business mode.
Unlike finance mode (which focuses on loans/HP), consulting mode focuses on:
- Vehicle inventory management (buy/sell)
- Consulting profits from vehicle transactions
- Adhaar verification services
- Vehicle-specific metrics

This is a complete replacement for the finance mode home dashboard.
"""

import os
from datetime import date, timedelta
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
    Finance,
    AutoConsultingDoc,
    ConsultingVehicle,
    VehicleExpense,
    ConsultingExpense,
    ConsultingBrokerCommission,
    CommissionStatus,
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/home", tags=["Consulting-Home"])
logger = logging.getLogger("routes.consulting.home")

# AWS S3 Configuration (same as finance mode)
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")
S3_BASE_PATH = "auto_consulting_docs"

VIEW_TTL = 900  # 15 minutes

s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)

VALID_TYPES = {
    "auto_consulting_vehicle": "auto_consulting_vehicles",
    "auto_consulting_exp_bills": "auto_consulting_expenses",
    "auto_consulting_docs": "auto_consulting_docs",
    "profile_pic": "profile_pics",
}


def _mtd_window(today: date) -> tuple[date, date, date, date]:
    """Calculate month-to-date windows for current and previous month"""
    curr_start = today.replace(day=1)
    curr_end = today

    last_month_end = today.replace(day=1) - timedelta(days=1)
    prev_year, prev_month = last_month_end.year, last_month_end.month
    prev_start = date(prev_year, prev_month, 1)
    prev_last_day = monthrange(prev_year, prev_month)[1]
    prev_end = date(prev_year, prev_month, min(today.day, prev_last_day))
    return curr_start, curr_end, prev_start, prev_end


def _as_float_dict(row) -> Dict[str, float]:
    """Convert query result row to float dictionary"""
    return {k: float(v or 0) for k, v in row._asdict().items()}


def _pct_change(curr: float, prev: float):
    """Calculate percentage change between current and previous values"""
    if prev == 0 and curr == 0:
        return 0.0
    if prev == 0:
        return 0.0
    pct = ((curr - prev) / prev) * 100.0
    return round(pct, 1)


@router.get("/dashboard")
async def consulting_home_dashboard(
    finance_id: int,
    db: Session = Depends(get_db),
):
    """
    Get consulting business dashboard for the owner.

    Returns:
    - Vehicle inventory statistics
    - Recent vehicle transactions (buy/sell)
    - Consulting profit metrics
    - Adhaar verification counts
    - Month-to-date comparisons
    """
    try:
        owner_data = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = owner_data.name if owner_data and owner_data.name else "Unknown"
        logger.info("CONSULTING HOME: dashboard request finance_id=%s finance_name=%s",
                   finance_id, finance_name)

        today = date.today()
        curr_start, curr_end, prev_start, prev_end = _mtd_window(today)

        # Get consulting ledger balance
        balance = ConsultingLedgerService.get_current_balance(finance_id, db)
        amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses = balance

        # Get vehicle counts
        vehicles_in_stock = db.scalar(
            select(func.count(ConsultingVehicle.id))
            .where(ConsultingVehicle.finance_id == finance_id, ConsultingVehicle.status == "unsold")
        ) or 0

        # ==================== MTD VEHICLE STATS ====================
        # Vehicles bought this month (by bought_date)
        vehicles_bought_mtd = db.scalar(
            select(func.count(ConsultingVehicle.id))
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.bought_date.between(curr_start, curr_end)
            )
        ) or 0

        # Vehicles bought amount this month
        vehicles_bought_amount_mtd = db.scalar(
            select(func.coalesce(func.sum(ConsultingVehicle.buy_price), 0))
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.bought_date.between(curr_start, curr_end)
            )
        ) or 0

        # Vehicles sold this month (by sold_date)
        vehicles_sold_mtd = db.scalar(
            select(func.count(ConsultingVehicle.id))
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.is_not(None),
                ConsultingVehicle.sold_date.between(curr_start, curr_end)
            )
        ) or 0

        # Vehicles sold amount this month
        vehicles_sold_amount_mtd = db.scalar(
            select(func.coalesce(func.sum(ConsultingVehicle.sold_price), 0))
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.is_not(None),
                ConsultingVehicle.sold_date.between(curr_start, curr_end)
            )
        ) or 0

        # Gross profit from sold vehicles this month (sold_price - buy_price)
        gross_profit_mtd = db.scalar(
            select(func.coalesce(func.sum(ConsultingVehicle.sold_price - ConsultingVehicle.buy_price), 0))
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.sold_date.is_not(None),
                ConsultingVehicle.sold_date.between(curr_start, curr_end)
            )
        ) or 0

        # ==================== MTD EXPENSES ====================
        # Vehicle expenses this month (by settled_date where is_settled=True) - same formula as trends
        vehicle_expenses_mtd = db.scalar(
            select(func.coalesce(func.sum(VehicleExpense.amount), 0))
            .join(ConsultingVehicle, VehicleExpense.vehicle_id == ConsultingVehicle.id)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                VehicleExpense.is_settled == True,
                VehicleExpense.settled_date.is_not(None),
                VehicleExpense.settled_date.between(curr_start, curr_end)
            )
        ) or 0

        # Quick link expenses this month (by txn_date)
        quick_expenses_mtd = db.scalar(
            select(func.coalesce(func.sum(ConsultingExpense.expense), 0))
            .where(
                ConsultingExpense.finance_id == finance_id,
                ConsultingExpense.txn_date.between(curr_start, curr_end)
            )
        ) or 0

        # Total expenses this month
        total_expenses_mtd = int(vehicle_expenses_mtd) + int(quick_expenses_mtd)

        # ==================== MTD BROKER COMMISSIONS ====================
        # Only count commissions that are PAID and by paid_date (settlement date) - same formula as trends
        broker_commission_mtd = db.scalar(
            select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
            .where(
                ConsultingBrokerCommission.finance_id == finance_id,
                ConsultingBrokerCommission.status == CommissionStatus.paid,
                ConsultingBrokerCommission.paid_date.is_not(None),
                func.DATE(ConsultingBrokerCommission.paid_date).between(curr_start, curr_end)
            )
        ) or 0

        # ==================== MTD PROFIT CALCULATION ====================
        # Profit = Gross profit from sold vehicles - Expenses - Broker commissions
        profit_mtd = int(gross_profit_mtd) - total_expenses_mtd - int(broker_commission_mtd)

        # Calculate total inventory value (unsold vehicles)
        total_inventory_value = db.scalar(
            select(func.coalesce(func.sum(ConsultingVehicle.buy_price), 0))
            .where(ConsultingVehicle.finance_id == finance_id, ConsultingVehicle.status == "unsold")
        ) or 0

        dashboard = {
            "amount_in_hand": amount_in_hand,
            "total_invested": total_invested,
            "total_withdrawn": total_withdrawn,
            "net_investment": total_invested - total_withdrawn,
            "vehicles_in_stock": vehicles_in_stock,
            # MTD counts
            "vehicle_bought": vehicles_bought_mtd,
            "vehicle_sold": vehicles_sold_mtd,
            # MTD amounts
            "vehicle_bought_amount": int(vehicles_bought_amount_mtd),
            "vehicle_sold_amount": int(vehicles_sold_amount_mtd),
            # MTD expenses (only consulting expenses, excluding vehicle expenses)
            "expenditure": int(quick_expenses_mtd),
            "vehicle_expense": int(vehicle_expenses_mtd),
            "quick_expense": int(quick_expenses_mtd),
            # MTD profit (already calculated with expenses and broker deducted)
            "profit": profit_mtd,
            "consulting_profit": profit_mtd,
            # Broker commission
            "broker_commission": int(broker_commission_mtd),
            # Legacy fields for backwards compatibility
            "vehicles_bought_mtd": vehicles_bought_mtd,
            "vehicles_sold_mtd": vehicles_sold_mtd,
            "consulting_expenses": int(total_expenses),
            "consulting_expenses_mtd": int(quick_expenses_mtd),
            "total_inventory_value": int(total_inventory_value),
            "total_bought": total_bought,
            "total_sold": total_sold,
        }

        # MTD Comparison structure
        mtd_comparison = {
            "periods": {
                "current": {"from": curr_start.isoformat(), "to": curr_end.isoformat()},
                "previous": {"from": prev_start.isoformat(), "to": prev_end.isoformat()},
            },
            "fields": {},
        }

        fields = [
            "vehicles_bought_mtd",
            "vehicles_sold_mtd",
            "consulting_profit",
            "consulting_expenses_mtd",
        ]

        for f in fields:
            curr_val = dashboard.get(f, 0.0)
            prev_val = 0.0  # TODO: Fetch from previous month data
            mtd_comparison["fields"][f] = {
                "current": curr_val,
                "previous": prev_val,
                "delta": curr_val - prev_val,
                "pct_change": _pct_change(curr_val, prev_val),
            }

        # Recent vehicle purchases (last 5)
        recent_purchases = db.scalars(
            select(ConsultingVehicle)
            .where(ConsultingVehicle.finance_id == finance_id)
            .order_by(ConsultingVehicle.bought_date.desc(), ConsultingVehicle.id.desc())
            .limit(5)
        ).all()

        recent_vehicle_purchases = [
            {
                "id": v.id,
                "vehicle_id": v.id,
                "vehicle_name": v.vehicle_name,
                "name": v.vehicle_name,
                "vehicle_num": v.vehicle_num,
                "buy_price": int(v.buy_price or 0),
                "bought_amount": int(v.buy_price or 0),
                "amount": int(v.buy_price or 0),
                "bought_date": str(v.bought_date) if v.bought_date else None,
                "date": str(v.bought_date) if v.bought_date else None,
                "status": v.status,
                "vehicle_type": "Vehicle",
            }
            for v in recent_purchases
        ]

        # Recent vehicle sales (last 5)
        recent_sales = db.scalars(
            select(ConsultingVehicle)
            .where(ConsultingVehicle.finance_id == finance_id, ConsultingVehicle.status == "sold")
            .order_by(ConsultingVehicle.sold_date.desc(), ConsultingVehicle.id.desc())
            .limit(5)
        ).all()

        recent_vehicle_sales = [
            {
                "id": v.id,
                "vehicle_id": v.id,
                "vehicle_name": v.vehicle_name,
                "name": v.vehicle_name,
                "vehicle_num": v.vehicle_num,
                "sold_price": int(v.sold_price or 0),
                "sold_amount": int(v.sold_price or 0),
                "amount": int(v.sold_price or 0),
                "profit": int(v.profit or 0),
                "sold_date": str(v.sold_date) if v.sold_date else None,
                "date": str(v.sold_date) if v.sold_date else None,
                "vehicle_type": "Vehicle",
            }
            for v in recent_sales
        ]

        # Pending verifications placeholder
        pending_verifications = []

        # Owner profile picture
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

        extracted_owner_name = None
        if owner_name_raw and isinstance(owner_name_raw, list) and len(owner_name_raw) > 0:
            if isinstance(owner_name_raw[0], dict):
                extracted_owner_name = list(owner_name_raw[0].keys())[0]

        owner_pic_urls = _presigned_list_for_doc_ids(owner_pic_ids)

        return {
            "dashboard": dashboard,
            "mtd_comparison": mtd_comparison,
            "recent_bought_vehicles": recent_vehicle_purchases,
            "recent_sold_vehicles": recent_vehicle_sales,
            "pending_verifications": pending_verifications,
            "owner_pic": owner_pic_urls,
            "owner_name": extracted_owner_name,
        }

    except HTTPException:
        raise
    except Exception as e:
        logging.exception("Unexpected error in consulting home dashboard")
        return JSONResponse(
            status_code=200,
            content={"status": "error", "message": str(e)},
        )
