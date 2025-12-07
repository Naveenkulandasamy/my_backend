
import os
from datetime import date
from typing import List, Optional
from urllib.parse import urlparse
import boto3
from botocore.config import Config
import json
import logging
import re
from fastapi import APIRouter, Depends, Query, HTTPException, Request
from sqlalchemy import select, func, case, and_, asc, desc, or_
from sqlalchemy.orm import Session
from database import get_db
from models import (
    Customer, CustomerPhone, Vehicle, Guarantor,
    Loan, LoanStatus,
    LoanSchedule, ScheduleStatus, DueReminder, AutoConsultingDoc, Finance
)
from pydantic import BaseModel
from middleware.finance_authorization import verify_finance_access

router = APIRouter(prefix="/pending_dues", tags=["PendingDues"])
logger = logging.getLogger("routes.owner.pending_dues")
PAGE_SIZE = 15

# S3 Configuration (same as show_all_loans.py)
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

class PendingDuesPage(BaseModel):
    records: List[dict]
    has_next: bool
    next_cursor: Optional[str] = None
    page: Optional[int] = None

def _encode_cursor(hp_id: str, full_name: str) -> str:
    """Encode cursor for pagination"""
    return f"{hp_id}|{full_name}"

def _decode_cursor(cursor_str: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Decode cursor for pagination"""
    if not cursor_str:
        return None, None
    try:
        hp_id, full_name = cursor_str.split("|", 1)
        return hp_id, full_name
    except ValueError:
        return None, None

def hp_id_sort_key(hp_id: str | int) -> tuple:
    """
    Ordering rule (same as show_all_loans.py):
      1) pure integers: 1, 2, ..., 50, 999, 1000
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


def remain_expr(ls: LoanSchedule):
    return (
        ls.principal_due
        + ls.interest_due
        + ls.penalty
        - ls.principal_paid
        - ls.interest_paid
    )

def remain_pi(ls: LoanSchedule):
    """remaining *core* instalment (P+I) – ignore penalty"""
    return (
        ls.principal_due + ls.interest_due
        - ls.principal_paid - ls.interest_paid
    )


DUE_STATUSES = [
    ScheduleStatus.pending,
    ScheduleStatus.partial,
    ScheduleStatus.overdue,
]

SORT_OPTIONS = {
    "hp_desc", "hp_asc",
    "name_asc", "name_desc",
    "pending_high", "pending_low",
    "loan_high", "loan_low",
    "due_high", "due_low",
}


@router.get("/get_all")
async def pending_dues(
    finance_id: int = Query(..., description="Finance ID"),
    sort: str = Query("hp_desc", description=f"one of {', '.join(SORT_OPTIONS)}"),
    after_hp_id: Optional[str] = Query(None, description="cursor for hp_* sorts"),
    cursor: Optional[str] = Query(None, description="Encoded cursor for pagination"),
    page: int = Query(1, ge=1, description="page for non‑hp sorts"),
    page_size: int = Query(PAGE_SIZE, le=100, description="Items per page"),
    search: Optional[str] = Query(None, description="substring filter on customer name"),  # ← NEW
    db: Session = Depends(get_db),
):
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"
    logger.info("PENDING_DUES: request finance_id=%s finance_name=%s", finance_id, finance_name)

    if sort not in SORT_OPTIONS:
        raise HTTPException(400, f"sort must be one of {sorted(SORT_OPTIONS)}")

    today = date.today()
    
    # Decode cursor
    cursor_hp_id, cursor_name = _decode_cursor(cursor)

    # ──────────────────────────────────────────────────────────
    # STEP 1: candidate hp_ids
    # ──────────────────────────────────────────────────────────
    hp_stmt = select(Customer.hp_id).where(Customer.finance_id == finance_id)

    if search:  # ← NEW
        hp_stmt = hp_stmt.where(Customer.full_name.ilike(f"%{search}%"))  # ← NEW


    hp_stmt = hp_stmt.where(
        Customer.customer_id.in_(
            select(Loan.customer_id)
            .join(LoanSchedule, LoanSchedule.loan_id == Loan.loan_id)
            .where(
                Loan.status != LoanStatus.closed,
                LoanSchedule.status.in_(DUE_STATUSES),
                LoanSchedule.due_date <= today,
                remain_expr(LoanSchedule) != 0,
            )
        )
    )

    # Don't order in SQL - we'll sort in Python for proper numeric handling
    hp_stmt = hp_stmt.limit(50000)  # Get all matching hp_ids for further processing

    hp_ids: List[str] = db.scalars(hp_stmt).all()

    # For HP sorts, sort in Python using numeric-aware sort key
    if sort in {"hp_asc", "hp_desc"}:
        hp_ids = sorted(hp_ids, key=hp_id_sort_key)
        if sort == "hp_desc":
            hp_ids = list(reversed(hp_ids))
    if not hp_ids:
        return {
            "status": 200,
            "data": PendingDuesPage(
                records=[],
                has_next=False,
                next_cursor=None,
                page=page if not (sort.startswith("hp_") or cursor) else None,
            ),
            # Legacy fields for backward compatibility
            "next_after_hp_id": None,
        }

    # ──────────────────────────────────────────────────────────
    # STEP 2: phone_sub (primary else first)
    # ──────────────────────────────────────────────────────────
    phone_sub = (
        select(
            Customer.hp_id.label("hp_id"),
            func.coalesce(
                func.max(
                    case((CustomerPhone.is_primary == True, CustomerPhone.phone_no), else_=None)
                ),
                func.min(CustomerPhone.phone_no),
            ).label("phone"),
        )
        .join(CustomerPhone, CustomerPhone.customer_id == Customer.customer_id)
        .where(Customer.finance_id == finance_id, Customer.hp_id.in_(hp_ids))
        .group_by(Customer.hp_id)
        .subquery()
    )

    # ──────────────────────────────────────────────────────────
    # STEP 3: loan_amt_sub
    # ──────────────────────────────────────────────────────────
    loan_amt_sub = (
        select(
            Customer.hp_id.label("hp_id"),
            func.sum(Loan.loan_amount).label("loan_amt"),
        )
        .join(Loan, Loan.customer_id == Customer.customer_id)
        .where(
            Customer.finance_id == finance_id,
            Customer.hp_id.in_(hp_ids),
            Loan.status != LoanStatus.closed,
        )
        .group_by(Customer.hp_id)
        .subquery()
    )

    # ──────────────────────────────────────────────────────────
    # STEP 4: Calculate monthly due per customer
    # ──────────────────────────────────────────────────────────
    monthly_due_sub = (
        select(
            Customer.hp_id.label("hp_id"),
            func.max(LoanSchedule.principal_due + LoanSchedule.interest_due).label("monthly_due"),
        )
        .join(Loan, Loan.customer_id == Customer.customer_id)
        .join(LoanSchedule, LoanSchedule.loan_id == Loan.loan_id)
        .where(
            Customer.finance_id == finance_id,
            Customer.hp_id.in_(hp_ids),
            Loan.status != LoanStatus.closed,
        )
        .group_by(Customer.hp_id)
        .subquery()
    )

    # ──────────────────────────────────────────────────────────
    # STEP 5: Calculate actual due count and total paid per customer
    # ──────────────────────────────────────────────────────────
    payment_stats_sub = (
        select(
            Customer.hp_id.label("hp_id"),
            func.count(case((LoanSchedule.due_date <= today, 1))).label("actual_due_count"),
            func.sum(LoanSchedule.principal_paid + LoanSchedule.interest_paid).label("total_paid_pi"),
        )
        .join(Loan, Loan.customer_id == Customer.customer_id)
        .join(LoanSchedule, LoanSchedule.loan_id == Loan.loan_id)
        .where(
            Customer.finance_id == finance_id,
            Customer.hp_id.in_(hp_ids),

            Loan.status != LoanStatus.closed,
        )
        .group_by(Customer.hp_id)
        .subquery()
    )

    # ──────────────────────────────────────────────────────────
    # STEP 6: row‑level schedules for pending count and delay days
    # ──────────────────────────────────────────────────────────
    sched_rows = (
        select(
            Customer.hp_id.label("hp_id"),
            case((LoanSchedule.status == ScheduleStatus.pending, 1), else_=0).label("is_pending"),
            case(
                (
                    and_(LoanSchedule.status == ScheduleStatus.pending, LoanSchedule.due_date < today),
                    func.datediff(today, LoanSchedule.due_date),
                ),
                else_=0,
            ).label("delay_days"),
        )
        .join(Loan, Loan.customer_id == Customer.customer_id)
        .join(LoanSchedule, LoanSchedule.loan_id == Loan.loan_id)
        .where(
            Customer.finance_id == finance_id,
            Customer.hp_id.in_(hp_ids),
            Loan.status != LoanStatus.closed,
            LoanSchedule.status.in_(DUE_STATUSES),
            LoanSchedule.due_date <= today,
        )
        .subquery()
    )

    # ──────────────────────────────────────────────────────────
    # STEP 7: aggregate per customer
    # ──────────────────────────────────────────────────────────
    actual_due_count_col = func.coalesce(payment_stats_sub.c.actual_due_count, 0)
    monthly_due_col = func.coalesce(monthly_due_sub.c.monthly_due, 0)
    total_paid_col = func.coalesce(payment_stats_sub.c.total_paid_pi, 0)
    pending_amount_expr = (actual_due_count_col * monthly_due_col) - total_paid_col
    pending_amount_col = case(
        (pending_amount_expr < 0, 0),
        else_=pending_amount_expr,
    ).label("pending_amount")

    base_q = (
        select(
            Customer.hp_id,
            Customer.full_name,
            Customer.customer_id,  # Add customer_id for phone number fetching
            phone_sub.c.phone,
            loan_amt_sub.c.loan_amt,
            func.sum(sched_rows.c.is_pending).label("pending_count"),
            monthly_due_sub.c.monthly_due,
            payment_stats_sub.c.actual_due_count,
            payment_stats_sub.c.total_paid_pi,
            func.sum(sched_rows.c.delay_days).label("delay_days"),
            pending_amount_col,
        )
        .join(sched_rows, sched_rows.c.hp_id == Customer.hp_id)
        .outerjoin(phone_sub, phone_sub.c.hp_id == Customer.hp_id)
        .outerjoin(loan_amt_sub, loan_amt_sub.c.hp_id == Customer.hp_id)
        .outerjoin(monthly_due_sub, monthly_due_sub.c.hp_id == Customer.hp_id)
        .outerjoin(payment_stats_sub, payment_stats_sub.c.hp_id == Customer.hp_id)
        .where(Customer.finance_id == finance_id, Customer.hp_id.in_(hp_ids))
    )

    if search:  # ← NEW
        base_q = base_q.where(Customer.full_name.ilike(f"%{search}%"))  # ← NEW

    # Apply cursor pagination for non-hp sorts
    if cursor_hp_id and cursor_name and not sort.startswith("hp_"):
        if sort in {"name_asc", "name_desc"}:
            if sort == "name_asc":
                base_q = base_q.where(
                    or_(
                        Customer.full_name > cursor_name,
                        and_(Customer.full_name == cursor_name, Customer.hp_id > cursor_hp_id)
                    )
                )
            else:  # name_desc
                base_q = base_q.where(
                    or_(
                        Customer.full_name < cursor_name,
                        and_(Customer.full_name == cursor_name, Customer.hp_id < cursor_hp_id)
                    )
                )

    base_q = (
        base_q.group_by(
            Customer.hp_id,
            Customer.full_name,
            Customer.customer_id,
            phone_sub.c.phone,
            loan_amt_sub.c.loan_amt,
            monthly_due_sub.c.monthly_due,
            payment_stats_sub.c.actual_due_count,
            payment_stats_sub.c.total_paid_pi,
        )
        .having(pending_amount_col > 0)
    )

    # ──────────────────────────────────────────────────────────
    # STEP 6: ORDER BY
    # ──────────────────────────────────────────────────────────
    # For HP sorts, don't re-order here - hp_ids list is already sorted in Python
    if sort == "hp_desc":
        # Keep insertion order from already-sorted hp_ids list
        pass
    elif sort == "hp_asc":
        # Keep insertion order from already-sorted hp_ids list
        pass
    elif sort == "name_asc":
        base_q = base_q.order_by(asc(Customer.full_name))
    elif sort == "name_desc":
        base_q = base_q.order_by(desc(Customer.full_name))
    elif sort == "pending_high":
        base_q = base_q.order_by(desc("pending_count"))
    elif sort == "pending_low":
        base_q = base_q.order_by(asc("pending_count"))
    elif sort == "loan_high":
        base_q = base_q.order_by(
            asc(func.isnull(loan_amt_sub.c.loan_amt)),  # NULLs last
            desc(loan_amt_sub.c.loan_amt),
        )
    elif sort == "loan_low":
        base_q = base_q.order_by(
            asc(func.isnull(loan_amt_sub.c.loan_amt)),  # NULLs last
            asc(loan_amt_sub.c.loan_amt),
        )
    elif sort == "due_high":
        # Sort by calculated pending amount: (actual_due_count × monthly_due) - total_paid_pi
        base_q = base_q.order_by(desc(pending_amount_col))
    elif sort == "due_low":
        base_q = base_q.order_by(asc(pending_amount_col))

    # pagination
    # Only use cursor pagination for HP sorts and name sorts (which actually support cursor logic)
    cursor_supported_sorts = {"name_asc", "name_desc"}
    hp_sorts = {"hp_asc", "hp_desc"}

    if sort in cursor_supported_sorts:
        # Use cursor-based pagination
        base_q = base_q.limit(page_size + 1)  # Fetch one extra to check if there's more
    elif sort in hp_sorts:
        # For HP sorts, fetch all and paginate in Python after sorting
        # Don't apply SQL pagination - will be done after Python sorting
        pass
    else:
        # Use offset-based pagination for all other sorts
        # Fetch one extra to check if there's more
        base_q = base_q.limit(page_size + 1).offset((page - 1) * page_size)

    rows = db.execute(base_q).all()

    # The HAVING clause above already ensures pending_amount > 0, but keep a Python-side
    # representation with the computed float value for downstream logic/pagination.
    filtered_rows = [(r, float(r.pending_amount or 0)) for r in rows]

    # For HP sorts, re-sort results in Python using numeric-aware sort key (same as show_all_loans.py)
    hp_sorts = {"hp_asc", "hp_desc"}
    if sort in hp_sorts:
        filtered_rows = sorted(
            filtered_rows,
            key=lambda x: (hp_id_sort_key(x[0].hp_id), x[0].customer_id)
        )
        if sort == "hp_desc":
            filtered_rows = list(reversed(filtered_rows))

        # Apply cursor pagination for HP sorts (same logic as show_all_loans.py)
        start_idx = 0
        if after_hp_id is not None:
            # Find the first index strictly after the cursor hp_id
            for i, (r, _) in enumerate(filtered_rows):
                if str(r.hp_id) == str(after_hp_id):
                    start_idx = i + 1
                    break

        actual_rows = filtered_rows[start_idx : start_idx + page_size]
        has_next = (start_idx + page_size) < len(filtered_rows)
        next_cursor = None

    elif sort in cursor_supported_sorts:
        # Cursor-based pagination for name sorts
        has_next = len(filtered_rows) > page_size
        actual_rows = filtered_rows[:page_size] if has_next else filtered_rows
        next_cursor = None
    else:
        # Offset-based pagination for other sorts
        has_next = len(filtered_rows) > page_size
        actual_rows = filtered_rows[:page_size] if has_next else filtered_rows
        next_cursor = None

    # Get loan data with profile pictures for each customer
    customer_ids = [r[0].customer_id for r in actual_rows]

    # Get latest non-closed loan for each customer to get profile pic
    loan_data = {}
    if customer_ids:
        loans_query = (
            db.query(Loan)
            .filter(
                Loan.customer_id.in_(customer_ids),
                Loan.status != LoanStatus.closed
            )
            .order_by(Loan.loan_id.desc())
            .all()
        )

        # Get latest loan per customer
        for loan in loans_query:
            if loan.customer_id not in loan_data:
                loan_data[loan.customer_id] = loan

    # Get all hp_ids to fetch reminders
    hp_ids_for_reminders = [r[0].hp_id for r in actual_rows]

    # Fetch reminders for all hp_ids
    reminders_dict = {}
    if hp_ids_for_reminders:
        # Query reminders where remind_date >= today, ordered by remind_date ascending
        reminders_query = (
            db.query(DueReminder)
            .filter(
                DueReminder.finance_id == finance_id,
                DueReminder.hp_id.in_(hp_ids_for_reminders),
                DueReminder.remind_date >= today
            )
            .order_by(DueReminder.hp_id, DueReminder.remind_date.asc())
            .all()
        )

        # Group reminders by hp_id and get the nearest one (first one due to ordering)
        for reminder in reminders_query:
            if reminder.hp_id not in reminders_dict:
                reminders_dict[reminder.hp_id] = {
                    "remind_date": reminder.remind_date,
                    "created_at": reminder.created_at.date() if reminder.created_at else None
                }

    records = []
    for r, pending_amount in actual_rows:
        # Get profile pictures for this customer
        loan = loan_data.get(r.customer_id)
        profile_pics = []
        if loan and loan.client_pic:
            profile_pics = _presigned_list_for_doc_ids(db, _ids_from_any(loan.client_pic))

        # Get reminder data for this hp_id
        reminder_data = reminders_dict.get(r.hp_id, {})

        records.append({
            "hp_id": r.hp_id,
            "name": r.full_name,
            "customer_id": r.customer_id,
            "phone": r.phone,
            "profile_pic": profile_pics,  # Add profile pictures
            "loan_amount": float(r.loan_amt or 0),
            "pending_count": int(r.pending_count),
            "pending_amount": float(pending_amount),
            "delay_days": int(r.delay_days or 0),
            "reminder": reminder_data,  # Add reminder data
        })

    # Generate next cursor/next_after_hp_id for pagination (same as show_all_loans.py)
    next_after_hp_id = None
    next_after_customer_id = None
    next_cursor = None

    if has_next and records:
        last_record = records[-1]

        if sort in hp_sorts:
            # For HP sorts, use hp_id cursor (same as show_all_loans.py)
            next_after_hp_id = str(last_record["hp_id"])
            next_after_customer_id = last_record["customer_id"]
        elif sort in cursor_supported_sorts:
            # For name sorts, use encoded cursor
            next_cursor = _encode_cursor(last_record["hp_id"], last_record["name"])

    # Return response following show_all_loans.py pattern
    return {
        "status": 200,
        "data": PendingDuesPage(
            records=records,
            has_next=has_next,
            next_cursor=next_cursor,
            page=page if sort not in (cursor_supported_sorts | hp_sorts) else None,
        ),
        # Legacy fields for backward compatibility (same as show_all_loans.py)
        "next_after_hp_id": next_after_hp_id,
        "next_after_customer_id": next_after_customer_id,
    }




class DueReminderIn(BaseModel):
    finance_id: int
    hp_id: str
    remind_date: date
    feedback: str

class EditReminderIn(BaseModel):
    feedback: Optional[str] = None
    remind_date: Optional[date] = None

@router.post("/add_feedback")
async def add_due_reminder(
    payload: DueReminderIn,
    request: Request,
    db: Session = Depends(get_db),
):
    # Verify user has access to this finance_id
    await verify_finance_access(payload.finance_id, request, db)

    new_row = DueReminder(
        finance_id=payload.finance_id,
        hp_id=payload.hp_id,
        remind_date=payload.remind_date,
        feedback=payload.feedback,
    )

    try:
        db.add(new_row)
        db.commit()
        db.refresh(new_row)
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add reminder: {e}")

    return {
        "status": 200,
        "message": "Feedback added successfully",
        "reminder_id": new_row.reminder_id
    }


@router.put("/edit_reminder/{reminder_id}")
async def edit_reminder(
    reminder_id: int,
    payload: EditReminderIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Edit a reminder by reminder_id. You can update feedback and/or remind_date.
    """
    try:
        # Fetch the reminder
        reminder = db.get(DueReminder, reminder_id)
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")

        # Verify user has access to this reminder's finance_id
        await verify_finance_access(reminder.finance_id, request, db)

        # Update fields if provided
        if payload.feedback is not None:
            reminder.feedback = payload.feedback
        if payload.remind_date is not None:
            reminder.remind_date = payload.remind_date

        db.commit()
        db.refresh(reminder)

        return {
            "status": 200,
            "message": "Reminder updated successfully",
            "data": {
                "reminder_id": reminder.reminder_id,
                "feedback": reminder.feedback,
                "remind_date": reminder.remind_date,
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update reminder: {e}")


@router.delete("/delete_reminder/{reminder_id}")
async def delete_reminder(
    reminder_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Delete a reminder by reminder_id.
    """
    try:
        # Fetch the reminder
        reminder = db.get(DueReminder, reminder_id)
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")

        # Verify user has access to this reminder's finance_id
        await verify_finance_access(reminder.finance_id, request, db)

        # Delete the reminder
        db.delete(reminder)
        db.commit()

        return {
            "status": 200,
            "message": "Reminder deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to delete reminder: {e}")




@router.get("/get_info")
async def get_pending_info(
    finance_id: int = Query(..., description="Finance ID"),
    hp_id: str = Query(..., description="HP number inside that finance"),
    db: Session = Depends(get_db),
):

    reminders = (
        db.query(DueReminder)
        .filter_by(finance_id=finance_id, hp_id=hp_id)
        .order_by(DueReminder.remind_date.desc())
        .all()
    )

    reminder_list = [
        {
            "reminder_id": r.reminder_id,
            "remind_date": r.remind_date,
            "feedback": r.feedback,
        }
        for r in reminders
    ]

    # Get customer info
    customer = db.query(Customer).filter_by(finance_id=finance_id, hp_id=hp_id).first()
    if not customer:
        raise HTTPException(404, "No customer found for given finance_id & hp_id")

    customer_id = customer.customer_id
    customer_name = customer.full_name
    
    # Get vehicle data
    vehicles = db.query(Vehicle).filter_by(customer_id=customer_id).all()
    vehicle_data = [
        {
            "vehicle_id": v.vehicle_id,
            "vehicle_name": v.vehicle_name,
            "vehicle_model": v.vehicle_model,
            "registration_no": v.registration_no
        }
        for v in vehicles
    ]

    # Get non-closed loans
    non_closed_loans = db.query(Loan).filter(Loan.customer_id == customer_id, Loan.status != LoanStatus.closed).all()
    loan_ids = [l.loan_id for l in non_closed_loans]

    # Get profile pictures from the latest non-closed loan
    profile_pics = []
    if non_closed_loans:
        latest_loan = non_closed_loans[0]  # First non-closed loan
        if latest_loan.client_pic:
            profile_pics = _presigned_list_for_doc_ids(db, _ids_from_any(latest_loan.client_pic))
    
    if not loan_ids:
        # still return reminders and vehicle data but other data as zeros
        return {
            "reminders": reminder_list,
            "vehicle_data": vehicle_data,
            "profile_pic": profile_pics,  # Add profile pictures
            "pending_dues_data": {
                "pending_dues": 0,
                "pending_amount": 0.0,
                "late_days": 0,
            },
            "paid_data": {
                "loan_ids": [],
                "paid_dues": 0,
                "paid_amount": 0.0,
                "paid_penalty": 0.0,
            },
            "general_data": {
                "hp_id": hp_id,
                "customer_id": customer_id,
                "loan_id": None,
                "customer_name": customer_name,
            }
        }

    today = date.today()
    PENDING = ScheduleStatus.pending
    
    # Calculate pending dues statistics similar to loan_financial_data.py
    pending_agg = (
        db.query(
            # Pending dues today
            func.sum(
                case(
                    (and_(LoanSchedule.status == PENDING, LoanSchedule.due_date <= today), 1),
                    else_=0,
                )
            ).label("pending_dues_today"),
            # Pending amount today (P+I only, no penalty)
            func.sum(
                case(
                    (
                        and_(LoanSchedule.due_date <= today,
                             LoanSchedule.status != ScheduleStatus.paid),
                        remain_pi(LoanSchedule),
                    ),
                    else_=0,
                )
            ).label("pending_amt_today"),
            # Late days for pending dues
            func.sum(
                case(
                    (
                        and_(LoanSchedule.status == PENDING, LoanSchedule.due_date < today),
                        func.datediff(today, LoanSchedule.due_date),
                    ),
                    else_=0,
                )
            ).label("late_days_pending"),
        )
        .filter(LoanSchedule.loan_id.in_(loan_ids))
        .one()
    )

    # Calculate paid data
    paid_row = (
        db.query(
            func.count(LoanSchedule.schedule_id).label("paid_dues"),
            func.coalesce(
                func.sum(LoanSchedule.principal_paid + LoanSchedule.interest_paid), 0
            ).label("paid_amount"),
            func.coalesce(func.sum(LoanSchedule.penalty), 0).label("paid_penalty"),
        )
        .filter(
            LoanSchedule.loan_id.in_(loan_ids),
            LoanSchedule.status != ScheduleStatus.pending,
            LoanSchedule.due_date <= today,
        )
        .one()
    )

    pending_dues_data = {
        "pending_dues": int(pending_agg.pending_dues_today or 0),
        "pending_amount": float(pending_agg.pending_amt_today or 0),
        "late_days": int(pending_agg.late_days_pending or 0),
    }

    paid_data = {
        "loan_ids": loan_ids,
        "paid_dues": int(paid_row.paid_dues),
        "paid_amount": float(paid_row.paid_amount),
        "paid_penalty": float(paid_row.paid_penalty),
    }

    general_data = {
        "hp_id": hp_id,
        "customer_id": customer_id,
        "loan_id": loan_ids[0] if loan_ids else None,  # First active loan
        "customer_name": customer_name,
    }

    return {
        "reminders": reminder_list,
        "vehicle_data": vehicle_data,
        "profile_pic": profile_pics,  # Add profile pictures
        "pending_dues_data": pending_dues_data,
        "paid_data": paid_data,
        "general_data": general_data,
    }

