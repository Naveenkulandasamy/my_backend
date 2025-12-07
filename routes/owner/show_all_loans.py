# loan_list_api.py
from __future__ import annotations

import json, re
import logging
from typing import List, Optional
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from fastapi import APIRouter, Depends, HTTPException, Query, Request
import os
from pydantic import BaseModel
import base64, hmac, hashlib, time
from utils.security import SECRET_KEY
from sqlalchemy import select, func, or_, literal, case
from sqlalchemy.orm import Session, joinedload

from database import get_db
from models import (
    Customer, Attachment,
    Loan, LoanStatus, LoanSchedule,
    Vehicle, AutoConsultingDoc, ReHpTracking, Finance
)

router    = APIRouter(prefix="/loan_list", tags=["LoanList"])
logger = logging.getLogger("routes.owner.show_all_loans")
PAGE_SIZE = 15

@router.get("/risky_loans")
async def get_risky_loans(
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Get risky loans in same format as main API"""
    try:
        # Use the same logic as main API but only for risky loans
        customers_with_risky = (
            db.query(Customer.customer_id, Customer.hp_id, Customer.full_name)
            .join(Loan, Loan.customer_id == Customer.customer_id)
            .filter(
                Customer.finance_id == finance_id,
                Loan.status == LoanStatus.risky
            )
            .distinct()
            .order_by(Customer.hp_id.desc())
            .all()
        )

        if not customers_with_risky:
            return {"status": 200, "data": []}

        cust_ids = [r.customer_id for r in customers_with_risky]

        # Get loans with full data structure
        raw_loans = (
            db.query(Loan)
            .join(Customer, Customer.customer_id == Loan.customer_id)
            .options(joinedload(Loan.customer).joinedload(Customer.photo))
            .filter(
                Customer.customer_id.in_(cust_ids),
                Loan.status == LoanStatus.risky
            )
            .order_by(Loan.loan_id.desc())
            .all()
        )

        # Get vehicle data
        vehicle_ids = []
        for customer in customers_with_risky:
            cust = db.query(Customer).filter_by(customer_id=customer.customer_id).first()
            if cust and cust.vehicle_id:
                vid_list = _ids_from_any(cust.vehicle_id)
                vehicle_ids.extend(vid_list)

        vehicles = db.query(Vehicle).filter(Vehicle.vehicle_id.in_(vehicle_ids)).all() if vehicle_ids else []
        veh_map = {v.vehicle_id: v for v in vehicles}

        # Build result in same format as main API
        result = []
        for loan in raw_loans:
            cust = loan.customer
            client_pic_urls = _presigned_list_for_doc_ids(db, _ids_from_any(loan.client_pic))
            vid_list = _ids_from_any(cust.vehicle_id)
            veh_objs = [veh_map[v] for v in vid_list if v in veh_map]

            vehicles_list = []
            veh_first = None
            for v in veh_objs:
                vdata = {
                    "vehicle_no": v.registration_no,
                    "vehicle_name": v.vehicle_name,
                    "vehicle_type": v.vehicle_type,
                    "vehicle_model": v.vehicle_model,
                }
                vehicles_list.append(vdata)
                if not veh_first:
                    veh_first = {
                        "vehicle_id": v.vehicle_id,
                        "vehicle_model": v.vehicle_model,
                        "est_value": 0.0,
                        "photo_id": None,
                        "owner": 1,
                        "veh_photo_id": None,
                        "customer_id": v.customer_id,
                        "vehicle_name": v.vehicle_name,
                        "registration_no": v.registration_no,
                        "vehicle_type": v.vehicle_type,
                        "colour": "Not specified",
                        "rc_photo_id": None,
                    }

            result.append({
                "profile_pic": client_pic_urls,
                "full_name": cust.full_name,
                "hp_id": cust.hp_id,
                "loan_date": loan.created_at.strftime("%Y-%m-%d") if loan.created_at else "",
                "loan_id": loan.loan_id,
                "dc": float(loan.dc or 0),
                "loan_amount": float(loan.loan_amount),
                "status": loan.status.value,
                "customer_id": loan.customer_id,
                "binding": loan.interest_only or False,
                "rehp": False,
                "vehicles": vehicles_list,
                "_veh_first": veh_first,
            })

        return {
            "status": 200,
            "data": result
        }

    except Exception as e:
        return {
            "status": 500,
            "error": str(e),
            "data": []
        }

SORT_OPTIONS = {
    "hp_desc", "hp_asc",
    "name_asc", "name_desc",
    "vehtype_asc", "vehtype_desc",
    "vehmodel_asc", "vehmodel_desc",
    "amt_high", "amt_low",
    "status_asc", "status_desc",
}
_STATUS_RANK = {
    LoanStatus.pending.value:   1,
    LoanStatus.active.value:    2,
    LoanStatus.risky.value:     3,
    LoanStatus.closed.value:    4,
    LoanStatus.seized.value:    5,
    LoanStatus.mortgaged.value: 6,
}

# --- S3 Configuration ---
VIEW_TTL = 900
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")

s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)

def _extract_key(image_url: str | None) -> str | None:
    if not image_url:
        return None
    s = image_url.strip()
    if s.startswith("http://") or s.startswith("https://"):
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

def _ids_from_any(x) -> list[int]:
    if x is None:
        return []
    if isinstance(x, int):
        return [x]
    if isinstance(x, (list, tuple, set)):
        out = []
        for v in x:
            try:
                out.append(int(v))
            except Exception:
                pass
        return out
    if isinstance(x, dict):
        if "ids" in x and isinstance(x["ids"], (list, tuple, set)):
            return _ids_from_any(x["ids"])
        out = []
        for v in x.values():
            try:
                out.append(int(v))
            except Exception:
                pass
        return out
    if isinstance(x, str):
        s = x.strip()
        if not s:
            return []
        if s.startswith("[") or s.startswith("{"):
            try:
                return _ids_from_any(json.loads(s))
            except Exception:
                return []
        parts = [p.strip() for p in s.split(",") if p.strip()]
        out = []
        for p in parts:
            try:
                out.append(int(p))
            except Exception:
                pass
        return out
    return []

def _build_key_from_doc(doc: AutoConsultingDoc) -> str | None:
    raw = _extract_key(doc.image_url)
    if not raw:
        return None
    # If key already has path, keep it; otherwise, best effort
    if "/" in raw:
        return raw
    return raw

def _presigned_list_for_doc_ids(db: Session, ids: list[int]) -> list[str]:
    if not ids:
        return []
    docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
    by_id = {d.id: d for d in docs}
    out: list[str] = []
    for i in ids:  # preserve input order
        d = by_id.get(i)
        if not d:
            continue
        key = _build_key_from_doc(d)
        u = _presign_get(key)
        if u:
            out.append(u)
    return out

def parse_ids(raw) -> List[int]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [int(x) for x in raw if str(x).isdigit()]
    try:
        return [int(x) for x in json.loads(raw)]
    except Exception:
        return []

def veh_year(model: str | None) -> int:
    m = re.search(r"(19|20)\d{2}", model or "")
    return int(m.group()) if m else 0

def hp_id_sort_key(hp_id: str | int) -> tuple:
    """
    Ordering rule:
      1) pure integers: 1, 2, ..., 50
      2) integer+letters: 50A, 50B  (immediately after 50 in A..Z order)
      3) letters+integer: A1, A2, B1, ...
      4) anything else (stable but last)
    """
    if hp_id is None:
        return (9, 0, 0, "")
    s = str(hp_id).strip()
    if not s:
        return (9, 0, 0, "")

    if s.isdigit():
        return (0, int(s), 0, "")

    m = re.match(r"^(\d+)([A-Za-z]+)$", s)
    if m:
        num, suf = m.groups()
        # sub_order A=1, B=2...
        sub = ord(suf[0].upper()) - ord("A") + 1
        return (0, int(num), sub, suf.upper())

    m = re.match(r"^([A-Za-z]+)(\d+)$", s)
    if m:
        pre, num = m.groups()
        pre_ord = ord(pre[0].upper()) - ord("A") + 1000
        return (1, pre_ord, int(num), "")

    return (2, 9999, 0, s.upper())

@router.get("/all_loans")
async def list_loans(
    finance_id: int = Query(...),
    search:      str | None = Query(None),
    after_hp_id: str | None = Query(None),
    after_customer_id: int | None = Query(None),
    offset: int = Query(0, ge=0),
    sort:        str = Query("hp_desc"),
    veh_type:    str | None = Query(None),
    loan_status: str | None = Query(None),
    db:          Session = Depends(get_db),
):
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and getattr(finance, "name", None) else "Unknown"
    logger.info(
        "LOANS: list request finance_id=%s finance_name=%s sort=%s search=%s offset=%s veh_type=%s loan_status=%s",
        finance_id,
        finance_name,
        sort,
        (search or "")[:100],
        offset,
        veh_type or "",
        loan_status or "",
    )

    try:
        if sort not in SORT_OPTIONS:
            raise HTTPException(status_code=400, detail=f"sort must be one of {sorted(SORT_OPTIONS)}")
        if loan_status and loan_status not in _STATUS_RANK:
            raise HTTPException(status_code=400, detail=f"loan_status must be one of {_STATUS_RANK.keys()}")

        # -------------------- STEP 1: Base customer set (NO HP cursor filters here) --------------------
        cust_sel = (
            select(Customer.customer_id, Customer.hp_id, Customer.full_name)
            .where(Customer.finance_id == finance_id)
        )

        # Vehicle type filter
        if veh_type:
            veh_type_lc = veh_type.lower()
            cust_sel = cust_sel.where(
                select(literal(1)).select_from(Vehicle)
                .where(
                    Vehicle.customer_id == Customer.customer_id,
                    func.lower(Vehicle.vehicle_type) == veh_type_lc,
                ).exists()
            )

        # Search
        if search and search.strip():
            raw = search.strip()
            compact = raw.replace(" ", "").lower()
            like_txt = f"%{raw}%"
            conds = [Customer.full_name.ilike(like_txt), Customer.hp_id.ilike(like_txt), Customer.hp_id == raw]
            if re.search(r"\d", raw):
                digits = "".join(filter(str.isdigit, raw))
                if digits:
                    conds.append(Customer.hp_id.like(f"%{digits}%"))
            conds.append(
                select(literal(1)).select_from(Vehicle)
                .where(
                    Vehicle.customer_id == Customer.customer_id,
                    func.lower(func.replace(Vehicle.registration_no, " ", "")).like(f"%{compact}%"),
                ).exists()
            )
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
            cust_sel = cust_sel.where(or_(*conds))

        all_cust_rows = db.execute(cust_sel).all()
        if not all_cust_rows:
            return {
                "status": 200,
                "data": [],
                "vehicle_stats": [],
                "loan_summary": {"loan_count": 0, "total_amount": 0.0, "active_amount": 0.0},
                "active_status_data": {
                    "active_loans_count": 0,
                    "active_loans_total_amount": 0.0,
                    "active_remaining_principal": 0.0,
                },
                "next_after_hp_id": None,
                "next_after_customer_id": None,
                "next_offset": None,
                "has_more": False,
            }

        # -------------------- STEP 2: Determine page customer_ids by sort --------------------
        def _cust_tiebreak_tuple(row):
            # stable fallback
            return (hp_id_sort_key(row.hp_id), row.customer_id)

        if sort in {"hp_asc", "hp_desc"}:
            # Full in-memory HP sort; apply cursor AFTER sorting (single source of truth)
            sorted_customers = sorted(all_cust_rows, key=lambda r: _cust_tiebreak_tuple(r))
            if sort == "hp_desc":
                sorted_customers = list(reversed(sorted_customers))

            start_idx = 0
            if after_hp_id is not None and after_customer_id is not None:
                # find the first index strictly after (hp_id, customer_id)
                for i, r in enumerate(sorted_customers):
                    if str(r.hp_id) == str(after_hp_id) and int(r.customer_id) == int(after_customer_id):
                        start_idx = i + 1
                        break

            page_customers = sorted_customers[start_idx : start_idx + PAGE_SIZE]
            has_more = (start_idx + PAGE_SIZE) < len(sorted_customers)
        else:
            # For non-HP sorts, we need the latest loan per customer to sort properly
            page_customers = all_cust_rows  # we’ll map to loans first, then sort/paginate
            has_more = False  # will be set later based on offset slicing

        cust_ids_for_load = [r.customer_id for r in page_customers] if sort in {"hp_asc", "hp_desc"} else [r.customer_id for r in all_cust_rows]

        # -------------------- STEP 3: Latest loan per customer (apply loan_status if present) ----------
        loan_filters = []
        if loan_status:
            loan_filters.append(Loan.status == LoanStatus(loan_status))

        # When filtering by loan_status, get ALL customers first (ignore pagination for filtered queries)
        if loan_status:
            # Get all customers that have loans with the specified status
            customers_with_status = (
                db.query(Customer.customer_id, Customer.hp_id, Customer.full_name)
                .join(Loan, Loan.customer_id == Customer.customer_id)
                .filter(
                    Customer.finance_id == finance_id,
                    Loan.status == LoanStatus(loan_status)
                )
                .distinct()
                .order_by(Customer.hp_id.desc())
                .all()
            )
            cust_ids_for_load = [r.customer_id for r in customers_with_status]
            all_cust_rows = customers_with_status
            # Override pagination settings for filtered queries
            page_customers = customers_with_status

        raw_loans = (
            db.query(Loan)
            .join(Customer, Customer.customer_id == Loan.customer_id)
            .options(joinedload(Loan.customer).joinedload(Customer.photo))
            .filter(Customer.customer_id.in_(cust_ids_for_load), *loan_filters)
            .order_by(Loan.loan_id.desc())
            .all()
        )

        latest_loan: dict[int, Loan] = {}
        for ln in raw_loans:  # newest → oldest
            latest_loan.setdefault(ln.customer_id, ln)

        # Determine which customers to return this page
        if sort in {"hp_asc", "hp_desc"}:
            loans = [latest_loan[cid] for cid in [r.customer_id for r in page_customers] if cid in latest_loan]
        else:
            loans = [latest_loan[cid] for cid in [r.customer_id for r in all_cust_rows] if cid in latest_loan]

        if not loans:
            return {
                "status": 200,
                "data": [],
                "vehicle_stats": [],
                "loan_summary": {"loan_count": 0, "total_amount": 0.0, "active_amount": 0.0},
                "active_status_data": {
                    "active_loans_count": 0,
                    "active_loans_total_amount": 0.0,
                    "active_remaining_principal": 0.0,
                },
                "next_after_hp_id": None,
                "next_after_customer_id": None,
                "next_offset": None,
                "has_more": False,
            }

        # -------------------- STEP 4: Vehicles map for all loans in consideration ---------------------
        all_vids = {vid for ln in loans for vid in parse_ids(ln.customer.vehicle_id)}
        veh_map = {v.vehicle_id: v for v in db.query(Vehicle).filter(Vehicle.vehicle_id.in_(all_vids)).all()}

        # Batch query for rehp data to avoid N+1 queries
        all_loan_ids = [ln.loan_id for ln in loans]
        rehp_records = db.query(ReHpTracking).filter(ReHpTracking.loan_id.in_(all_loan_ids)).all()
        rehp_loan_ids = {r.loan_id for r in rehp_records}

        # -------------------- STEP 5: Assemble rows ---------------------------------------------------
        rows = []
        vehicle_bucket: dict[str, int] = {}
        total_loan_amt  = 0.0
        active_amt      = 0.0

        for ln in loans:
            cust = ln.customer
            client_pic_urls = _presigned_list_for_doc_ids(db, _ids_from_any(ln.client_pic))
            vid_list = parse_ids(cust.vehicle_id)
            veh_objs = [veh_map[v] for v in vid_list if v in veh_map]

            if veh_objs:
                vehicle_bucket[veh_objs[0].vehicle_name] = vehicle_bucket.get(veh_objs[0].vehicle_name, 0) + 1
            total_loan_amt += float(ln.loan_amount or 0)
            if ln.status == LoanStatus.active:
                active_amt += float(ln.loan_amount or 0)

            # Check if loan is binding (interest_only)
            is_binding_loan = getattr(ln, "interest_only", False)

            # Check if loan is rehp (using batch data)
            is_rehp_loan = ln.loan_id in rehp_loan_ids

            rows.append({
                "profile_pic": client_pic_urls,
                "full_name":   cust.full_name,
                "hp_id":       cust.hp_id,
                "loan_date":   ln.balloon_date,
                "loan_id":     ln.loan_id,
                "dc":          float(ln.dc or 0),
                "loan_amount": float(ln.loan_amount or 0),
                "status":      ln.status.value,
                "customer_id": ln.customer_id,
                "binding":     is_binding_loan,
                "rehp":        is_rehp_loan,
                "vehicles": [
                    {
                        "vehicle_no":    v.registration_no,
                        "vehicle_name":  v.vehicle_name,
                        "vehicle_type":  v.vehicle_type,
                        "vehicle_model": v.vehicle_model,
                    } for v in veh_objs
                ],
                "_veh_first": veh_objs[0] if veh_objs else None,
            })

        # -------------------- STEP 6: Sort + paginate rows -------------------------------------------
        def _hp_tuple_from_row(r):
            return (hp_id_sort_key(r["hp_id"]), r["customer_id"])

        if sort in {"hp_asc", "hp_desc"}:
            # rows must follow page_customers order; enforce HP order again for absolute safety
            rows = sorted(rows, key=_hp_tuple_from_row)
            if sort == "hp_desc":
                rows = list(reversed(rows))
            # already paginated by customers; if some customers had no loans (filtered by status),
            # top up to PAGE_SIZE using later customers:
            if len(rows) < PAGE_SIZE:
                # try to fetch additional customers beyond current page to fill PAGE_SIZE
                # build a set of already included customer_ids
                included = {r["customer_id"] for r in rows}
                sorted_customers = sorted(all_cust_rows, key=lambda r: _cust_tiebreak_tuple(r))
                if sort == "hp_desc":
                    sorted_customers = list(reversed(sorted_customers))
                # find starting index
                start_idx = 0
                if after_hp_id is not None and after_customer_id is not None:
                    for i, r in enumerate(sorted_customers):
                        if str(r.hp_id) == str(after_hp_id) and int(r.customer_id) == int(after_customer_id):
                            start_idx = i + 1
                            break
                # walk forward and add more if their latest loan passes filters
                for r in sorted_customers[start_idx + len(page_customers):]:
                    cid = r.customer_id
                    ln = latest_loan.get(cid)
                    if not ln:
                        continue
                    if loan_status and ln.status != LoanStatus(loan_status):
                        continue
                    # build row
                    if cid in included:
                        continue
                    cust = ln.customer
                    client_pic_urls = _presigned_list_for_doc_ids(db, _ids_from_any(ln.client_pic))
                    vid_list = parse_ids(cust.vehicle_id)
                    veh_objs = [veh_map[v] for v in vid_list if v in veh_map]

                    # Check if loan is binding (interest_only)
                    is_binding_loan = getattr(ln, "interest_only", False)

                    # Check if loan is rehp (using batch data)
                    is_rehp_loan = ln.loan_id in rehp_loan_ids

                    rows.append({
                        "profile_pic": client_pic_urls,
                        "full_name":   cust.full_name,
                        "hp_id":       cust.hp_id,
                        "loan_date":   ln.balloon_date,
                        "loan_id":     ln.loan_id,
                        "dc":          float(ln.dc or 0),
                        "loan_amount": float(ln.loan_amount or 0),
                        "status":      ln.status.value,
                        "customer_id": cid,
                        "binding":     is_binding_loan,
                        "rehp":        is_rehp_loan,
                        "vehicles": [
                            {
                                "vehicle_no":    v.registration_no,
                                "vehicle_name":  v.vehicle_name,
                                "vehicle_type":  v.vehicle_type,
                                "vehicle_model": v.vehicle_model,
                            } for v in veh_objs
                        ],
                        "_veh_first": veh_objs[0] if veh_objs else None,
                    })
                    if len(rows) >= PAGE_SIZE:
                        has_more = True
                        break

            # compute next cursor from the last row returned (if there's more data)
            if has_more and len(rows) > 0:
                last = rows[-1]
                next_after_hp = last["hp_id"]
                next_after_cu = last["customer_id"]
            else:
                next_after_hp = None
                next_after_cu = None

            next_offset = None

        else:
            # non-HP sorts: full sort, then slice by offset
            def sort_key(r):
                hp_t = hp_id_sort_key(str(r["hp_id"]))
                match sort:
                    case "name_asc":     return (r["full_name"].lower(), hp_t, r["customer_id"])
                    case "name_desc":    return (r["full_name"].lower(), hp_t, r["customer_id"])
                    case "vehtype_asc":
                        vt = (r["_veh_first"].vehicle_type or "").lower() if r["_veh_first"] else ""
                        return (vt, hp_t, r["customer_id"])
                    case "vehtype_desc":
                        vt = (r["_veh_first"].vehicle_type or "").lower() if r["_veh_first"] else ""
                        return (vt, hp_t, r["customer_id"])
                    case "vehmodel_asc":
                        return (veh_year(r["_veh_first"].vehicle_model if r["_veh_first"] else ""), hp_t, r["customer_id"])
                    case "vehmodel_desc":
                        return (veh_year(r["_veh_first"].vehicle_model if r["_veh_first"] else ""), hp_t, r["customer_id"])
                    case "amt_low":      return (r["loan_amount"], hp_t, r["customer_id"])
                    case "amt_high":     return (r["loan_amount"], hp_t, r["customer_id"])
                    case "status_asc":   return (_STATUS_RANK.get(r["status"], 99), hp_t, r["customer_id"])
                    case "status_desc":  return (_STATUS_RANK.get(r["status"], 0), hp_t, r["customer_id"])
                    case _:              return (hp_t, r["customer_id"])

            rows = sorted(rows, key=sort_key, reverse=sort in {"name_desc","vehtype_desc","vehmodel_desc","amt_high","status_desc"})
            total_sorted = len(rows)
            start_index = offset
            end_index = start_index + PAGE_SIZE
            page_rows = rows[start_index:end_index]
            rows = page_rows
            has_more = end_index < total_sorted
            next_after_hp = None
            next_after_cu = None
            next_offset = end_index if has_more else None

        # -------------------- STEP 7: Vehicle stats & loan summary (based on page & finance) ----------
        total_on_page = max(len(rows), 1)
        veh_items = sorted(
            ((nm, cnt) for nm, cnt in vehicle_bucket.items()),
            key=lambda x: x[1], reverse=True
        )
        top5, other_cnt = veh_items[:5], sum(c for _, c in veh_items[5:])
        veh_stats = [{"vehicle_name": nm, "share_pct": round(cnt / total_on_page * 100, 1)} for nm, cnt in top5]
        if other_cnt:
            veh_stats.append({"vehicle_name": "Others", "share_pct": round(other_cnt / total_on_page * 100, 1)})

        # finance-wide active stats (kept from your logic)
        active_loans_query = (
            db.query(Loan)
            .join(Customer, Customer.customer_id == Loan.customer_id)
            .filter(Customer.finance_id == finance_id, Loan.status != LoanStatus.closed)
        )
        active_loans_count = active_loans_query.count()
        active_loans_total_amount = (active_loans_query.with_entities(func.sum(Loan.loan_amount)).scalar() or 0)
        # Get all active loans first
        active_loans = (
            db.query(Loan)
            .join(Customer, Customer.customer_id == Loan.customer_id)
            .filter(Customer.finance_id == finance_id, Loan.status != LoanStatus.closed)
            .all()
        )

        # Calculate remaining principal per loan using same formula for both loan types
        total_remaining_principal = 0
        for loan in active_loans:
            # For both interest-only and regular loans: loan_amount - total principal paid
            total_principal_paid = (
                db.query(func.sum(LoanSchedule.principal_paid))
                .filter(LoanSchedule.loan_id == loan.loan_id)
                .scalar() or 0
            )
            remaining = float(loan.loan_amount) - float(total_principal_paid)
            total_remaining_principal += float(remaining)

        active_remaining_principal = total_remaining_principal

        loan_summary = {
            "loan_count":   active_loans_count,
            "total_amount": float(active_loans_total_amount),
            "active_amount": float(active_remaining_principal),
        }
        active_status_data = {
            "active_loans_count": active_loans_count,
            "active_loans_total_amount": float(active_loans_total_amount),
            "active_remaining_principal": float(active_remaining_principal),
        }
        logger.info(
            "LOANS: list response finance_id=%s finance_name=%s returned=%d has_more=%s next_offset=%s loan_count=%s total_amount=%.2f active_amount=%.2f",
            finance_id,
            finance_name,
            len(rows),
            has_more,
            next_offset if next_offset is not None else "",
            loan_summary["loan_count"],
            loan_summary["total_amount"],
            loan_summary["active_amount"],
        )

        return {
            "status": 200,
            "data": rows,
            "vehicle_stats": veh_stats,
            "loan_summary": loan_summary,
            "active_status_data": active_status_data,
            "next_after_hp_id": next_after_hp,
            "next_after_customer_id": next_after_cu,
            "next_offset": next_offset,
            "has_more": has_more,
        }

    except Exception as e:
        logger.exception(
            "LOANS: list error finance_id=%s finance_name=%s",
            finance_id,
            finance_name,
        )
        raise

# New: Export principal remaining for all non-closed loans in a finance
@router.get("/principal_remaining_export")
def principal_remaining_export(
    finance_id: int = Query(..., description="Finance / tenant ID"),
    limit: int = Query(100, ge=1, le=500),
    after_hp_id: str | None = Query(None),
    after_customer_id: int | None = Query(None),
    db: Session = Depends(get_db),
):
    try:
        rows = (
            db.query(
                Customer.customer_id.label("customer_id"),
                Customer.hp_id.label("hp_id"),
                Customer.full_name.label("full_name"),
                Loan.loan_id.label("loan_id"),
                (Loan.loan_amount - func.sum(LoanSchedule.principal_paid)).label("remaining_principal"),
            )
            .join(Loan, Loan.customer_id == Customer.customer_id)
            .join(LoanSchedule, LoanSchedule.loan_id == Loan.loan_id)
            .filter(Customer.finance_id == finance_id, Loan.status != LoanStatus.closed)
            .group_by(Loan.loan_id, Customer.customer_id, Customer.hp_id, Customer.full_name, Loan.loan_amount)
            .all()
        )

        # Numeric-aware HP-ID sorting (same as loans page), desc
        rows_sorted = sorted(
            rows,
            key=lambda r: (hp_id_sort_key(r.hp_id), r.customer_id),
            reverse=True,
        )

        # Cursor-based pagination
        start_idx = 0
        if after_hp_id is not None and after_customer_id is not None:
            after_key = (hp_id_sort_key(after_hp_id), after_customer_id)
            for i, r in enumerate(rows_sorted):
                cur_key = (hp_id_sort_key(r.hp_id), r.customer_id)
                if cur_key == after_key:
                    start_idx = i + 1
                    break

        page_rows = rows_sorted[start_idx : start_idx + limit]
        has_more = start_idx + limit < len(rows_sorted)

        if page_rows:
            last = page_rows[-1]
            next_after_hp = last.hp_id
            next_after_cu = last.customer_id
        else:
            next_after_hp = None
            next_after_cu = None

        data = [
            {
                "hp_id": r.hp_id,
                "full_name": r.full_name,
                "remaining_principal": float(r.remaining_principal or 0.0),
                "customer_id": r.customer_id,
            }
            for r in page_rows
        ]

        # Calculate total principal remaining for ALL non-closed loans (not just this page)
        total_principal_remaining = sum(float(r.remaining_principal or 0.0) for r in rows_sorted)

        return {
            "status": 200,
            "data": data,
            "total_principal_remaining": total_principal_remaining,
            "has_more": has_more,
            "next_after_hp_id": next_after_hp,
            "next_after_customer_id": next_after_cu,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


class UploadExportPayload(BaseModel):
    finance_id: int
    file_name: str
    csv: str  # raw CSV text


def _b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = '=' * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _make_short_code(finance_id: int, key: str, ttl_sec: int = 600) -> str:
    exp_ts = int(time.time()) + ttl_sec
    payload = f"{finance_id}:{key}:{exp_ts}".encode("utf-8")
    sig = hmac.new(SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).digest()
    return _b64url_encode(payload) + "." + _b64url_encode(sig[:10])


def _resolve_short_code(code: str) -> tuple[int, str]:
    try:
        p, s = code.split(".", 1)
        payload = _b64url_decode(p)
        sig = _b64url_decode(s)
        ok_sig = hmac.new(SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).digest()[:10]
        if not hmac.compare_digest(sig, ok_sig):
            raise HTTPException(status_code=400, detail="Invalid code")
        txt = payload.decode("utf-8")
        fin_id_str, key, exp_str = txt.split(":", 2)
        if int(exp_str) < int(time.time()):
            raise HTTPException(status_code=410, detail="Link expired")
        return int(fin_id_str), key
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Malformed code")


@router.get("/s/{code}")
def resolve_short_link(code: str):
    """Redirect to a time-limited S3 URL derived from short code."""
    finance_id, key = _resolve_short_code(code)
    safe_name = key.split("/")[-1]
    url = s3_client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": S3_BUCKET,
            "Key": key,
            "ResponseContentDisposition": f"attachment; filename=\"{safe_name}\"",
            "ResponseContentType": "text/csv",
        },
        ExpiresIn=600,
        HttpMethod="GET",
    )
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url)


@router.post("/upload_principal_export")
def upload_principal_export(payload: UploadExportPayload, request: Request):
    """
    Uploads provided CSV content to S3 with a readable key and returns a presigned URL.
    Key format: exports/{finance_id}/{file_name}
    """
    try:
        if not payload.file_name.lower().endswith(".csv"):
            raise HTTPException(status_code=400, detail="file_name must end with .csv")

        # Sanitize minimal: remove path separators
        safe_name = payload.file_name.replace("/", "_").replace("..", "_")
        key = f"exports/{payload.finance_id}/{safe_name}"

        s3_client.put_object(
            Bucket=S3_BUCKET,
            Key=key,
            Body=payload.csv.encode("utf-8"),
            ContentType="text/csv",
        )

        # Create short code and return a compact redirecting URL (10 min expiry)
        # Always prepare direct S3 link (HTTPS, globally reachable)
        s3_url = s3_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ResponseContentDisposition": f"attachment; filename=\"{safe_name}\"",
                "ResponseContentType": "text/csv",
            },
            ExpiresIn=600,
            HttpMethod="GET",
        )

        # Prefer a compact short URL only if a PUBLIC base URL is configured
        public_base = os.getenv("PUBLIC_BASE_URL") or os.getenv("EXTERNAL_BASE_URL")
        if public_base:
            code = _make_short_code(payload.finance_id, key, ttl_sec=600)
            base = public_base.rstrip("/")
            short_url = f"{base}/loan_list/s/{code}"
        else:
            short_url = None

        # Choose best share URL: short if public base exists, else S3 direct link
        share_url = short_url or s3_url

        return {
            "status": 200,
            "url": share_url,
            "short_url": short_url,
            "s3_url": s3_url,
            "expires_in": 600,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"S3 upload error: {exc}")


class PresignUploadPayload(BaseModel):
    finance_id: int
    file_name: str  # desired download name e.g., Principal_Remaining.csv


@router.post("/presign_principal_export_upload")
def presign_principal_export_upload(payload: PresignUploadPayload, request: Request):
    """
    Issue a presigned PUT URL so the app can upload CSV directly to S3.
    Also return a shareable GET link (short redirect if PUBLIC_BASE_URL is set,
    otherwise direct S3 presigned GET).
    """
    try:
        safe_download = payload.file_name.replace("/", "_").replace("..", "_")
        ts = int(time.time())
        key = f"exports/{payload.finance_id}/principal_remaining_{ts}.csv"

        put_url = s3_client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ContentType": "text/csv",
            },
            ExpiresIn=300,
            HttpMethod="PUT",
        )

        s3_url = s3_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ResponseContentDisposition": f"attachment; filename=\"{safe_download}\"",
                "ResponseContentType": "text/csv",
            },
            ExpiresIn=600,
            HttpMethod="GET",
        )

        public_base = os.getenv("PUBLIC_BASE_URL") or os.getenv("EXTERNAL_BASE_URL")
        if public_base:
            code = _make_short_code(payload.finance_id, key, ttl_sec=600)
            base = public_base.rstrip("/")
            short_url = f"{base}/loan_list/s/{code}"
        else:
            short_url = None

        share_url = short_url or s3_url

        return {
            "status": 200,
            "put_url": put_url,
            "key": key,
            "url": share_url,
            "short_url": short_url,
            "s3_url": s3_url,
            "put_expires_in": 300,
            "get_expires_in": 600,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Presign error: {exc}")


class PresignReceiptPayload(BaseModel):
    finance_id: int
    file_name: str  # e.g., Receipt_HP123_2025-08-18.png


@router.post("/presign_receipt_upload")
def presign_receipt_upload(payload: PresignReceiptPayload, request: Request):
    """
    Issue a presigned PUT URL for a receipt image (PNG), and a short shareable
    download link (or direct S3 link) with 10-minute expiry.
    """
    try:
        safe_download = payload.file_name.replace("/", "_").replace("..", "_")
        ts = int(time.time())
        key = f"exports/{payload.finance_id}/receipts/receipt_{ts}.png"

        put_url = s3_client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ContentType": "image/png",
            },
            ExpiresIn=300,
            HttpMethod="PUT",
        )

        s3_url = s3_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ResponseContentDisposition": f"attachment; filename=\"{safe_download}\"",
                "ResponseContentType": "image/png",
            },
            ExpiresIn=600,
            HttpMethod="GET",
        )

        public_base = os.getenv("PUBLIC_BASE_URL") or os.getenv("EXTERNAL_BASE_URL")
        if public_base:
            code = _make_short_code(payload.finance_id, key, ttl_sec=600)
            base = public_base.rstrip("/")
            short_url = f"{base}/loan_list/s/{code}"
        else:
            short_url = None

        share_url = short_url or s3_url

        return {
            "status": 200,
            "put_url": put_url,
            "key": key,
            "url": share_url,
            "short_url": short_url,
            "s3_url": s3_url,
            "put_expires_in": 300,
            "get_expires_in": 600,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Presign error: {exc}")
