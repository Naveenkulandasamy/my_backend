
from __future__ import annotations
import os
from sqlalchemy import select, func, and_, or_, update, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import Session
from datetime import date, datetime
from datetime import date as DateOnly
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple, Dict, Union, Any
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Query, APIRouter, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, validator, field_validator, ConfigDict, ValidationError
from models import VehicleExpense, VehicleDocument, VehiclePhoto, ConsultingVehicle, RollupDaily, AutoConsultingDoc, ConsultingDealer, ConsultingWorkshop, VehicleNameMaster, ConsultingBroker, ConsultingBrokerCommission, CommissionStatus
from database import get_db
from services.consulting_ledger_service import ConsultingLedgerService
import boto3
from botocore.config import Config



from urllib.parse import urlparse

# keep your VALID_TYPES (includes the 3 auto_consulting folders)
VALID_TYPES = {
    "loan_client": "Loan_client_dp",
    "loan_guarantor": "Loan_guarantor_dp",
    "loan_vehicle_data": "Loan_Rc_Books",
    "auto_consulting_vehicle":   "auto_consulting_vehicles",
    "auto_consulting_exp_bills": "auto_consulting_expenses",
    "auto_consulting_docs":      "auto_consulting_docs",
}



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

# --- helpers: identical behavior to your client presign logic ---
def _extract_key(image_url: str | None) -> str | None:
    if not image_url:
        return None
    s = image_url.strip()
    if s.startswith("http://") or s.startswith("https://"):
        p = urlparse(s)
        return p.path.lstrip("/") or None
    return s or None

def _ids_from_any(x) -> list[int]:
    import json
    if x is None:
        return []
    if isinstance(x, int):
        return [x]
    if isinstance(x, (list, tuple, set)):
        out = []
        for v in x:
            try: out.append(int(v))
            except: pass
        return out
    if isinstance(x, dict):
        if "ids" in x and isinstance(x["ids"], (list, tuple, set)):
            return _ids_from_any(x["ids"])
        out = []
        for v in x.values():
            try: out.append(int(v))
            except: pass
        return out
    if isinstance(x, str):
        s = x.strip()
        if not s:
            return []
        # JSON first
        if s.startswith("[") or s.startswith("{"):
            try:
                return _ids_from_any(json.loads(s))
            except:
                return []
        # CSV fallback
        parts = [p.strip() for p in s.split(",") if p.strip()]
        out = []
        for p in parts:
            try: out.append(int(p))
            except: pass
        return out
    return []

def _build_key_from_doc(doc: AutoConsultingDoc) -> str | None:

    raw = _extract_key(doc.image_url)
    if not raw:
        return None
    if "/" in raw:
        return raw
    base = VALID_TYPES.get(doc.type)
    if base:
        return f"{base}/{doc.type}/{raw}"
    return raw

def _presign_get(key: str | None) -> str | None:
    if not key:
        return None
    return s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": key},
        ExpiresIn=VIEW_TTL,
        HttpMethod="GET",
    )

def _presigned_list_for_doc_ids(db: Session, ids: list[int]) -> list[str]:
    if not ids:
        return []
    docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
    by_id = {d.id: d for d in docs}
    out: list[str] = []
    # preserve input order
    for i in ids:
        d = by_id.get(i)
        if not d:
            continue
        key = _build_key_from_doc(d)
        u = _presign_get(key)
        if u:
            out.append(u)
    return out


class DocumentIn(BaseModel):
    doc_type: str = Field(..., description="RC|NOC|Insurance|PUC|TO|Key|Other")
    other_name: Optional[str] = None
    status: str = Field("not_received", description="received|not_received|pending")
    received_date: Optional[date] = None
    remarks: Optional[str] = None

class DocumentOut(DocumentIn):
    model_config = ConfigDict(from_attributes=True)
    id: int

class PhotoIn(BaseModel):
    url: str
    caption: Optional[str] = None
    tags: Optional[str] = None
    taken_on: Optional[date] = None

class PhotoOut(PhotoIn):
    model_config = ConfigDict(from_attributes=True)
    id: int

class DocInit(BaseModel):
    doc_type: str
    status: str = "not_received"
    received_date: Optional[date] = None
    remarks: Optional[str] = None
    other_name: Optional[str] = None



class ExpenseInitCreate(BaseModel):
    """Expense model for initial vehicle creation"""
    amount: Decimal
    expense_type: str
    expense_date: Optional[date] = None
    note: Optional[str] = None
    workshop_name: Optional[str] = None
    is_settled: bool = False
    paid_amount: Optional[Decimal] = None  # Amount paid (for partial payments)
    expense_pic_ids: Optional[List[int]] = None


class VehicleCreate(BaseModel):
    finance_id: int
    vehicle_num: str
    vehicle_model: str
    vehicle_name: str
    dealer_name: Optional[str] = None
    # Dealer payment fields - supports multiple input formats
    dealer_amount: Optional[Decimal] = None  # Amount paid to dealer (frontend sends this)
    dealer_paid_amount: Optional[Decimal] = None  # Alternative field name
    dealer_payment_status: Optional[str] = None  # "unpaid" | "partial" | "paid" | "not_paid"
    dealer_paid: Optional[bool] = None  # True=fully paid, False=unpaid or partial
    buy_price: Decimal
    selling_price: Optional[Decimal] = None
    owner_count: Optional[int] = None
    bought_date: Optional[date] = None
    notes: Optional[str] = None
    documents: Optional[List[DocInit]] = None
    expenses: Optional[List[ExpenseInitCreate]] = None  # Optional initial expenses
    vehicle_pics: Optional[List[int]] = None
    vehicle_docs: Optional[List[int]] = None



class VehicleUpdate(BaseModel):
    vehicle_model: Optional[str] = None
    vehicle_name: Optional[str] = None
    dealer_name: Optional[str] = None 
    buy_price: Optional[Decimal] = None
    bought_date: Optional[date] = None
    notes: Optional[str] = None

class VehicleSellIn(BaseModel):
    sold_price: Decimal
    sold_date: date
    dealer_paid: Optional[bool] = False
    dealer_paid_date: Optional[date] = None

class VehicleCard(BaseModel):
    id: int
    vehicle_num: str
    vehicle_model: str
    vehicle_name: str
    buy_price: Decimal
    sold_price: Optional[Decimal]
    status: str
    dealer_name: Optional[str]
    dealer_paid: bool

class VehicleDetail(BaseModel):
    id: int
    vehicle_num: str
    vehicle_model: str
    vehicle_name: str
    dealer_name: Optional[str]
    dealer_paid: bool
    dealer_paid_date: Optional[date]
    buy_price: Decimal
    sold_price: Optional[Decimal]
    status: str
    bought_date: Optional[date]
    sold_date: Optional[date]
    notes: Optional[str]
    total_expenses: Decimal
    profit: Optional[Decimal]
    documents: List[DocumentOut]
    expenses: List[ExpenseOut]
    photos: List[PhotoOut]


def recompute_totals_and_profit(db: Session, vehicle_id: int) -> Tuple[Decimal, Optional[Decimal]]:
    # Count paid_amount for ALL expenses (partial payments + fully paid)
    # This ensures partial payments are reflected in total_expenses
    total_expenses = db.scalar(
        select(func.coalesce(func.sum(VehicleExpense.paid_amount), 0))
        .where(VehicleExpense.vehicle_id == vehicle_id)
    )
    total_broker_commission = db.scalar(
        select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0)).where(
            ConsultingBrokerCommission.vehicle_id == vehicle_id,
            ConsultingBrokerCommission.status.in_([CommissionStatus.pending, CommissionStatus.paid])
        )
    ) or 0
    v: ConsultingVehicle = db.get(ConsultingVehicle, vehicle_id)
    if not v:
        raise HTTPException(404, "Vehicle not found")
    v.total_expenses = int(total_expenses)
    if v.sold_price is not None:
        v.profit = int(v.sold_price) - (int(v.buy_price) + int(v.total_expenses) + int(total_broker_commission))
    else:
        v.profit = None
    db.add(v)
    db.flush()
    return (v.total_expenses, v.profit)



router = APIRouter(prefix="/auto_consulting", tags=["vehicle"])


ZERO = int("0")

def get_prev_rollup(db, finance_id: int, tx_date: date) -> tuple[Decimal, Decimal, Decimal]:
    """Return prior balances (hand, office, owner) before tx_date; default zeros."""
    row = db.execute(
        text("""
            SELECT amount_in_hand, office, owner
            FROM rollup_daily
            WHERE finance_id = :f AND roll_date < :d
            ORDER BY roll_date DESC
            LIMIT 1
        """),
        {"f": finance_id, "d": tx_date}
    ).first()
    if row:
        ah, off, own = row
        return Decimal(ah), Decimal(off), Decimal(own)
    return ZERO, ZERO, ZERO




@router.post("/add_vehicle")
async def create_vehicle(payload: VehicleCreate, db: Session = Depends(get_db)):
    tx_date: date = payload.bought_date or DateOnly.today()

    print("=== CREATE VEHICLE DEBUG ===")
    print(f"vehicle pics: {payload.vehicle_pics}")
    print(f"vehicle docs: {payload.vehicle_docs}")
    print(f"buy_price: {payload.buy_price}")
    print(f"dealer_amount (frontend field): {payload.dealer_amount}")
    print(f"dealer_paid_amount (alt field): {payload.dealer_paid_amount}")
    print(f"dealer_payment_status: {payload.dealer_payment_status}")
    print(f"dealer_paid (boolean): {payload.dealer_paid}")

    # Calculate total expenses if any
    total_expenses = Decimal("0")
    if payload.expenses:
        total_expenses = sum(Decimal(e.amount) for e in payload.expenses)

    # Look up dealer by name to get dealer_id
    dealer_id = None
    if payload.dealer_name:
        dealer = db.query(ConsultingDealer).filter(
            ConsultingDealer.finance_id == payload.finance_id,
            ConsultingDealer.dealer_name == payload.dealer_name.strip()
        ).first()
        if dealer:
            dealer_id = dealer.id

    # Dealer payment logic: buy_price IS the total dealer amount
    buy_price_int = int(payload.buy_price)

    # Get the amount from either dealer_amount (frontend) or dealer_paid_amount (alternative)
    raw_amount = payload.dealer_amount or payload.dealer_paid_amount or Decimal(0)
    entered_amount = int(raw_amount)

    print(f"entered_amount (from dealer_amount or dealer_paid_amount): {entered_amount}")

    # Determine actual paid amount based on inputs
    # Frontend logic:
    # - dealer_paid=True means fully paid (use buy_price as paid amount)
    # - dealer_paid=False with amount > 0 means partial payment
    # - dealer_paid=False with amount = 0 means unpaid
    if payload.dealer_paid is True:
        # Fully paid - use buy_price as the paid amount
        dealer_paid_amount = buy_price_int
    elif entered_amount > 0 and entered_amount < buy_price_int:
        # Partial payment - use the entered amount
        dealer_paid_amount = entered_amount
    elif entered_amount >= buy_price_int:
        # Entered full amount or more - treat as fully paid
        dealer_paid_amount = buy_price_int
    else:
        # Unpaid
        dealer_paid_amount = 0

    print(f"dealer_paid_amount (calculated): {dealer_paid_amount}")

    # Determine dealer_paid status based on calculated amount
    if dealer_paid_amount >= buy_price_int:
        dealer_paid = True
        dealer_paid_date = payload.bought_date
        dealer_paid_amount = buy_price_int  # Cap at buy_price
    elif dealer_paid_amount > 0:
        dealer_paid = False  # Partial
        dealer_paid_date = None
    else:
        dealer_paid = False  # Unpaid
        dealer_paid_date = None

    print(f"Final: dealer_paid={dealer_paid}, dealer_paid_amount={dealer_paid_amount}, dealer_paid_date={dealer_paid_date}")

    v = ConsultingVehicle(
        finance_id=payload.finance_id,
        vehicle_num=payload.vehicle_num.strip(),
        vehicle_model=payload.vehicle_model.strip(),
        vehicle_name=payload.vehicle_name.strip(),
        dealer_name=(payload.dealer_name or None),
        dealer_id=dealer_id,
        dealer_paid=dealer_paid,
        dealer_amount=buy_price_int,  # dealer_amount = buy_price
        dealer_paid_amount=dealer_paid_amount,
        dealer_paid_date=dealer_paid_date,
        buy_price=payload.buy_price,
        selling_price=payload.selling_price,
        bought_date=payload.bought_date,
        status="unsold",
        total_expenses=total_expenses,
        vehicle_pic=payload.vehicle_pics,
        vehicle_doc=payload.vehicle_docs,
        owner_count=payload.owner_count,
        notes=payload.notes
    )
    db.add(v)
    db.flush()  # get v.id

    # 2) Documents (optional)
    if payload.documents:
        for d in payload.documents:
            db.add(VehicleDocument(
                vehicle_id=v.id,
                doc_type=d.doc_type,
                other_name=d.other_name,
                status=d.status,
                received_date=d.received_date,
                remarks=d.remarks
            ))

    # 3) Expenses (optional) - Only SETTLED expenses go to ledger
    settled_expenses = []  # Only settled expenses for ledger (expense_obj, amount, date)
    settled_total = Decimal("0")  # Track only settled expenses for vehicle total
    if payload.expenses:
        for exp in payload.expenses:
            expense_date = exp.expense_date or tx_date

            # Look up workshop by name to get workshop_id
            workshop_id = None
            if exp.workshop_name:
                workshop = db.query(ConsultingWorkshop).filter(
                    ConsultingWorkshop.finance_id == payload.finance_id,
                    ConsultingWorkshop.workshop_name == exp.workshop_name.strip()
                ).first()
                if workshop:
                    workshop_id = workshop.id

            # Calculate paid_amount and payment_status
            expense_amount = int(exp.amount)
            if exp.paid_amount is not None:
                # User specified paid_amount (partial or full)
                paid_amount = int(exp.paid_amount)
            elif exp.is_settled:
                # is_settled=True but no paid_amount specified = full payment
                paid_amount = expense_amount
            else:
                paid_amount = 0

            # Determine payment_status and is_settled based on paid_amount
            if paid_amount >= expense_amount:
                payment_status = "paid"
                is_settled = True
                settled_date = expense_date
            elif paid_amount > 0:
                payment_status = "partial"
                is_settled = False
                settled_date = None
            else:
                payment_status = "unpaid"
                is_settled = False
                settled_date = None

            expense_obj = VehicleExpense(
                vehicle_id=v.id,
                amount=exp.amount,
                expense_type=exp.expense_type,
                expense_date=expense_date,
                note=exp.note,
                workshop_name=exp.workshop_name,
                workshop_id=workshop_id,
                is_settled=is_settled,
                settled_date=settled_date,
                paid_amount=paid_amount,
                payment_status=payment_status,
                expense_pic=exp.expense_pic_ids[0] if exp.expense_pic_ids else None
            )
            db.add(expense_obj)
            db.flush()

            # Add to ledger list if any amount was paid
            if paid_amount > 0:
                settled_expenses.append((expense_obj, paid_amount, expense_date))
                settled_total += Decimal(paid_amount)
                expense_obj.ledger_recorded = True

    # Update vehicle total_expenses to only include settled expenses
    v.total_expenses = settled_total
    db.flush()

    # 4) Record dealer payment in ledger (money OUT)
    # Only record if amount was paid (partial or full)
    print(f"=== LEDGER RECORDING ===")
    print(f"dealer_paid_amount for ledger: {dealer_paid_amount}")
    if dealer_paid_amount > 0:
        print(f"Recording vehicle_bought in ledger: finance_id={payload.finance_id}, vehicle_id={v.id}, amount={dealer_paid_amount}")
        ConsultingLedgerService.record_vehicle_bought(
            finance_id=payload.finance_id,
            vehicle_id=v.id,
            amount=dealer_paid_amount,
            txn_date=tx_date,
            note=f"Vehicle: {v.vehicle_name} ({v.vehicle_num})",
            db=db
        )
        v.dealer_ledger_amount = dealer_paid_amount
        db.flush()
        print(f"Ledger recorded successfully. dealer_ledger_amount set to: {v.dealer_ledger_amount}")
    else:
        print("No payment - skipping ledger entry (will be created when settled later)")
    # If unpaid (0), no ledger entry - will be created when settled later

    # 5) Record ONLY SETTLED expenses in consulting ledger (money OUT)
    for expense_obj, exp_amount, exp_date in settled_expenses:
        ConsultingLedgerService.record_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=expense_obj.id,
            vehicle_id=v.id,
            amount=exp_amount,
            txn_date=exp_date,
            expense_type=expense_obj.expense_type,
            vehicle_name=v.vehicle_name,
            vehicle_num=v.vehicle_num,
            vehicle_model=v.vehicle_model,
            workshop_name=expense_obj.workshop_name,
            db=db
        )
        expense_obj.ledger_recorded = True

    db.commit()
    db.refresh(v)

    print(f"=== VEHICLE CREATED SUCCESSFULLY ===")
    print(f"Vehicle ID: {v.id}")
    print(f"dealer_amount (in DB): {v.dealer_amount}")
    print(f"dealer_paid_amount (in DB): {v.dealer_paid_amount}")
    print(f"dealer_ledger_amount (in DB): {v.dealer_ledger_amount}")
    print(f"dealer_paid (in DB): {v.dealer_paid}")

    return {
        "status": 200,
        "vehicle_id": v.id,
        "dealer_info": {
            "dealer_amount": int(v.dealer_amount or 0),  # Total owed to dealer (= buy_price)
            "dealer_paid_amount": int(v.dealer_paid_amount or 0),  # Amount paid so far
            "dealer_remaining": int(v.dealer_amount or 0) - int(v.dealer_paid_amount or 0),  # Amount still unpaid
            "dealer_paid": v.dealer_paid,  # True if fully paid
            "dealer_ledger_amount": int(v.dealer_ledger_amount or 0),  # Amount recorded in ledger
        }
    }

@router.get("/get_vehicle")
async def list_vehicles(
    finance_id: int,
    db: Session = Depends(get_db),
    q: Optional[str] = Query(None, description="search by vehicle_num or vehicle_name"),
    status: Optional[str] = Query(None, description="sold | unsold"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    sort: Optional[str] = Query("-bought_date", description="Sort: bought_date, -bought_date, buy_price, -buy_price"),
    vehicle_name: Optional[str] = Query(None, description="filter by vehicle_name contains (e.g., 'super splendor')"),
    models: Optional[List[str]] = Query(None, description="filter by one or more vehicle_model values"),
    dealer_name: Optional[str] = Query(None, description="filter by dealer_name contains"),
    pending_rc: Optional[bool] = Query(None, description="filter vehicles with pending RC"),
    pending_insurance: Optional[bool] = Query(None, description="filter vehicles with pending Insurance"),
    pending_noc: Optional[bool] = Query(None, description="filter vehicles with pending NOC"),
    pending_to: Optional[bool] = Query(None, description="filter vehicles with pending TO"),
    pending_key: Optional[bool] = Query(None, description="filter vehicles with pending Key"),
):
    conditions = [ConsultingVehicle.finance_id == finance_id]

    if q:
        like = f"%{q.strip()}%"
        conditions.append(
            (ConsultingVehicle.vehicle_num.like(like)) |
            (ConsultingVehicle.vehicle_name.like(like))
        )

    # explicit vehicle_name contains
    if vehicle_name:
        vn_like = f"%{vehicle_name.strip()}%"
        conditions.append(ConsultingVehicle.vehicle_name.like(vn_like))

    # explicit dealer_name contains
    if dealer_name:
        dn_like = f"%{dealer_name.strip()}%"
        conditions.append(ConsultingVehicle.dealer_name.like(dn_like))

    # models filter: supports repeated ?models=A&models=B or comma-separated ?models=A,B
    if models:
        # flatten comma-separated values if client sends "A,B" in one param
        flat_models: List[str] = []
        for m in models:
            flat_models.extend([x.strip() for x in m.split(",") if x.strip()])
        if flat_models:
            # case-insensitive if your collation isn’t already CI: use lower() on both sides
            conditions.append(func.lower(ConsultingVehicle.vehicle_model).in_([m.lower() for m in flat_models]))

    if status in ("sold", "unsold"):
        conditions.append(ConsultingVehicle.status == status)

    # Document pending filters - filter vehicles where document is NOT received
    # Documents are stored in vehicle_documents table with doc_type (RC, NOC, Insurance, TO, Key) and status
    if pending_rc:
        # Vehicle has no RC document OR RC document with status != 'received'
        rc_subq = select(VehicleDocument.vehicle_id).where(
            and_(
                VehicleDocument.doc_type == "RC",
                VehicleDocument.status == "received"
            )
        )
        conditions.append(~ConsultingVehicle.id.in_(rc_subq))
    if pending_insurance:
        # Vehicle has no Insurance document OR Insurance document with status != 'received'
        ins_subq = select(VehicleDocument.vehicle_id).where(
            and_(
                VehicleDocument.doc_type == "Insurance",
                VehicleDocument.status == "received"
            )
        )
        conditions.append(~ConsultingVehicle.id.in_(ins_subq))
    if pending_noc:
        # Vehicle has no NOC document OR NOC document with status != 'received'
        noc_subq = select(VehicleDocument.vehicle_id).where(
            and_(
                VehicleDocument.doc_type == "NOC",
                VehicleDocument.status == "received"
            )
        )
        conditions.append(~ConsultingVehicle.id.in_(noc_subq))
    if pending_to:
        # Vehicle has no TO document OR TO document with status != 'received'
        to_subq = select(VehicleDocument.vehicle_id).where(
            and_(
                VehicleDocument.doc_type == "TO",
                VehicleDocument.status == "received"
            )
        )
        conditions.append(~ConsultingVehicle.id.in_(to_subq))
    if pending_key:
        # Vehicle has no Key document OR Key document with status != 'received'
        key_subq = select(VehicleDocument.vehicle_id).where(
            and_(
                VehicleDocument.doc_type == "Key",
                VehicleDocument.status == "received"
            )
        )
        conditions.append(~ConsultingVehicle.id.in_(key_subq))

    # Handle sorting
    if sort == "bought_date":
        order_clause = (
            ConsultingVehicle.bought_date.is_(None),
            ConsultingVehicle.bought_date.asc(),
            ConsultingVehicle.id.asc(),
        )
    elif sort == "-buy_price":
        # High to Low price
        order_clause = (
            ConsultingVehicle.buy_price.is_(None),
            ConsultingVehicle.buy_price.desc(),
            ConsultingVehicle.id.desc(),
        )
    elif sort == "buy_price":
        # Low to High price
        order_clause = (
            ConsultingVehicle.buy_price.is_(None),
            ConsultingVehicle.buy_price.asc(),
            ConsultingVehicle.id.asc(),
        )
    else:
        # Default: -bought_date (newest first)
        order_clause = (
            ConsultingVehicle.bought_date.is_(None),
            ConsultingVehicle.bought_date.desc(),
            ConsultingVehicle.id.desc(),
        )

    stmt = (
        select(ConsultingVehicle)
        .where(and_(*conditions))
        .order_by(*order_clause)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = db.scalars(stmt).all()

    data = []
    for r in rows:
        # Get presigned URLs for vehicle pics
        vehicle_pic_ids = _ids_from_any(getattr(r, "vehicle_pic", None))
        vehicle_pics_urls = _presigned_list_for_doc_ids(db, vehicle_pic_ids) if vehicle_pic_ids else []

        data.append({
            "id": r.id,
            "vehicle_num": r.vehicle_num,
            "vehicle_model": r.vehicle_model,
            "vehicle_name": r.vehicle_name,
            "buy_price": r.buy_price,
            "selling_price": r.selling_price,
            "sold_price": r.sold_price,
            "status": r.status,
            "dealer_name": r.dealer_name,
            "dealer_paid": r.dealer_paid,
            "dealer_amount": r.dealer_amount,
            "bought_date": r.bought_date,
            "sold_date": r.sold_date,
            "vehicle_pics": vehicle_pics_urls,
        })


    all_models = db.execute(
        select(func.distinct(ConsultingVehicle.vehicle_model))
        .where(ConsultingVehicle.finance_id == finance_id)
        .order_by(ConsultingVehicle.vehicle_model.asc())
    ).scalars().all()

    all_vehicle_names = db.execute(
        select(func.distinct(ConsultingVehicle.vehicle_name))
        .where(ConsultingVehicle.finance_id == finance_id)
        .order_by(ConsultingVehicle.vehicle_name.asc())
    ).scalars().all()

    all_dealers = db.execute(
        select(func.distinct(ConsultingVehicle.dealer_name))
        .where(ConsultingVehicle.finance_id == finance_id)
        .order_by(ConsultingVehicle.dealer_name.asc())
    ).scalars().all()

    # Calculate aggregated stats
    total_count = db.scalar(
        select(func.count(ConsultingVehicle.id))
        .where(ConsultingVehicle.finance_id == finance_id)
    ) or 0

    unsold_count = db.scalar(
        select(func.count(ConsultingVehicle.id))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.status == "unsold"
        )
    ) or 0

    total_unsold_amount = db.scalar(
        select(func.coalesce(func.sum(ConsultingVehicle.buy_price), 0))
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.status == "unsold"
        )
    ) or 0

    return {
        "status": 200,
        "data": data,
        "dealer_name": [d for d in all_dealers if d],
        "model": [m for m in all_models if m],
        "vehicle_name": [vn for vn in all_vehicle_names if vn],
        "stats": {
            "total_count": total_count,
            "unsold_count": unsold_count,
            "total_unsold_amount": int(total_unsold_amount)
        }
    }





class ExpenseOutWithPhoto(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    amount: int  # Total expense amount
    expense_type: str
    expense_date: date
    note: Optional[str] = None
    workshop_name: Optional[str] = None
    is_settled: bool = False
    paid_amount: int = 0  # Amount paid so far
    remaining: int = 0  # Amount still unpaid
    payment_status: str = "unpaid"  # unpaid, partial, paid
    expense_pic: Optional[int] = None
    photo: Optional[PhotoOut] = None


class VehicleDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    vehicle_num: str
    vehicle_model: str
    vehicle_name: str
    dealer_name: Optional[str] = None
    dealer_paid: bool
    dealer_amount: Optional[Decimal] = Decimal("0")  # Total owed to dealer
    dealer_paid_amount: int = 0  # Amount paid so far
    dealer_remaining: int = 0  # Amount still unpaid
    dealer_paid_date: Optional[date] = None
    buy_price: Decimal
    selling_price: Optional[Decimal] = None
    sold_price: Optional[Decimal] = None
    status: str
    bought_date: Optional[date] = None
    sold_date: Optional[date] = None
    notes: Optional[str] = None
    total_expenses: Decimal
    profit: Optional[Decimal] = None
    documents: List[DocumentOut]
    expenses: List[ExpenseOutWithPhoto]
    photos: List[PhotoOut]
    broker_commissions: List["BrokerCommissionOut"] = []
    broker_commission_total: int = 0

class BrokerCommissionOut(BaseModel):
    id: int
    broker_id: int
    broker_name: str
    commission_amount: int
    commission_type: str
    status: str
    paid_amount: int = 0

class VehicleDetailResponse(BaseModel):
    status: int
    data: VehicleDetail


@router.get("/get_single_vehicle")
async def get_vehicle_detail(vehicle_id: int, db: Session = Depends(get_db)):
    try:
        v = db.get(ConsultingVehicle, vehicle_id)
        if not v:
            raise HTTPException(404, "Vehicle not found")

        # recompute totals/profit if you need it fresh
        recompute_totals_and_profit(db, vehicle_id)
        db.refresh(v)

        docs = db.scalars(
            select(VehicleDocument)
            .where(VehicleDocument.vehicle_id == vehicle_id)
            .order_by(VehicleDocument.id)
        ).all()

        exps = db.scalars(
            select(VehicleExpense)
            .where(VehicleExpense.vehicle_id == vehicle_id)
            .order_by(VehicleExpense.expense_date, VehicleExpense.id)
        ).all()

        photos = db.scalars(
            select(VehiclePhoto)
            .where(VehiclePhoto.vehicle_id == vehicle_id)
            .order_by(VehiclePhoto.id)
        ).all()

        # Broker commissions attached to this vehicle
        commission_rows = (
            db.query(ConsultingBrokerCommission, ConsultingBroker)
            .join(ConsultingBroker, ConsultingBroker.id == ConsultingBrokerCommission.broker_id)
            .filter(ConsultingBrokerCommission.vehicle_id == vehicle_id)
            .all()
        )
        broker_commissions = [
            BrokerCommissionOut(
                id=bc.id,
                broker_id=bc.broker_id,
                broker_name=broker.broker_name if broker else "Unknown",
                commission_amount=int(bc.commission_amount or 0),
                commission_type=bc.commission_type,
                status=bc.status.value if hasattr(bc.status, "value") else str(bc.status),
                paid_amount=int(bc.paid_amount or 0),
            )
            for bc, broker in commission_rows
        ]
        broker_commission_total = sum(item.commission_amount for item in broker_commissions)

        vehicle_pics_urls  = _presigned_list_for_doc_ids(db, _ids_from_any(getattr(v, "vehicle_pic", None)))
        expense_pics_urls  = _presigned_list_for_doc_ids(db, _ids_from_any(getattr(v, "expense_pic", None)))
        doc_pics_urls      = _presigned_list_for_doc_ids(db, _ids_from_any(getattr(v, "vehicle_doc", None)))


        # map photos once for reuse
        photo_by_id: Dict[int, PhotoOut] = {
            p.id: PhotoOut.model_validate(p) for p in photos
        }

        dealer_amount = int(v.dealer_amount or 0)
        dealer_paid_amount = int(v.dealer_paid_amount or 0)
        dealer_remaining = max(0, dealer_amount - dealer_paid_amount)

        data = VehicleDetail(
            id=v.id,
            vehicle_num=v.vehicle_num,
            vehicle_model=v.vehicle_model,
            vehicle_name=v.vehicle_name,
            dealer_name=v.dealer_name,
            dealer_paid=v.dealer_paid,
            dealer_amount=dealer_amount,
            dealer_paid_amount=dealer_paid_amount,
            dealer_remaining=dealer_remaining,
            dealer_paid_date=v.dealer_paid_date,
            buy_price=v.buy_price,
            selling_price=v.selling_price,
            sold_price=v.sold_price,
            status=v.status,
            bought_date=v.bought_date,
            sold_date=v.sold_date,
            notes=v.notes,
            total_expenses=v.total_expenses,
            profit=v.profit,
            broker_commissions=broker_commissions,
            broker_commission_total=broker_commission_total,
            documents=[
                DocumentOut.model_validate(d) for d in docs
            ],
            expenses=[
                ExpenseOutWithPhoto(
                    id=e.id,
                    amount=int(e.amount or 0),
                    expense_type=e.expense_type,
                    expense_date=e.expense_date,
                    note=e.note,
                    workshop_name=e.workshop_name,
                    is_settled=e.is_settled if hasattr(e, 'is_settled') else False,
                    paid_amount=int(e.paid_amount or 0),
                    remaining=max(0, int(e.amount or 0) - int(e.paid_amount or 0)),
                    payment_status=e.payment_status if hasattr(e, 'payment_status') else "unpaid",
                    expense_pic=e.expense_pic,
                    photo=photo_by_id.get(e.expense_pic) if getattr(e, "expense_pic", None) else None,
                )
                for e in exps
            ],
            photos=[photo_by_id[p.id] for p in photos],
        )


        # Get pic IDs for deletion capability
        expense_pic_ids = _ids_from_any(getattr(v, "expense_pic", None))
        vehicle_pic_ids = _ids_from_any(getattr(v, "vehicle_pic", None))
        doc_pic_ids = _ids_from_any(getattr(v, "vehicle_doc", None))

        response= {"status": 200, "data": data,"vehicle_pics":vehicle_pics_urls,"vehicle_pic_ids":vehicle_pic_ids,"expense_pics":expense_pics_urls,"expense_pic_ids":expense_pic_ids,"doc_pics":doc_pics_urls,"doc_pic_ids":doc_pic_ids}
        print("response",response)
        return response

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        print("exce is",exc)
        # log the exception as needed
        raise HTTPException(500, f"Internal error: {exc}") from exc


class DocumentUpdate(BaseModel):
    """Document status update model"""
    doc_type: str
    status: bool
    date: Optional[str] = None  # Frontend sends date as string or null
    other_name: Optional[str] = None
    remarks: Optional[str] = None

class VehicleEditRequest(BaseModel):
    """Model for editing vehicle details - matches frontend exactly"""
    model_config = ConfigDict(extra='ignore')
    
    vehicle_id: int
    vehicle_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_num: Optional[str] = None
    dealer_name: Optional[str] = None
    bought_date: Optional[str] = None  # Frontend sends as string
    notes: Optional[str] = None
    purchase_price: Optional[int] = None  # Frontend sends parseInt
    dealer_paid: Optional[bool] = None
    documents: Optional[List[DocumentUpdate]] = None

class VehicleSellRequest(BaseModel):
    """Model for selling vehicle - matches frontend exactly"""
    model_config = ConfigDict(extra='ignore')
    
    vehicle_id: Union[int, str]  # Frontend might send as string
    sold_price: float  # Frontend sends parseFloat
    sold_date: Optional[str] = None  # Frontend sends as string
    broker_id: Optional[int] = None
    broker_commission: Optional[float] = None

class CombinedVehicleRequest(BaseModel):
    """Combined model that can handle both edit and sell operations"""
    model_config = ConfigDict(extra='ignore')

    vehicle_id: Union[int, str]

    # Edit fields
    vehicle_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_num: Optional[str] = None
    dealer_name: Optional[str] = None
    bought_date: Optional[str] = None
    notes: Optional[str] = None
    purchase_price: Optional[int] = None
    selling_price: Optional[int] = None
    dealer_paid: Optional[bool] = None
    documents: Optional[List[DocumentUpdate]] = None

    # Photo fields - for adding/replacing photos
    vehicle_pics: Optional[List[int]] = None  # Document IDs for vehicle photos
    vehicle_docs: Optional[List[int]] = None  # Document IDs for document photos

    # Sell fields
    sold_price: Optional[Union[int, float]] = None
    sold_date: Optional[str] = None
    broker_id: Optional[int] = None
    broker_commission: Optional[Union[int, float]] = None

    # Broker commission payment fields (for partial/full payment during sell)
    commission_paid_amount: Optional[Union[int, float]] = None
    commission_payment_status: Optional[str] = None  # "unpaid", "partial", "paid"
    commission_paid_date: Optional[str] = None

    # Status field - allows unselling a vehicle by setting to "unsold"
    status: Optional[str] = None  # "sold" or "unsold"

def parse_date_string(date_str: Optional[str]) -> Optional[date]:
    """Parse date string to date object"""
    if not date_str or date_str == "null" or date_str.strip() == "":
        return None
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return None

def safe_int(value: Any) -> Optional[int]:
    """Safely convert value to int"""
    if value is None or value == "" or value == "null":
        return None
    try:
        return int(float(str(value)))
    except (ValueError, TypeError):
        return None

def safe_decimal(value: Any) -> Optional[Decimal]:
    """Safely convert value to Decimal"""
    if value is None or value == "" or value == "null":
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation):
        return None

@router.put("/edit_vehicle_details")
async def edit_vehicle_details(
    payload: CombinedVehicleRequest,
    db: Session = Depends(get_db),
):
    """
    Update vehicle details including basic info, selling info, and documents.
    Handles both edit operations and selling operations.
    """
    try:
        # Convert vehicle_id to int
        vehicle_id = safe_int(payload.vehicle_id)
        if not vehicle_id:
            raise HTTPException(400, "Invalid vehicle_id")
            
        # Get the vehicle
        vehicle = db.get(ConsultingVehicle, vehicle_id)
        if not vehicle:
            raise HTTPException(404, "Vehicle not found")

        old_status = vehicle.status
        old_sold_price = vehicle.sold_price  # Capture for ledger reversal if unselling
        broker_id_payload = safe_int(getattr(payload, "broker_id", None))
        broker_commission_amount = safe_decimal(getattr(payload, "broker_commission", None))

        # ---- Update basic vehicle information ----
        if payload.vehicle_name is not None:
            vehicle.vehicle_name = payload.vehicle_name.strip() if payload.vehicle_name else None
            
        if payload.vehicle_model is not None:
            vehicle.vehicle_model = payload.vehicle_model.strip() if payload.vehicle_model else None
            
        if payload.vehicle_num is not None:
            vehicle.vehicle_num = payload.vehicle_num.strip() if payload.vehicle_num else None
            
        if payload.dealer_name is not None:
            vehicle.dealer_name = payload.dealer_name.strip() if payload.dealer_name else None
            # Update dealer_id when dealer_name changes
            if payload.dealer_name:
                dealer = db.query(ConsultingDealer).filter(
                    ConsultingDealer.finance_id == vehicle.finance_id,
                    ConsultingDealer.dealer_name == payload.dealer_name.strip()
                ).first()
                vehicle.dealer_id = dealer.id if dealer else None
            else:
                vehicle.dealer_id = None

        if payload.notes is not None:
            vehicle.notes = payload.notes.strip() if payload.notes else None
            
        if payload.bought_date is not None:
            vehicle.bought_date = parse_date_string(payload.bought_date)
            
        if payload.purchase_price is not None:
            old_buy_price = int(vehicle.buy_price or 0)
            new_buy_price = int(payload.purchase_price or 0)

            if old_buy_price != new_buy_price:
                print(f"Buy price changed: {old_buy_price} -> {new_buy_price}")

                # Revert old vehicle_bought ledger entry and create new one
                if old_buy_price > 0:
                    ConsultingLedgerService.revert_vehicle_bought(
                        finance_id=vehicle.finance_id,
                        vehicle_id=vehicle.id,
                        amount=old_buy_price,
                        db=db
                    )

                # Record new buy price in ledger
                if new_buy_price > 0:
                    ConsultingLedgerService.record_vehicle_bought(
                        finance_id=vehicle.finance_id,
                        vehicle_id=vehicle.id,
                        amount=new_buy_price,
                        txn_date=vehicle.bought_date or date.today(),
                        note=f"Vehicle bought: {vehicle.vehicle_name} ({vehicle.vehicle_num})",
                        db=db
                    )

                # If dealer was already paid, update the dealer payment ledger too
                old_dealer_ledger = int(vehicle.dealer_ledger_amount or 0)
                if old_dealer_ledger > 0 and vehicle.dealer_paid:
                    # Revert old dealer payment
                    ConsultingLedgerService.revert_dealer_payment(
                        finance_id=vehicle.finance_id,
                        vehicle_id=vehicle.id,
                        amount=old_dealer_ledger,
                        db=db
                    )

                    # Record new dealer payment with updated amount
                    new_dealer_amount = int(vehicle.dealer_amount or new_buy_price or 0)
                    if new_dealer_amount > 0:
                        ConsultingLedgerService.record_dealer_payment(
                            finance_id=vehicle.finance_id,
                            vehicle_id=vehicle.id,
                            amount=new_dealer_amount,
                            txn_date=vehicle.dealer_paid_date or date.today(),
                            vehicle_name=vehicle.vehicle_name,
                            vehicle_num=vehicle.vehicle_num,
                            vehicle_model=vehicle.vehicle_model,
                            dealer_name=vehicle.dealer_name,
                            db=db
                        )
                        vehicle.dealer_ledger_amount = new_dealer_amount
                        vehicle.dealer_paid_amount = new_dealer_amount
                    else:
                        vehicle.dealer_ledger_amount = 0
                        vehicle.dealer_paid_amount = 0

            vehicle.buy_price = new_buy_price

        # Update selling price (expected selling price)
        if payload.selling_price is not None:
            vehicle.selling_price = Decimal(payload.selling_price) if payload.selling_price else None

        if payload.dealer_paid is not None:
            old_dealer_paid = vehicle.dealer_paid
            old_ledger_amount = int(vehicle.dealer_ledger_amount or 0)
            dealer_amount = int(vehicle.dealer_amount or vehicle.buy_price or 0)

            vehicle.dealer_paid = payload.dealer_paid
            if payload.dealer_paid:
                vehicle.dealer_paid_date = vehicle.dealer_paid_date or date.today()
                vehicle.dealer_paid_amount = dealer_amount  # Mark full amount as paid

                # Record in ledger if changing from unpaid to paid and not yet recorded
                if not old_dealer_paid and old_ledger_amount < dealer_amount:
                    amount_to_record = dealer_amount - old_ledger_amount
                    if amount_to_record > 0:
                        ConsultingLedgerService.record_dealer_payment(
                            finance_id=vehicle.finance_id,
                            vehicle_id=vehicle.id,
                            amount=amount_to_record,
                            txn_date=vehicle.dealer_paid_date,
                            vehicle_name=vehicle.vehicle_name,
                            vehicle_num=vehicle.vehicle_num,
                            vehicle_model=vehicle.vehicle_model,
                            dealer_name=vehicle.dealer_name,
                            db=db
                        )
                        vehicle.dealer_ledger_amount = dealer_amount
            else:
                vehicle.dealer_paid_date = None
                # Note: We don't revert ledger entries when marking as unpaid from edit
                # This is to prevent accidental data loss - use settle/unsettle for that

        # ---- Handle selling the vehicle ----
        sold_changed = False
        if payload.sold_price is not None:
            new_sold_price = int(safe_decimal(payload.sold_price) or 0)
            old_sold_price_int = int(old_sold_price or 0)

            # If vehicle was already sold and price is changing, update ledger
            if old_status == "sold" and old_sold_price_int > 0 and old_sold_price_int != new_sold_price:
                print(f"Sold price changed: {old_sold_price_int} -> {new_sold_price}")
                # Revert old sold ledger entry
                ConsultingLedgerService.revert_vehicle_sold(
                    finance_id=vehicle.finance_id,
                    vehicle_id=vehicle.id,
                    amount=old_sold_price_int,
                    db=db
                )
                # Record new sold price if > 0
                if new_sold_price > 0:
                    sold_date = parse_date_string(payload.sold_date) if payload.sold_date else (vehicle.sold_date or date.today())
                    ConsultingLedgerService.record_vehicle_sold(
                        finance_id=vehicle.finance_id,
                        vehicle_id=vehicle.id,
                        amount=new_sold_price,
                        txn_date=sold_date,
                        note=f"Vehicle sold: {vehicle.vehicle_name} ({vehicle.vehicle_num})",
                        db=db
                    )

            vehicle.sold_price = safe_decimal(payload.sold_price)
            vehicle.status = "sold"
            sold_changed = True

            # Set sold date
            if payload.sold_date:
                vehicle.sold_date = parse_date_string(payload.sold_date)
            else:
                vehicle.sold_date = vehicle.sold_date or date.today()

            # Optional broker commission for the sale
            if broker_id_payload and broker_commission_amount and broker_commission_amount > 0:
                broker_obj = db.get(ConsultingBroker, broker_id_payload)
                if not broker_obj or int(broker_obj.finance_id) != int(vehicle.finance_id):
                    raise HTTPException(400, "Invalid broker for this finance")

                # Parse commission payment fields
                commission_payment_status = payload.commission_payment_status or "unpaid"
                commission_paid_amount = safe_int(payload.commission_paid_amount) or 0
                commission_paid_date = parse_date_string(payload.commission_paid_date) if payload.commission_paid_date else None
                total_commission = int(broker_commission_amount)

                # Determine status and amounts based on payment type
                if commission_payment_status == "paid":
                    comm_status = CommissionStatus.paid
                    paid_amount = total_commission
                    ledger_amount = total_commission
                    paid_date_val = commission_paid_date or date.today()
                elif commission_payment_status == "partial":
                    # Partial payment - keep status pending until fully paid
                    if commission_paid_amount >= total_commission:
                        comm_status = CommissionStatus.paid
                        paid_amount = total_commission
                        paid_date_val = commission_paid_date or date.today()
                    else:
                        comm_status = CommissionStatus.pending
                        paid_amount = commission_paid_amount
                        paid_date_val = None
                    ledger_amount = commission_paid_amount
                else:  # unpaid
                    comm_status = CommissionStatus.pending
                    paid_amount = 0
                    ledger_amount = 0
                    paid_date_val = None

                existing_commission = db.query(ConsultingBrokerCommission).filter(
                    ConsultingBrokerCommission.vehicle_id == vehicle_id,
                    ConsultingBrokerCommission.commission_type == "sell"
                ).first()

                if existing_commission:
                    existing_commission.broker_id = broker_id_payload
                    existing_commission.commission_amount = total_commission
                    existing_commission.status = comm_status
                    existing_commission.paid_amount = paid_amount
                    existing_commission.ledger_amount = ledger_amount
                    existing_commission.paid_date = paid_date_val
                    existing_commission.note = existing_commission.note or f"Sale commission for {vehicle.vehicle_name}"
                    db.add(existing_commission)
                    commission_for_ledger = existing_commission
                else:
                    new_commission = ConsultingBrokerCommission(
                        finance_id=vehicle.finance_id,
                        broker_id=broker_id_payload,
                        vehicle_id=vehicle_id,
                        commission_amount=total_commission,
                        commission_type="sell",
                        status=comm_status,
                        paid_amount=paid_amount,
                        ledger_amount=ledger_amount,
                        paid_date=paid_date_val,
                        note=f"Sale commission for {vehicle.vehicle_name}"
                    )
                    db.add(new_commission)
                    db.flush()  # Get the ID
                    commission_for_ledger = new_commission

                # Record to ledger if there's payment
                if ledger_amount > 0:
                    ConsultingLedgerService.record_broker_commission_payment(
                        finance_id=vehicle.finance_id,
                        commission_id=commission_for_ledger.id,
                        vehicle_id=vehicle.id,
                        amount=ledger_amount,
                        txn_date=paid_date_val or date.today(),
                        vehicle_name=vehicle.vehicle_name,
                        vehicle_num=vehicle.vehicle_num,
                        vehicle_model=vehicle.vehicle_model,
                        broker_name=broker_obj.broker_name,
                        db=db
                    )

        # ---- Handle explicit status change to unsold ----
        if payload.status == "unsold" and old_status == "sold":
            # Revert the sold ledger entry if there was one
            old_sold_price_int = int(old_sold_price or 0)
            if old_sold_price_int > 0:
                print(f"Marking as unsold, reverting sold ledger: {old_sold_price_int}")
                ConsultingLedgerService.revert_vehicle_sold(
                    finance_id=vehicle.finance_id,
                    vehicle_id=vehicle.id,
                    amount=old_sold_price_int,
                    db=db
                )

            vehicle.status = "unsold"
            # Clear sold-related fields
            vehicle.sold_price = None
            vehicle.sold_date = None
            vehicle.profit = None

        # ---- Handle documents ----
        if payload.documents:
            for doc_data in payload.documents:
                try:
                    doc_status = "received" if doc_data.status else "not_received"
                    doc_date = None
                    
                    if doc_data.status:  # Only set date if status is True
                        if doc_data.date:
                            doc_date = parse_date_string(doc_data.date)
                        else:
                            doc_date = date.today()
                    
                    # Find existing document
                    existing_doc = db.scalars(
                        select(VehicleDocument)
                        .where(
                            VehicleDocument.vehicle_id == vehicle_id,
                            VehicleDocument.doc_type == doc_data.doc_type
                        )
                        .limit(1)
                    ).first()
                    
                    if existing_doc:
                        # Update existing document
                        existing_doc.status = doc_status
                        existing_doc.received_date = doc_date
                        if doc_data.other_name is not None:
                            existing_doc.other_name = doc_data.other_name
                        if doc_data.remarks is not None:
                            existing_doc.remarks = doc_data.remarks
                        db.add(existing_doc)
                    else:
                        # Create new document
                        new_doc = VehicleDocument(
                            vehicle_id=vehicle_id,
                            doc_type=doc_data.doc_type,
                            status=doc_status,
                            received_date=doc_date,
                            other_name=doc_data.other_name,
                            remarks=doc_data.remarks
                        )
                        db.add(new_doc)
                        
                except Exception as doc_error:
                    raise HTTPException(400, f"Error processing document {doc_data.doc_type}: {str(doc_error)}")

        # ---- Handle vehicle photos ----
        if payload.vehicle_pics is not None:
            # Replace or merge with existing photos (max 5)
            existing_pics = vehicle.vehicle_pic or []
            if isinstance(existing_pics, list):
                # Merge new with existing, keeping max 5
                all_pics = existing_pics + payload.vehicle_pics
                vehicle.vehicle_pic = all_pics[-5:]  # Keep last 5
            else:
                vehicle.vehicle_pic = payload.vehicle_pics[-5:]

        # ---- Handle document photos ----
        if payload.vehicle_docs is not None:
            # Replace or merge with existing photos (max 5)
            existing_docs = vehicle.vehicle_doc or []
            if isinstance(existing_docs, list):
                # Merge new with existing, keeping max 5
                all_docs = existing_docs + payload.vehicle_docs
                vehicle.vehicle_doc = all_docs[-5:]  # Keep last 5
            else:
                vehicle.vehicle_doc = payload.vehicle_docs[-5:]

        # Save vehicle changes
        db.add(vehicle)
        db.flush()

        # ---- Recompute totals and profit ----
        recompute_totals_and_profit(db, vehicle_id)
        db.refresh(vehicle)

        # ---- Handle vehicle sale ----
        became_sold = (old_status != "sold" and vehicle.status == "sold")
        if became_sold:
            if not vehicle.sold_price:
                raise HTTPException(400, "Sold price is required")

            amt = vehicle.sold_price
            tx_date = vehicle.sold_date or date.today()

            # Record vehicle sale in consulting ledger (money IN)
            ConsultingLedgerService.record_vehicle_sold(
                finance_id=vehicle.finance_id,
                vehicle_id=vehicle_id,
                amount=int(amt),
                txn_date=tx_date,
                note=f"Sold: {vehicle.vehicle_name} ({vehicle.vehicle_num})",
                db=db
            )

        # ---- Handle vehicle unselling (revert ledger) ----
        became_unsold = (old_status == "sold" and vehicle.status == "unsold")
        if became_unsold and old_sold_price:
            # Revert the vehicle sale from consulting ledger
            ConsultingLedgerService.revert_vehicle_sold(
                finance_id=vehicle.finance_id,
                vehicle_id=vehicle_id,
                amount=int(old_sold_price),
                db=db
            )

        # Commit all changes
        db.commit()
        db.refresh(vehicle)

        return {
            "status": 200,
            "message": "Vehicle updated successfully",
            "data": {
                "id": vehicle.id,
                "vehicle_name": vehicle.vehicle_name,
                "status": vehicle.status,
                "sold_price": float(vehicle.sold_price) if vehicle.sold_price else None,
                "profit": float(vehicle.profit) if vehicle.profit else None
            }
        }

    except HTTPException:
        db.rollback()
        raise
    except ValidationError as e:
        db.rollback()
        error_details = []
        for error in e.errors():
            field = " -> ".join(str(loc) for loc in error["loc"])
            error_details.append(f"{field}: {error['msg']}")
        raise HTTPException(422, f"Validation errors: {'; '.join(error_details)}")
    except Exception as e:
        db.rollback()
        raise HTTPException(500, f"Internal server error: {str(e)}")

# Keep the original endpoint name as well for compatibility
@router.put("/update_vehicle")
async def update_vehicle(payload: CombinedVehicleRequest, db: Session = Depends(get_db)):
    """Alias for edit_vehicle_details"""
    return await edit_vehicle_details(payload, db)



class ExpenseIn(BaseModel):
    amount: Decimal
    expense_type: str
    expense_date: date
    note: Optional[str] = None
    workshop_name: Optional[str] = None
    is_settled: bool = False
    payment_status: Optional[str] = "unpaid"  # "unpaid" | "partial" | "paid"
    paid_amount: Optional[Decimal] = None  # Amount paid (for partial payments)
    expense_pic_ids: Optional[List[int]] = None  # Document IDs for expense bills


class ExpenseOut(ExpenseIn):
    model_config = ConfigDict(from_attributes=True)
    id: int


class ExpenseInit(BaseModel):
    """Expense model for initial vehicle creation"""
    amount: Decimal
    expense_type: str
    expense_date: Optional[date] = None  # Will default to bought_date or today
    note: Optional[str] = None
    workshop_name: Optional[str] = None
    is_settled: bool = False
    expense_pic_ids: Optional[List[int]] = None  # Document IDs for expense bills

class AddExpensesIn(BaseModel):
    vehicle_id:int
    finance_id: int
    expenses: List[ExpenseIn] = Field(min_items=1)
    include_in_finance: bool = False          # if True, do ledger + rollup
    collector: Optional[str] = None           # "office" | "owner" | "both"
    pay_mode: Optional[str] = None            # e.g., "cash"/"upi"/...
    office_amount: Optional[Decimal] = None   # only when collector="both"
    owner_amount: Optional[Decimal] = None    # only when collector="both"
    expense_pic: Optional[List[int]]=None

@router.post("/add_expense")
async def add_expense(
    payload: AddExpensesIn,
    db: Session = Depends(get_db),

):
    vehicle_id=payload.vehicle_id
    v = db.get(ConsultingVehicle, vehicle_id)
    if not v:
        raise HTTPException(404, "Vehicle not found")

    # Append new expense pics to existing ones instead of replacing
    if payload.expense_pic:
        existing_pics = v.expense_pic or []
        if isinstance(existing_pics, list):
            # Append new pics to existing list
            v.expense_pic = existing_pics + payload.expense_pic
        else:
            # If it's not a list, start fresh with new pics
            v.expense_pic = payload.expense_pic

    db.commit()       # save changes to the DB
    db.refresh(v)


    # 1) Insert all expense rows and record in consulting ledger
    expense_ids = []
    pic_index = 0
    new_pics = payload.expense_pic or []

    for e in payload.expenses:
        # Assign expense_pic to individual expense if available
        expense_pic_id = None
        if e.expense_pic_ids and len(e.expense_pic_ids) > 0:
            expense_pic_id = e.expense_pic_ids[0]
        elif pic_index < len(new_pics):
            expense_pic_id = new_pics[pic_index]
            pic_index += 1

        # Look up workshop by name to get workshop_id
        workshop_id = None
        if e.workshop_name:
            workshop = db.query(ConsultingWorkshop).filter(
                ConsultingWorkshop.finance_id == payload.finance_id,
                ConsultingWorkshop.workshop_name == e.workshop_name.strip()
            ).first()
            if workshop:
                workshop_id = workshop.id

        # Calculate paid_amount and payment_status
        expense_amount = int(e.amount)
        if e.paid_amount is not None:
            # User specified paid_amount (partial or full)
            paid_amount = int(e.paid_amount)
        elif e.is_settled:
            # is_settled=True but no paid_amount specified = full payment
            paid_amount = expense_amount
        else:
            paid_amount = 0

        # Determine payment_status and is_settled based on paid_amount
        if paid_amount >= expense_amount:
            payment_status = "paid"
            is_settled = True
            settled_date = e.expense_date
        elif paid_amount > 0:
            payment_status = "partial"
            is_settled = False
            settled_date = None
        else:
            payment_status = "unpaid"
            is_settled = False
            settled_date = None

        exp_obj = VehicleExpense(
            vehicle_id=vehicle_id,
            amount=e.amount,
            expense_type=e.expense_type,
            expense_date=e.expense_date,
            note=e.note,
            workshop_name=e.workshop_name,
            workshop_id=workshop_id,
            is_settled=is_settled,
            settled_date=settled_date,
            paid_amount=paid_amount,
            payment_status=payment_status,
            expense_pic=expense_pic_id
        )
        db.add(exp_obj)
        db.flush()

        # Track for ledger if any amount was paid
        if paid_amount > 0:
            expense_ids.append((exp_obj, paid_amount, e.expense_date))

    recompute_totals_and_profit(db, vehicle_id)

    # Calculate total amount for finance rollup (only paid amounts)
    total_amt = sum(Decimal(exp_obj.paid_amount or 0) for exp_obj, _, _ in expense_ids)
    if total_amt < 0:
        total_amt = -total_amt

    # 2) Record paid expenses in consulting ledger (money OUT)
    for exp_obj, exp_amount, exp_date in expense_ids:
        ConsultingLedgerService.record_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=exp_obj.id,
            vehicle_id=vehicle_id,
            amount=exp_amount,
            txn_date=exp_date or DateOnly.today(),
            expense_type=exp_obj.expense_type,
            vehicle_name=v.vehicle_name,
            vehicle_num=v.vehicle_num,
            vehicle_model=v.vehicle_model,
            workshop_name=exp_obj.workshop_name,
            db=db
        )
        exp_obj.ledger_recorded = True

    if payload.include_in_finance:

        collector = (payload.collector or "office").lower()
        if collector == "office":
            office_delta, owner_delta = -total_amt, Decimal(0)
        elif collector == "owner":
            office_delta, owner_delta = Decimal(0), -total_amt
        else:  
            office_part = Decimal(payload.office_amount or 0)
            owner_part  = Decimal(payload.owner_amount  or 0)
            if office_part == 0 and owner_part == 0 and total_amt > 0:
                office_part = total_amt
            if office_part + owner_part != total_amt:
                owner_part = total_amt - office_part
            office_delta, owner_delta = -office_part, -owner_part

        hand_delta = office_delta + owner_delta

        tx_date = DateOnly.today()
        row_today = db.execute(
            select(
                RollupDaily.amount_in_hand,
                RollupDaily.office,
                RollupDaily.owner
            ).where(
                RollupDaily.finance_id == payload.finance_id,
                RollupDaily.roll_date  == tx_date
            ).limit(1)
        ).first()

        if row_today:
            base_hand, base_off, base_own = map(Decimal, row_today)
        else:
            base_hand, base_off, base_own = get_prev_rollup(db, payload.finance_id, tx_date)

        new_hand = base_hand + hand_delta
        new_off  = base_off  + office_delta
        new_own  = base_own  + owner_delta


        up = mysql_insert(RollupDaily).values(
            finance_id      = payload.finance_id,
            roll_date       = tx_date,
            amount_in_hand  = new_hand,
            office          = new_off,
            owner           = new_own,
            vehicle_expense = total_amt,   # add this amount to existing on duplicate
        )

        up = up.on_duplicate_key_update(
            amount_in_hand  = up.inserted.amount_in_hand,
            office          = up.inserted.office,
            owner           = up.inserted.owner,
            vehicle_expense = func.coalesce(RollupDaily.vehicle_expense, 0) + up.inserted.vehicle_expense,
        )

        db.execute(up)



    db.commit()

    return {
        "status": 200,
        "vehicle_id": v.id,
        "inserted_expenses": len(payload.expenses),
        "include_in_finance": payload.include_in_finance
    }


# ==================== Vehicle Name Master Endpoints ====================

@router.get("/vehicle_names")
def get_vehicle_names(
    finance_id: int = Query(...),
    vehicle_type: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Get all vehicle names - common (finance_id=NULL) + finance-specific names.
    Optionally filter by vehicle_type.
    """
    query = select(VehicleNameMaster).where(
        or_(
            VehicleNameMaster.finance_id == None,
            VehicleNameMaster.finance_id == finance_id
        )
    )

    if vehicle_type:
        query = query.where(VehicleNameMaster.vehicle_type == vehicle_type)

    query = query.order_by(VehicleNameMaster.vehicle_type, VehicleNameMaster.name)

    results = db.execute(query).scalars().all()

    # Group by vehicle type
    grouped = {}
    for item in results:
        vtype = item.vehicle_type
        if vtype not in grouped:
            grouped[vtype] = []
        grouped[vtype].append({
            "id": item.id,
            "name": item.name,
            "vehicle_type": item.vehicle_type,
            "is_custom": item.finance_id is not None
        })

    # Flatten to list for simple dropdown
    all_names = [{"id": item.id, "name": item.name, "vehicle_type": item.vehicle_type, "is_custom": item.finance_id is not None} for item in results]

    return {
        "status": 200,
        "data": all_names,
        "grouped": grouped
    }


@router.get("/vehicle_brands_stats")
def get_vehicle_brands_stats(
    finance_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """
    Get vehicle stats grouped by brand (vehicle_name).
    Returns: brand name, total count, unsold count, sold count, unsold amount, profit
    Profit is calculated using: sold_price - buy_price - expenses (paid_amount) - broker_commission
    """
    # Query to get basic stats per vehicle_name (brand)
    results = db.execute(
        select(
            ConsultingVehicle.vehicle_name,
            func.count(ConsultingVehicle.id).label("total_count"),
            func.sum(func.IF(ConsultingVehicle.status == "unsold", 1, 0)).label("unsold_count"),
            func.sum(func.IF(ConsultingVehicle.status == "sold", 1, 0)).label("sold_count"),
            func.sum(func.IF(ConsultingVehicle.status == "unsold", ConsultingVehicle.buy_price, 0)).label("unsold_amount"),
        )
        .where(ConsultingVehicle.finance_id == finance_id)
        .group_by(ConsultingVehicle.vehicle_name)
        .order_by(func.count(ConsultingVehicle.id).desc())
    ).all()

    data = []
    for row in results:
        # Calculate total profit for this brand using same formula as vehicle details
        sold_vehicles = db.execute(
            select(ConsultingVehicle)
            .where(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.vehicle_name == row.vehicle_name,
                ConsultingVehicle.status == "sold"
            )
        ).scalars().all()

        brand_profit = 0
        for v in sold_vehicles:
            if v.sold_price is not None:
                # Get total paid expenses for this vehicle
                total_expenses_paid = db.scalar(
                    select(func.coalesce(func.sum(VehicleExpense.paid_amount), 0))
                    .where(VehicleExpense.vehicle_id == v.id)
                ) or 0
                # Get total broker commission for this vehicle
                total_broker_commission = db.scalar(
                    select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
                    .where(
                        ConsultingBrokerCommission.vehicle_id == v.id,
                        ConsultingBrokerCommission.status.in_([CommissionStatus.pending, CommissionStatus.paid])
                    )
                ) or 0
                vehicle_profit = int(v.sold_price) - int(v.buy_price or 0) - int(total_expenses_paid) - int(total_broker_commission)
                brand_profit += vehicle_profit

        data.append({
            "vehicle_name": row.vehicle_name,
            "total_count": int(row.total_count or 0),
            "unsold_count": int(row.unsold_count or 0),
            "sold_count": int(row.sold_count or 0),
            "total_unsold_amount": int(row.unsold_amount or 0),
            "total_profit": brand_profit,
        })

    return {
        "status": 200,
        "data": data
    }


@router.get("/vehicles_by_brand")
def get_vehicles_by_brand(
    finance_id: int = Query(...),
    vehicle_name: str = Query(...),
    status: Optional[str] = Query(None),  # 'sold' or 'unsold'
    db: Session = Depends(get_db)
):
    """
    Get all vehicles for a specific brand (vehicle_name).
    Optionally filter by status (sold/unsold).
    Sorted by bought_date for unsold, sold_date for sold.
    """
    # Get basic stats for this brand (counts and unsold amount)
    stats_result = db.execute(
        select(
            func.count(ConsultingVehicle.id).label("total_count"),
            func.sum(func.IF(ConsultingVehicle.status == "unsold", 1, 0)).label("unsold_count"),
            func.sum(func.IF(ConsultingVehicle.status == "sold", 1, 0)).label("sold_count"),
            func.sum(func.IF(ConsultingVehicle.status == "unsold", ConsultingVehicle.buy_price, 0)).label("unsold_amount"),
        )
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.vehicle_name == vehicle_name
        )
    ).first()

    # Calculate total profit using same formula as individual vehicles:
    # profit = sold_price - buy_price - expenses (paid_amount) - broker_commission
    # Get all sold vehicles for this brand
    sold_vehicles = db.execute(
        select(ConsultingVehicle)
        .where(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.vehicle_name == vehicle_name,
            ConsultingVehicle.status == "sold"
        )
    ).scalars().all()

    total_profit = 0
    for v in sold_vehicles:
        if v.sold_price is not None:
            # Get total paid expenses for this vehicle
            total_expenses_paid = db.scalar(
                select(func.coalesce(func.sum(VehicleExpense.paid_amount), 0))
                .where(VehicleExpense.vehicle_id == v.id)
            ) or 0
            # Get total broker commission for this vehicle
            total_broker_commission = db.scalar(
                select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
                .where(
                    ConsultingBrokerCommission.vehicle_id == v.id,
                    ConsultingBrokerCommission.status.in_([CommissionStatus.pending, CommissionStatus.paid])
                )
            ) or 0
            vehicle_profit = int(v.sold_price) - int(v.buy_price or 0) - int(total_expenses_paid) - int(total_broker_commission)
            total_profit += vehicle_profit

    stats = {
        "total_count": int(stats_result.total_count or 0) if stats_result else 0,
        "unsold_count": int(stats_result.unsold_count or 0) if stats_result else 0,
        "sold_count": int(stats_result.sold_count or 0) if stats_result else 0,
        "total_unsold_amount": int(stats_result.unsold_amount or 0) if stats_result else 0,
        "total_profit": total_profit,
    }

    query = select(ConsultingVehicle).where(
        ConsultingVehicle.finance_id == finance_id,
        ConsultingVehicle.vehicle_name == vehicle_name
    )

    if status:
        query = query.where(ConsultingVehicle.status == status)
        if status == "sold":
            query = query.order_by(ConsultingVehicle.sold_date.desc())
        else:
            query = query.order_by(ConsultingVehicle.bought_date.desc())
    else:
        query = query.order_by(ConsultingVehicle.bought_date.desc())

    results = db.execute(query).scalars().all()

    data = []
    for v in results:
        # Generate presigned URLs for photos
        vehicle_pics = []
        if v.vehicle_pic:
            pic_ids = _ids_from_any(v.vehicle_pic)
            if pic_ids:
                doc_rows = db.execute(
                    select(AutoConsultingDoc).where(AutoConsultingDoc.id.in_(pic_ids))
                ).scalars().all()
                for doc in doc_rows:
                    key = _extract_key(doc.image_url)
                    if key:
                        try:
                            url = s3_client.generate_presigned_url(
                                "get_object",
                                Params={"Bucket": S3_BUCKET, "Key": key},
                                ExpiresIn=VIEW_TTL
                            )
                            vehicle_pics.append(url)
                        except:
                            pass

        # Calculate profit using same formula as vehicle details:
        # profit = sold_price - buy_price - total_expenses (paid_amount) - broker_commission
        calculated_profit = None
        if v.sold_price is not None:
            # Get total paid expenses for this vehicle
            total_expenses_paid = db.scalar(
                select(func.coalesce(func.sum(VehicleExpense.paid_amount), 0))
                .where(VehicleExpense.vehicle_id == v.id)
            ) or 0
            # Get total broker commission for this vehicle
            total_broker_commission = db.scalar(
                select(func.coalesce(func.sum(ConsultingBrokerCommission.commission_amount), 0))
                .where(
                    ConsultingBrokerCommission.vehicle_id == v.id,
                    ConsultingBrokerCommission.status.in_([CommissionStatus.pending, CommissionStatus.paid])
                )
            ) or 0
            calculated_profit = int(v.sold_price) - int(v.buy_price or 0) - int(total_expenses_paid) - int(total_broker_commission)

        data.append({
            "id": v.id,
            "vehicle_name": v.vehicle_name,
            "vehicle_model": v.vehicle_model,
            "vehicle_num": v.vehicle_num,
            "buy_price": int(v.buy_price or 0),
            "sold_price": int(v.sold_price or 0) if v.sold_price else None,
            "selling_price": int(v.selling_price or 0) if v.selling_price else None,
            "status": v.status,
            "bought_date": str(v.bought_date) if v.bought_date else None,
            "sold_date": str(v.sold_date) if v.sold_date else None,
            "profit": calculated_profit,
            "total_expenses": int(v.total_expenses or 0),
            "dealer_name": v.dealer_name,
            "vehicle_pics": vehicle_pics,
        })

    return {
        "status": 200,
        "data": data,
        "vehicle_name": vehicle_name,
        "stats": stats
    }


@router.get("/vehicles_for_share")
def get_vehicles_for_share(
    finance_id: int = Query(...),
    status: Optional[str] = Query("unsold"),
    max_price: Optional[int] = Query(None),
    vehicle_name: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Get vehicles for share selection modal.
    Returns simplified vehicle list with id, vehicle_num, vehicle_name, vehicle_model, selling_price, buy_price.
    Supports filtering by status, max_price (budget), and vehicle_name (brand).
    """
    conditions = [ConsultingVehicle.finance_id == finance_id]

    if status:
        conditions.append(ConsultingVehicle.status == status)

    if max_price:
        # Filter by selling_price if available, otherwise by buy_price
        conditions.append(
            or_(
                and_(
                    ConsultingVehicle.selling_price != None,
                    ConsultingVehicle.selling_price <= max_price
                ),
                and_(
                    ConsultingVehicle.selling_price == None,
                    ConsultingVehicle.buy_price <= max_price
                )
            )
        )

    if vehicle_name:
        conditions.append(ConsultingVehicle.vehicle_name == vehicle_name)

    query = select(ConsultingVehicle).where(and_(*conditions)).order_by(
        ConsultingVehicle.vehicle_name.asc(),
        ConsultingVehicle.bought_date.desc()
    )

    results = db.execute(query).scalars().all()

    data = []
    for v in results:
        data.append({
            "id": v.id,
            "vehicle_num": v.vehicle_num,
            "vehicle_name": v.vehicle_name,
            "vehicle_model": v.vehicle_model,
            "selling_price": int(v.selling_price or 0) if v.selling_price else None,
            "buy_price": int(v.buy_price or 0),
        })

    return {
        "status": 200,
        "data": data
    }


class AddVehicleNamePayload(BaseModel):
    finance_id: int
    name: str
    vehicle_type: str  # 'bike', 'scooter', 'electric', 'car'


@router.post("/vehicle_names")
def add_vehicle_name(
    payload: AddVehicleNamePayload,
    db: Session = Depends(get_db)
):
    """
    Add a new vehicle name for a specific finance.
    This creates a finance-specific name that only this finance can see.
    """
    # Check if name already exists for this finance or as common
    existing = db.execute(
        select(VehicleNameMaster).where(
            VehicleNameMaster.name == payload.name,
            or_(
                VehicleNameMaster.finance_id == None,
                VehicleNameMaster.finance_id == payload.finance_id
            )
        )
    ).scalar_one_or_none()

    if existing:
        return {
            "status": 200,
            "message": "Vehicle name already exists",
            "data": {
                "id": existing.id,
                "name": existing.name,
                "vehicle_type": existing.vehicle_type,
                "is_custom": existing.finance_id is not None
            }
        }

    # Create new finance-specific name
    new_name = VehicleNameMaster(
        name=payload.name,
        vehicle_type=payload.vehicle_type,
        finance_id=payload.finance_id
    )
    db.add(new_name)
    db.commit()
    db.refresh(new_name)

    return {
        "status": 200,
        "message": "Vehicle name added successfully",
        "data": {
            "id": new_name.id,
            "name": new_name.name,
            "vehicle_type": new_name.vehicle_type,
            "is_custom": True
        }
    }


@router.get("/vehicles_monthly_summary")
def get_vehicles_monthly_summary(
    finance_id: int = Query(...),
    type: str = Query(..., description="bought or sold"),
    db: Session = Depends(get_db)
):
    """
    Get month-wise summary of bought or sold vehicles.
    Returns list of months with count of vehicles bought/sold in each month.
    """
    if type == "bought":
        date_field = ConsultingVehicle.bought_date
    elif type == "sold":
        date_field = ConsultingVehicle.sold_date
        # For sold vehicles, filter only sold status
        status_filter = ConsultingVehicle.status == "sold"
    else:
        return {"status": 400, "detail": "type must be 'bought' or 'sold'"}

    # Build query to group by year-month
    query = (
        select(
            func.year(date_field).label("year"),
            func.month(date_field).label("month"),
            func.count(ConsultingVehicle.id).label("count"),
            func.sum(ConsultingVehicle.buy_price if type == "bought" else ConsultingVehicle.sold_price).label("total_amount")
        )
        .where(
            and_(
                ConsultingVehicle.finance_id == finance_id,
                date_field != None,
                ConsultingVehicle.status == "sold" if type == "sold" else True
            )
        )
        .group_by(func.year(date_field), func.month(date_field))
        .order_by(func.year(date_field).desc(), func.month(date_field).desc())
    )

    results = db.execute(query).all()

    data = []
    for row in results:
        month_name = date(row.year, row.month, 1).strftime("%B %Y")
        data.append({
            "year": row.year,
            "month": row.month,
            "month_name": month_name,
            "count": row.count,
            "total_amount": int(row.total_amount or 0)
        })

    return {
        "status": 200,
        "data": data
    }


@router.get("/vehicles_by_month")
def get_vehicles_by_month(
    finance_id: int = Query(...),
    type: str = Query(..., description="bought or sold"),
    year: int = Query(...),
    month: int = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db)
):
    """
    Get vehicles bought or sold in a specific month.
    Returns paginated list of vehicles.
    """
    if type == "bought":
        date_field = ConsultingVehicle.bought_date
    elif type == "sold":
        date_field = ConsultingVehicle.sold_date
    else:
        return {"status": 400, "detail": "type must be 'bought' or 'sold'"}

    # Build conditions
    conditions = [
        ConsultingVehicle.finance_id == finance_id,
        func.year(date_field) == year,
        func.month(date_field) == month
    ]

    if type == "sold":
        conditions.append(ConsultingVehicle.status == "sold")

    # Count total
    count_query = select(func.count(ConsultingVehicle.id)).where(and_(*conditions))
    total = db.execute(count_query).scalar() or 0

    # Get vehicles
    offset = (page - 1) * page_size
    query = (
        select(ConsultingVehicle)
        .where(and_(*conditions))
        .order_by(date_field.desc())
        .offset(offset)
        .limit(page_size)
    )

    results = db.execute(query).scalars().all()

    data = []
    for v in results:
        data.append({
            "id": v.id,
            "vehicle_num": v.vehicle_num,
            "vehicle_name": v.vehicle_name,
            "vehicle_model": v.vehicle_model,
            "buy_price": int(v.buy_price or 0),
            "sold_price": int(v.sold_price or 0) if v.sold_price else None,
            "profit": int(v.profit or 0) if v.profit else None,
            "bought_date": v.bought_date.isoformat() if v.bought_date else None,
            "sold_date": v.sold_date.isoformat() if v.sold_date else None,
            "status": v.status
        })

    return {
        "status": 200,
        "data": data,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_next": offset + len(data) < total
    }


# ==================== Settle Expense Endpoint ====================

class SettleExpenseIn(BaseModel):
    expense_id: int
    finance_id: int
    vehicle_id: int
    payment_status: str  # "unpaid" | "partial" | "paid"
    settle_amount: Optional[Decimal] = Decimal("0")
    paid_amount: Optional[Decimal] = None  # Total paid amount after this payment
    settle_date: Optional[date] = None  # Date of settlement (defaults to today if not provided)


@router.post("/settle_expense")
def settle_expense(
    payload: SettleExpenseIn,
    db: Session = Depends(get_db)
):
    """
    Settle a vehicle expense - update payment_status, paid_amount and record in ledger.
    Supports partial payments. Each payment adds to the ledger (not replaces).
    """
    # Get the expense
    expense = db.execute(
        select(VehicleExpense).where(
            VehicleExpense.id == payload.expense_id,
            VehicleExpense.vehicle_id == payload.vehicle_id
        )
    ).scalar_one_or_none()

    if not expense:
        return {"status": 404, "detail": "Expense not found"}

    # Get the vehicle details for ledger entry
    vehicle = db.execute(
        select(ConsultingVehicle).where(ConsultingVehicle.id == payload.vehicle_id)
    ).scalar_one_or_none()

    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    expense_total = int(expense.amount or 0)
    current_paid = int(expense.paid_amount or 0)
    amount_to_record = int(payload.settle_amount or 0)

    # Calculate new paid_amount (add to existing)
    if payload.paid_amount is not None:
        # User specified exact paid_amount
        new_paid = int(payload.paid_amount)
    else:
        # Add settle_amount to current paid
        new_paid = current_paid + amount_to_record

    # Use provided settle_date or default to today
    txn_date = payload.settle_date or date.today()

    # Determine status based on new paid amount
    if new_paid >= expense_total:
        new_status = "paid"
        expense.is_settled = True
        expense.settled_date = txn_date
    elif new_paid > 0:
        new_status = "partial"
        expense.is_settled = False
    else:
        new_status = "unpaid"
        expense.is_settled = False

    expense.paid_amount = new_paid
    expense.payment_status = new_status

    # Record payment in ledger if there's an amount to record
    # ALWAYS record each payment - don't skip based on ledger_recorded
    if amount_to_record > 0:
        ConsultingLedgerService.record_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=expense.id,
            vehicle_id=payload.vehicle_id,
            amount=amount_to_record,
            txn_date=txn_date,
            expense_type=expense.expense_type,
            vehicle_name=vehicle.vehicle_name or "",
            vehicle_num=vehicle.vehicle_num or "",
            vehicle_model=vehicle.vehicle_model or "",
            workshop_name=expense.workshop_name,
            db=db
        )
        expense.ledger_recorded = True

    # Recompute vehicle totals and profit after expense payment
    recompute_totals_and_profit(db, payload.vehicle_id)

    db.commit()

    remaining = max(0, expense_total - new_paid)
    return {
        "status": 200,
        "message": f"Payment of ₹{amount_to_record} recorded. Status: {new_status}",
        "expense_id": expense.id,
        "payment_status": expense.payment_status,
        "paid_amount": new_paid,
        "remaining": remaining,
        "is_settled": expense.is_settled,
        "ledger_recorded": expense.ledger_recorded
    }


# ==================== Edit Expense Endpoint ====================

class EditExpenseIn(BaseModel):
    expense_id: int
    finance_id: int
    vehicle_id: int
    expense_type: str
    amount: Decimal
    expense_date: date
    workshop_name: Optional[str] = None
    note: Optional[str] = None


@router.put("/edit_expense")
def edit_expense(
    payload: EditExpenseIn,
    db: Session = Depends(get_db)
):
    """
    Edit an existing vehicle expense.
    If expense was settled, reverts the ledger entry first then allows edit.
    After edit, the expense becomes unsettled (user must re-settle if needed).
    """
    # Get the expense
    expense = db.execute(
        select(VehicleExpense).where(
            VehicleExpense.id == payload.expense_id,
            VehicleExpense.vehicle_id == payload.vehicle_id
        )
    ).scalar_one_or_none()

    if not expense:
        return {"status": 404, "detail": "Expense not found"}

    # Get the vehicle to update total_expenses
    vehicle = db.execute(
        select(ConsultingVehicle).where(ConsultingVehicle.id == payload.vehicle_id)
    ).scalar_one_or_none()

    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    # If expense was settled, revert the ledger entry first
    if expense.ledger_recorded:
        # Revert the workshop payment from ledger
        paid_amount = int(expense.paid_amount or expense.amount or 0)
        ConsultingLedgerService.revert_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=expense.id,
            amount=paid_amount,
            db=db
        )
        # Reset settlement status since we're editing
        expense.is_settled = False
        expense.ledger_recorded = False
        expense.payment_status = "unpaid"
        expense.paid_amount = 0
        expense.settled_date = None

    # Calculate amount difference for total_expenses update
    old_amount = int(expense.amount or 0)
    new_amount = int(payload.amount)
    amount_diff = new_amount - old_amount

    # Update expense fields
    expense.expense_type = payload.expense_type
    expense.amount = new_amount
    expense.expense_date = payload.expense_date
    expense.workshop_name = payload.workshop_name
    expense.note = payload.note

    # Update vehicle total_expenses
    if amount_diff != 0:
        vehicle.total_expenses = (vehicle.total_expenses or 0) + amount_diff

    db.commit()

    return {
        "status": 200,
        "message": "Expense updated successfully",
        "expense_id": expense.id,
        "expense_type": expense.expense_type,
        "amount": int(expense.amount),
        "expense_date": str(expense.expense_date),
        "workshop_name": expense.workshop_name,
        "note": expense.note,
        "is_settled": expense.is_settled,
        "ledger_recorded": expense.ledger_recorded
    }


# ==================== Delete Expense Endpoint ====================

class DeleteExpenseIn(BaseModel):
    expense_id: int
    finance_id: int
    vehicle_id: int


@router.delete("/delete_expense")
def delete_expense(
    payload: DeleteExpenseIn,
    db: Session = Depends(get_db)
):
    """
    Delete a vehicle expense.
    If expense was settled, reverts the ledger entry first before deleting.
    """
    # Get the expense
    expense = db.execute(
        select(VehicleExpense).where(
            VehicleExpense.id == payload.expense_id,
            VehicleExpense.vehicle_id == payload.vehicle_id
        )
    ).scalar_one_or_none()

    if not expense:
        return {"status": 404, "detail": "Expense not found"}

    # Get the vehicle to update total_expenses
    vehicle = db.execute(
        select(ConsultingVehicle).where(ConsultingVehicle.id == payload.vehicle_id)
    ).scalar_one_or_none()

    # If expense was settled, revert the ledger entry first
    if expense.ledger_recorded:
        # Revert the workshop payment from ledger
        paid_amount = int(expense.paid_amount or expense.amount or 0)
        ConsultingLedgerService.revert_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=expense.id,
            amount=paid_amount,
            db=db
        )

    if vehicle:
        # Update vehicle total_expenses
        vehicle.total_expenses = (vehicle.total_expenses or 0) - int(expense.amount or 0)

    # Delete the expense
    db.delete(expense)
    db.commit()

    return {
        "status": 200,
        "message": "Expense deleted successfully"
    }


# ==================== Settle All Expenses Endpoint ====================

class SettleAllExpensesIn(BaseModel):
    finance_id: int
    vehicle_id: int


@router.post("/settle_all_expenses")
def settle_all_expenses(
    payload: SettleAllExpensesIn,
    db: Session = Depends(get_db)
):
    """
    Settle all unsettled expenses for a vehicle.
    Records all payments in the ledger.
    """
    # Get unsettled expenses
    expenses = db.execute(
        select(VehicleExpense).where(
            VehicleExpense.vehicle_id == payload.vehicle_id,
            VehicleExpense.is_settled == False
        )
    ).scalars().all()

    if not expenses:
        return {"status": 200, "message": "No pending expenses", "settled_count": 0}

    # Get the vehicle details for ledger entries
    vehicle = db.execute(
        select(ConsultingVehicle).where(ConsultingVehicle.id == payload.vehicle_id)
    ).scalar_one_or_none()

    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    settled_count = 0
    total_amount = 0

    for expense in expenses:
        amount_to_pay = int(expense.amount or 0) - int(expense.paid_amount or 0)
        if amount_to_pay <= 0:
            continue

        # Update expense
        expense.payment_status = "paid"
        expense.paid_amount = int(expense.amount)
        expense.is_settled = True
        expense.settled_date = date.today()
        expense.ledger_recorded = True

        # Record in ledger
        ConsultingLedgerService.record_workshop_payment(
            finance_id=payload.finance_id,
            expense_id=expense.id,
            vehicle_id=payload.vehicle_id,
            amount=amount_to_pay,
            txn_date=date.today(),
            expense_type=expense.expense_type,
            vehicle_name=vehicle.vehicle_name or "",
            vehicle_num=vehicle.vehicle_num or "",
            vehicle_model=vehicle.vehicle_model or "",
            workshop_name=expense.workshop_name,
            db=db
        )

        settled_count += 1
        total_amount += amount_to_pay

    # Recompute vehicle totals and profit after settling all expenses
    recompute_totals_and_profit(db, payload.vehicle_id)

    db.commit()

    return {
        "status": 200,
        "message": f"Settled {settled_count} expenses",
        "settled_count": settled_count,
        "total_amount": total_amount
    }


# ==================== Delete Vehicle Endpoint ====================

class DeleteVehicleIn(BaseModel):
    vehicle_id: int
    finance_id: int


@router.delete("/delete_vehicle")
def delete_vehicle(
    payload: DeleteVehicleIn,
    db: Session = Depends(get_db)
):
    """
    Delete a vehicle and all related data (expenses, photos, documents).
    Reverts all ledger transactions related to this vehicle.

    Reversal logic:
    - Settled expenses (workshop_payments): money went OUT, reversal adds back IN
    - Vehicle sold: money came IN, reversal takes back OUT
    - Dealer payment: money went OUT, reversal adds back IN
    - Vehicle bought: money went OUT, reversal adds back IN
    """
    # Get the vehicle
    vehicle = db.execute(
        select(ConsultingVehicle).where(
            ConsultingVehicle.id == payload.vehicle_id,
            ConsultingVehicle.finance_id == payload.finance_id
        )
    ).scalar_one_or_none()

    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    finance_id = payload.finance_id
    vehicle_id = payload.vehicle_id

    print(f"\n=== DELETE VEHICLE START ===")
    print(f"Vehicle: {vehicle.vehicle_name} ({vehicle.vehicle_num})")
    print(f"Buy price: {vehicle.buy_price}, Dealer paid: {vehicle.dealer_paid}, Dealer ledger amount: {vehicle.dealer_ledger_amount}")
    print(f"Status: {vehicle.status}, Sold price: {vehicle.sold_price}")

    # 1. Revert all settled expense ledger entries (workshop payments)
    settled_expenses = db.execute(
        select(VehicleExpense).where(
            VehicleExpense.vehicle_id == vehicle_id,
            VehicleExpense.ledger_recorded == True
        )
    ).scalars().all()

    total_expenses_reverted = 0
    for expense in settled_expenses:
        paid_amount = int(expense.paid_amount or expense.amount or 0)
        if paid_amount > 0:
            print(f"Reverting workshop_payment: expense_id={expense.id}, amount={paid_amount}")
            ConsultingLedgerService.revert_workshop_payment(
                finance_id=finance_id,
                expense_id=expense.id,
                amount=paid_amount,
                db=db
            )
            total_expenses_reverted += paid_amount

    print(f"Total expenses reverted: {total_expenses_reverted}")

    # 2. Delete all expenses for this vehicle
    db.query(VehicleExpense).filter(VehicleExpense.vehicle_id == vehicle_id).delete(synchronize_session=False)

    # 3. Delete all photos for this vehicle
    db.query(VehiclePhoto).filter(VehiclePhoto.vehicle_id == vehicle_id).delete(synchronize_session=False)

    # 4. Delete all documents for this vehicle
    db.query(VehicleDocument).filter(VehicleDocument.vehicle_id == vehicle_id).delete(synchronize_session=False)

    # 5. Revert vehicle sold transaction if vehicle was sold
    if vehicle.status == "sold" and vehicle.sold_price:
        sold_amount = int(vehicle.sold_price or 0)
        if sold_amount > 0:
            print(f"Reverting vehicle_sold: amount={sold_amount}")
            ConsultingLedgerService.revert_vehicle_sold(
                finance_id=finance_id,
                vehicle_id=vehicle_id,
                amount=sold_amount,
                db=db
            )

    # 6. Revert ALL dealer payment ledger entries for this vehicle
    # All dealer payments (creation or settlement) use source="vehicle_bought"
    # revert_vehicle_bought will find ALL entries and revert them
    print(f"Reverting all dealer payments for vehicle (source=vehicle_bought)")
    ConsultingLedgerService.revert_vehicle_bought(
        finance_id=finance_id,
        vehicle_id=vehicle_id,
        amount=0,  # Ignored - function calculates actual from entries
        db=db
    )

    # 7. Revert and delete broker commissions for this vehicle
    broker_commissions = db.execute(
        select(ConsultingBrokerCommission).where(
            ConsultingBrokerCommission.vehicle_id == vehicle_id,
            ConsultingBrokerCommission.finance_id == finance_id
        )
    ).scalars().all()

    total_broker_reverted = 0
    for commission in broker_commissions:
        # Only revert ledger if commission was paid (has ledger entries)
        if commission.status == CommissionStatus.paid and commission.ledger_amount > 0:
            paid_amount = int(commission.ledger_amount or commission.paid_amount or 0)
            print(f"Reverting broker_commission: commission_id={commission.id}, amount={paid_amount}")
            ConsultingLedgerService.revert_broker_commission_payment(
                finance_id=finance_id,
                commission_id=commission.id,
                amount=paid_amount,
                db=db
            )
            total_broker_reverted += paid_amount

    print(f"Total broker commissions reverted: {total_broker_reverted}")

    # Delete all broker commissions for this vehicle
    db.query(ConsultingBrokerCommission).filter(
        ConsultingBrokerCommission.vehicle_id == vehicle_id
    ).delete(synchronize_session=False)

    # 8. Finally delete the vehicle
    db.delete(vehicle)
    db.commit()

    print(f"=== DELETE VEHICLE COMPLETE ===\n")

    return {
        "status": 200,
        "message": "Vehicle and all related data deleted successfully"
    }


# ════════════════════════════════════════════════════════════════════════════════
# EXPENSE BILLS MANAGEMENT
# ════════════════════════════════════════════════════════════════════════════════

class AddExpenseBillsIn(BaseModel):
    vehicle_id: int
    finance_id: int
    expense_pic_ids: List[int]  # Document IDs to add


class DeleteExpenseBillIn(BaseModel):
    vehicle_id: int
    finance_id: int
    expense_pic_id: int  # Document ID to remove


@router.post("/add_expense_bills")
async def add_expense_bills(
    payload: AddExpenseBillsIn,
    db: Session = Depends(get_db)
):
    """Add expense bill images to a vehicle (max 5 total)."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing expense pics
    existing_pics = vehicle.expense_pic or []
    if not isinstance(existing_pics, list):
        existing_pics = []

    # Check max limit (5)
    new_total = len(existing_pics) + len(payload.expense_pic_ids)
    if new_total > 5:
        return {"status": 400, "detail": f"Maximum 5 expense bills allowed. Currently have {len(existing_pics)}."}

    # Append new pics
    vehicle.expense_pic = existing_pics + payload.expense_pic_ids
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    expense_pic_ids = vehicle.expense_pic or []
    updated_pics = _presigned_list_for_doc_ids(db, expense_pic_ids)

    return {
        "status": 200,
        "message": f"Added {len(payload.expense_pic_ids)} expense bill(s)",
        "expense_pics": updated_pics,
        "expense_pic_ids": expense_pic_ids,
        "total_count": len(expense_pic_ids)
    }


@router.post("/delete_expense_bill")
async def delete_expense_bill(
    payload: DeleteExpenseBillIn,
    db: Session = Depends(get_db)
):
    """Remove an expense bill image from a vehicle."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing expense pics
    existing_pics = vehicle.expense_pic or []
    if not isinstance(existing_pics, list):
        existing_pics = []

    # Check if the pic exists
    if payload.expense_pic_id not in existing_pics:
        return {"status": 404, "detail": "Expense bill not found"}

    # Remove the pic - create NEW list so SQLAlchemy detects the change
    updated_pics_list = [pic for pic in existing_pics if pic != payload.expense_pic_id]
    vehicle.expense_pic = updated_pics_list if updated_pics_list else None
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    expense_pic_ids = vehicle.expense_pic or []
    updated_pics = _presigned_list_for_doc_ids(db, expense_pic_ids)

    return {
        "status": 200,
        "message": "Expense bill removed",
        "expense_pics": updated_pics,
        "expense_pic_ids": expense_pic_ids,
        "total_count": len(expense_pic_ids)
    }


# ════════════════════════════════════════════════════════════════════════════════
# VEHICLE & DOCUMENT PICS MANAGEMENT
# ════════════════════════════════════════════════════════════════════════════════

class AddVehiclePicsIn(BaseModel):
    vehicle_id: int
    finance_id: int
    pic_ids: List[int]  # Document IDs to add


class AddDocPicsIn(BaseModel):
    vehicle_id: int
    finance_id: int
    doc_ids: List[int]  # Document IDs to add


@router.post("/add_vehicle_pics")
async def add_vehicle_pics(
    payload: AddVehiclePicsIn,
    db: Session = Depends(get_db)
):
    """Add vehicle photos to a vehicle (max 5 total)."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing vehicle pics
    existing_pics = vehicle.vehicle_pic or []
    if not isinstance(existing_pics, list):
        existing_pics = []

    # Check max limit (5)
    new_total = len(existing_pics) + len(payload.pic_ids)
    if new_total > 5:
        return {"status": 400, "detail": f"Maximum 5 vehicle photos allowed. Currently have {len(existing_pics)}."}

    # Append new pics - create new list for SQLAlchemy detection
    vehicle.vehicle_pic = list(existing_pics) + payload.pic_ids
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    vehicle_pic_ids = vehicle.vehicle_pic or []
    updated_pics = _presigned_list_for_doc_ids(db, vehicle_pic_ids)

    return {
        "status": 200,
        "message": f"Added {len(payload.pic_ids)} vehicle photo(s)",
        "vehicle_pics": updated_pics,
        "vehicle_pic_ids": vehicle_pic_ids,
        "total_count": len(vehicle_pic_ids)
    }


@router.post("/add_doc_pics")
async def add_doc_pics(
    payload: AddDocPicsIn,
    db: Session = Depends(get_db)
):
    """Add document photos to a vehicle (max 5 total)."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing doc pics
    existing_docs = vehicle.vehicle_doc or []
    if not isinstance(existing_docs, list):
        existing_docs = []

    # Check max limit (5)
    new_total = len(existing_docs) + len(payload.doc_ids)
    if new_total > 5:
        return {"status": 400, "detail": f"Maximum 5 document photos allowed. Currently have {len(existing_docs)}."}

    # Append new docs - create new list for SQLAlchemy detection
    vehicle.vehicle_doc = list(existing_docs) + payload.doc_ids
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    doc_pic_ids = vehicle.vehicle_doc or []
    updated_docs = _presigned_list_for_doc_ids(db, doc_pic_ids)

    return {
        "status": 200,
        "message": f"Added {len(payload.doc_ids)} document photo(s)",
        "doc_pics": updated_docs,
        "doc_pic_ids": doc_pic_ids,
        "total_count": len(doc_pic_ids)
    }


class DeleteVehiclePicIn(BaseModel):
    vehicle_id: int
    finance_id: int
    pic_id: int  # Document ID to remove


class DeleteDocPicIn(BaseModel):
    vehicle_id: int
    finance_id: int
    doc_id: int  # Document ID to remove


@router.post("/delete_vehicle_pic")
async def delete_vehicle_pic(
    payload: DeleteVehiclePicIn,
    db: Session = Depends(get_db)
):
    """Remove a vehicle photo from a vehicle."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing vehicle pics
    existing_pics = vehicle.vehicle_pic or []
    if not isinstance(existing_pics, list):
        existing_pics = []

    # Check if the pic exists
    if payload.pic_id not in existing_pics:
        return {"status": 404, "detail": "Vehicle photo not found"}

    # Remove the pic - create NEW list so SQLAlchemy detects the change
    updated_pics_list = [pic for pic in existing_pics if pic != payload.pic_id]
    vehicle.vehicle_pic = updated_pics_list if updated_pics_list else None
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    vehicle_pic_ids = vehicle.vehicle_pic or []
    updated_pics = _presigned_list_for_doc_ids(db, vehicle_pic_ids)

    return {
        "status": 200,
        "message": "Vehicle photo removed",
        "vehicle_pics": updated_pics,
        "vehicle_pic_ids": vehicle_pic_ids,
        "total_count": len(vehicle_pic_ids)
    }


@router.post("/delete_doc_pic")
async def delete_doc_pic(
    payload: DeleteDocPicIn,
    db: Session = Depends(get_db)
):
    """Remove a document photo from a vehicle."""
    vehicle = db.get(ConsultingVehicle, payload.vehicle_id)
    if not vehicle:
        return {"status": 404, "detail": "Vehicle not found"}

    if vehicle.finance_id != payload.finance_id:
        return {"status": 403, "detail": "Unauthorized"}

    # Get existing doc pics
    existing_docs = vehicle.vehicle_doc or []
    if not isinstance(existing_docs, list):
        existing_docs = []

    # Check if the doc exists
    if payload.doc_id not in existing_docs:
        return {"status": 404, "detail": "Document photo not found"}

    # Remove the doc - create NEW list so SQLAlchemy detects the change
    updated_docs_list = [doc for doc in existing_docs if doc != payload.doc_id]
    vehicle.vehicle_doc = updated_docs_list if updated_docs_list else None
    db.commit()
    db.refresh(vehicle)

    # Return updated list with presigned URLs and IDs
    doc_pic_ids = vehicle.vehicle_doc or []
    updated_docs = _presigned_list_for_doc_ids(db, doc_pic_ids)

    return {
        "status": 200,
        "message": "Document photo removed",
        "doc_pics": updated_docs,
        "doc_pic_ids": doc_pic_ids,
        "total_count": len(doc_pic_ids)
    }
