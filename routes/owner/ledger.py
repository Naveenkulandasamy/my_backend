from __future__ import annotations
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, or_, desc, select, func, case, literal
from sqlalchemy.orm import Session

from database import get_db
from models import (
    RollupDaily,
    LedgerTxn as LT,
    Customer, Vehicle,
    Loan,
    ConsultingVehicle as CV,
    Finance,
    Direction,
    Collector,
)

router = APIRouter(prefix="/ledger", tags=["Ledger"])
logger = logging.getLogger("routes.owner.ledger")

# ───────────────────────── constants ─────────────────────────
DUES_KEYS = ("due", "pri", "principal", "int", "interest", "penalty")
VEH_SOURCES = ("vehicle_sold", "vehicle_expense")
BUNDLE_BATCH_MULTIPLIER = 3  # For complete bundle handling

# ───────────────────────── rollup ─────────────────────────
def today_or_latest_rollup(db: Session, fid: int) -> Tuple[int, int, int]:
    def _clean(row) -> Tuple[int, int, int]:
        return (int(row[0] or 0), int(row[1] or 0), int(row[2] or 0))

    today = date.today()
    row = db.execute(
        select(RollupDaily.amount_in_hand, RollupDaily.office, RollupDaily.owner)
        .where(RollupDaily.finance_id == fid, RollupDaily.roll_date == today)
    ).first()
    if row:
        return _clean(row)

    row = (
        db.execute(
            select(RollupDaily.amount_in_hand, RollupDaily.office, RollupDaily.owner)
            .where(RollupDaily.finance_id == fid, RollupDaily.roll_date < today)
            .order_by(RollupDaily.roll_date.desc())
            .limit(1)
        ).first()
    )
    return _clean(row) if row else (0, 0, 0)


# ───────────────────────── amount in hand from ledger ─────────────────────────
def calculate_amount_in_hand_from_ledger(db: Session, finance_id: int) -> Tuple[int, int, int]:
    """
    Calculate amount in hand directly from ledger_txn table.
    Uses direction (IN/OUT) and collector (office/owner/both) to compute totals.

    Logic:
    - direction = IN  → money coming in  → ADD
    - direction = OUT → money going out  → SUBTRACT

    - collector = office → affects office_total only
    - collector = owner  → affects owner_total only
    - collector = both   → use office_amount/owner_amount fields
    - source = manual_adjustment → use signed office_amount/owner_amount directly (can be negative)

    Returns: (amount_in_hand, office_total, owner_total)
    """

    # Single query with CASE statements for efficient calculation
    # Manual adjustments store SIGNED deltas directly - use them as-is
    office_case = case(
        # Manual adjustments: use signed values directly (no direction transformation)
        (LT.source == "manual_adjustment", func.coalesce(LT.office_amount, 0)),
        # Regular transactions with collector
        (and_(LT.direction == Direction.IN, LT.collector == Collector.office), LT.amount),
        (and_(LT.direction == Direction.OUT, LT.collector == Collector.office), -LT.amount),
        (and_(LT.direction == Direction.IN, LT.collector == Collector.both), LT.office_amount),
        (and_(LT.direction == Direction.OUT, LT.collector == Collector.both), -LT.office_amount),
        else_=literal(0)
    )

    owner_case = case(
        # Manual adjustments: use signed values directly (no direction transformation)
        (LT.source == "manual_adjustment", func.coalesce(LT.owner_amount, 0)),
        # Regular transactions with collector
        (and_(LT.direction == Direction.IN, LT.collector == Collector.owner), LT.amount),
        (and_(LT.direction == Direction.OUT, LT.collector == Collector.owner), -LT.amount),
        (and_(LT.direction == Direction.IN, LT.collector == Collector.both), LT.owner_amount),
        (and_(LT.direction == Direction.OUT, LT.collector == Collector.both), -LT.owner_amount),
        else_=literal(0)
    )

    result = db.execute(
        select(
            func.coalesce(func.sum(office_case), 0).label('office_total'),
            func.coalesce(func.sum(owner_case), 0).label('owner_total'),
        )
        .where(LT.finance_id == finance_id)
    ).first()

    office_total = int(result.office_total or 0) if result else 0
    owner_total = int(result.owner_total or 0) if result else 0
    amount_in_hand = office_total + owner_total

    return (amount_in_hand, office_total, owner_total)


# ───────────────────────── pydantic DTOs ─────────────────────────
class Row(BaseModel):
    txn_id: int
    txn_date: date
    direction: str
    amount: float
    source: str
    collector: Optional[str]
    ref_id: Optional[int]
    customer_id: int
    full_name: Optional[str]
    loan_id: Optional[int] = None
    hp_id: Optional[str]
    pay_mode: str
    note: Optional[str]
    dc: Optional[int] = None
    due: Optional[int] = None
    expense_type: Optional[str] = None
    last_txn_id: int
    # Vehicle information for vehicle transactions
    vehicle_id: Optional[int] = None
    vehicle_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_num: Optional[str] = None
    vehicle_transaction_type: Optional[str] = None  # "bought", "sold", "expense"

class DuesBundle(BaseModel):
    txn_group: int
    customer_id: int
    full_name: str
    hp_id: str
    collector: Optional[str]
    txn_date: date
    due_range: str
    dues: float
    penalty: float
    source: str = "dues"
    last_txn_id: int

class VehicleBundle(BaseModel):
    txn_group: int
    vehicle_id: int
    vehicle_num: Optional[str] = None
    vehicle_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    dealer_name: Optional[str] = None
    txn_date: Optional[date] = None
    amount: float = 0.0
    source: str = ""
    direction: str = ""
    last_txn_id: int

class Page(BaseModel):
    items: List[Union[Row, DuesBundle, VehicleBundle]]
    has_next: bool
    next_cursor: Optional[str] = None  # Encoded as "date|id"
    amount_in_hand: float
    office: float
    owner: float

# ───────────────────────── utils ─────────────────────────
def _is_due(source: str) -> bool:
    s = (source or "").lower()
    return any(k in s for k in DUES_KEYS)


def _get_vehicle_info(db: Session, vehicle_id: int) -> dict:
    """Get vehicle information from ConsultingVehicle table"""
    vehicle = db.get(CV, vehicle_id)
    if vehicle:
        return {
            "vehicle_id": vehicle.id,
            "vehicle_name": vehicle.vehicle_name,
            "vehicle_model": vehicle.vehicle_model,
            "vehicle_num": vehicle.vehicle_num
        }
    return {
        "vehicle_id": vehicle_id,
        "vehicle_name": None,
        "vehicle_model": None,
        "vehicle_num": None
    }

def _get_vehicle_transaction_type(direction: str, source: str) -> Optional[str]:
    """Map direction and source to vehicle transaction type"""
    if source and "expense" in source.lower():
        return "expense"
    elif direction and direction.lower() == "out":
        return "bought"
    elif direction and direction.lower() == "in":
        return "sold"
    return None

def _enum_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    return str(getattr(v, "value", v))

def _encode_cursor(txn_date: date, txn_id: int) -> str:
    return f"{txn_date.isoformat()}|{txn_id}"

def _decode_cursor(cursor_str: Optional[str]) -> Tuple[Optional[date], Optional[int]]:
    if not cursor_str:
        return None, None
    try:
        date_str, id_str = cursor_str.split("|")
        return date.fromisoformat(date_str), int(id_str)
    except (ValueError, AttributeError):
        return None, None

# ───────────────────────── builders ─────────────────────────
def _plain_rows(rows_iter: Iterable[tuple], db: Session = None) -> List[Row]:
    out: List[Row] = []
    for lt, fn, hp, loan_id, dc in rows_iter:
        # Get vehicle info if this is a vehicle transaction
        vehicle_info = {}
        vehicle_transaction_type = None
        
        if lt.ref_id and lt.source in VEH_SOURCES and db:
            vehicle_info = _get_vehicle_info(db, lt.ref_id)
            vehicle_transaction_type = _get_vehicle_transaction_type(
                _enum_str(lt.direction) or "", 
                lt.source or ""
            )
        
        out.append(
            Row(
                txn_id=lt.txn_id,
                last_txn_id=lt.txn_id,
                txn_date=lt.txn_date,
                direction=_enum_str(lt.direction) or "",
                amount=float(lt.amount or 0),
                source=lt.source or "",
                collector=_enum_str(lt.collector),
                ref_id=lt.ref_id,
                customer_id=lt.customer_id or 0,
                loan_id=loan_id,
                full_name=fn or "Unknown Customer",
                hp_id=str(hp or ""),
                pay_mode=_enum_str(lt.pay_mode) or "",
                note=lt.note,
                expense_type=lt.note,
                dc=int(dc or 0) if lt.source and "loan" in lt.source.lower() else None,
                due=lt.due,
                # Vehicle information
                vehicle_id=vehicle_info.get("vehicle_id"),
                vehicle_name=vehicle_info.get("vehicle_name"),
                vehicle_model=vehicle_info.get("vehicle_model"),
                vehicle_num=vehicle_info.get("vehicle_num"),
                vehicle_transaction_type=vehicle_transaction_type,
            )
        )
    return out

def _bundle_dues(rows_iter: Iterable[tuple]) -> Dict[Tuple[int, int], DuesBundle]:
    bundles: Dict[Tuple[int, int], Dict[str, Any]] = {}
    processed_txn_ids: Dict[Tuple[int, int], set] = {}

    for lt, fn, hp, _loan_id, _dc in rows_iter:
        # Skip transactions without customer_id (e.g., deposits, investments)
        if lt.customer_id is None:
            continue
        key = (lt.txn_group, lt.customer_id)
        
        # Initialize bundle if not exists
        if key not in bundles:
            bundles[key] = {
                "txn_group": lt.txn_group,
                "customer_id": lt.customer_id,
                "full_name": fn or "Unknown Customer",
                "hp_id": str(hp or ""),
                "collector": _enum_str(lt.collector),
                "txn_date": lt.txn_date,
                "dues": 0.0,
                "penalty": 0.0,
                "_due_set": set(),
                "last_txn_id": lt.txn_id,
            }
            processed_txn_ids[key] = set()
        
        b = bundles[key]
        
        # Avoid duplicate transaction processing within the same bundle
        if lt.txn_id in processed_txn_ids[key]:
            continue
        processed_txn_ids[key].add(lt.txn_id)
        
        if lt.txn_date and lt.txn_date > b["txn_date"]:
            b["txn_date"] = lt.txn_date
        if lt.txn_id and lt.txn_id > b["last_txn_id"]:
            b["last_txn_id"] = lt.txn_id

        if "penalty" in (lt.source or "").lower():
            b["penalty"] += float(lt.amount or 0)
        else:
            b["dues"] += float(lt.amount or 0)

        if lt.due is not None:
            b["_due_set"].add(lt.due)

    out: Dict[Tuple[int, int], DuesBundle] = {}
    for k, raw in bundles.items():
        due_nums = sorted(raw.pop("_due_set"))
        due_range = (
            "" if not due_nums
            else f"{due_nums[0]}" if len(due_nums) == 1
            else f"{due_nums[0]}-{due_nums[-1]}"
        )
        raw["due_range"] = due_range
        out[k] = DuesBundle(**raw)
    return out

# ───────────────────────── main endpoint ─────────────────────────
@router.get("/get_ledger")
async def get_ledger(
    finance_id: int = Query(...),
    start: Optional[date] = Query(None),
    end: Optional[date] = Query(None),
    cursor: Optional[str] = Query(None, description="Encoded cursor: date|id"),
    q: Optional[str] = Query(None, description="hp-id or name (≥2 chars) / vehicle search"),
    kind: Optional[str] = Query(None, description="loan | collection | expense | vehicle | investment"),
    page_size: int = Query(20, le=100),
    db: Session = Depends(get_db),
):
    finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"
    logger.info(
        "LEDGER: request finance_id=%s finance_name=%s",
        finance_id,
        finance_name
    )

    # Calculate amount in hand directly from ledger_txn using direction + collector
    amount_in_hand, office_amt, owner_amt = calculate_amount_in_hand_from_ledger(db, finance_id)
    
    # Decode cursor
    cursor_date, cursor_id = _decode_cursor(cursor)
    
    # Create base query
    base = (
        select(
            LT,
            Customer.full_name,
            Customer.hp_id,
            Loan.loan_id,
            func.coalesce(Loan.dc, 0).label("dc"),
        )
        .outerjoin(Customer, Customer.customer_id == LT.customer_id)
        .outerjoin(Loan, Loan.customer_id == LT.customer_id)
        .where(LT.finance_id == finance_id)
    )

    # Apply date filters
    if start and end:
        base = base.where(LT.txn_date.between(start, end))
    elif start:
        base = base.where(LT.txn_date >= start)
    elif end:
        base = base.where(LT.txn_date <= end)

    # Apply search filter
    if q:
        if q.isdigit():
            base = base.where(Customer.hp_id == q)
        elif len(q) >= 2:
            base = base.where(Customer.full_name.ilike(f"%{q}%"))

    # Apply cursor pagination
    if cursor_date and cursor_id:
        base = base.where(
            or_(
                LT.txn_date < cursor_date,
                and_(LT.txn_date == cursor_date, LT.txn_id < cursor_id),
            )
        )
    
    # Always order by date and ID
    base = base.order_by(desc(LT.txn_date), desc(LT.txn_id))

    # Handle specialized views
    if kind == "loan":
        rows = db.execute(base.where(LT.source.ilike("%loan%")).limit(page_size + 1)).all()
        items = _plain_rows(rows[:page_size], db)
        has_next = len(rows) > page_size
        next_cursor = _encode_cursor(items[-1].txn_date, items[-1].last_txn_id) if has_next and items else None
        
        return {
            "status": 200,
            "data": Page(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    if kind == "expense":
        stmt = base.where(
            or_(LT.source == "expense", LT.source.ilike("%expense%")),
            ~LT.source.in_(["deposit received", "deposit given", "deposit interest"])
        )
        rows = db.execute(stmt.limit(page_size + 1)).all()
        items = _plain_rows(rows[:page_size], db)
        has_next = len(rows) > page_size
        next_cursor = _encode_cursor(items[-1].txn_date, items[-1].last_txn_id) if has_next and items else None
        
        return {
            "status": 200,
            "data": Page(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    if kind == "collection":
        # For collection view, we need to ensure complete bundles
        due_condition = or_(*[LT.source.ilike(f"%{key}%") for key in DUES_KEYS])
        stmt = base.where(due_condition, LT.customer_id.isnot(None))
        
        # Fetch larger batch to ensure complete bundles
        rows = db.execute(stmt.limit(page_size * 10)).all()
        bundles = _bundle_dues(rows)
        bundles_list = sorted(
            list(bundles.values()),
            key=lambda b: (b.txn_date, b.last_txn_id),
            reverse=True,
        )
        
        # Ensure complete bundles in final page
        final_bundles = []
        current_bundle_keys = set()
        
        for bundle in bundles_list:
            key = (bundle.txn_group, bundle.customer_id)
            if key not in current_bundle_keys:
                if len(final_bundles) < page_size:
                    final_bundles.append(bundle)
                    current_bundle_keys.add(key)
                else:
                    break
        
        has_next = len(bundles_list) > len(final_bundles)
        next_cursor = _encode_cursor(final_bundles[-1].txn_date, final_bundles[-1].last_txn_id) if has_next and final_bundles else None

        return {
            "status": 200,
            "data": Page(
                items=final_bundles,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    if kind == "vehicle":
        stmt = base.where(LT.ref_id.isnot(None), LT.source.in_(VEH_SOURCES))
        rows = db.execute(stmt.limit(page_size + 1)).all()
        items = _plain_rows(rows[:page_size], db)
        has_next = len(rows) > page_size
        next_cursor = _encode_cursor(items[-1].txn_date, items[-1].last_txn_id) if has_next and items else None
        
        return {
            "status": 200,
            "data": Page(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    if kind == "investment":
        stmt = base.where(or_(LT.source == "investment", LT.source.ilike("%investment%")))
        rows = db.execute(stmt.limit(page_size + 1)).all()
        items = _plain_rows(rows[:page_size], db)
        has_next = len(rows) > page_size
        next_cursor = _encode_cursor(items[-1].txn_date, items[-1].last_txn_id) if has_next and items else None

        return {
            "status": 200,
            "data": Page(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    if kind == "deposit":
        stmt = base.where(or_(LT.source == "deposit received", LT.source == "deposit given", LT.source == "deposit interest", LT.source == "deposit interest received"))
        rows = db.execute(stmt.limit(page_size + 1)).all()
        items = _plain_rows(rows[:page_size], db)
        has_next = len(rows) > page_size
        next_cursor = _encode_cursor(items[-1].txn_date, items[-1].last_txn_id) if has_next and items else None

        return {
            "status": 200,
            "data": Page(
                items=items,
                has_next=has_next,
                next_cursor=next_cursor,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    # ───────────────────────── MIXED VIEW (Smart Per-Bundle Dynamic Fetching) ─────────────────────────
    # Fetch base rows, then dynamically complete ONLY the bundles we need for this page

    # Step 1: Fetch initial batch - conservative size, will expand per bundle as needed
    initial_fetch_size = page_size * 5  # Fetch 100 rows initially (5x page_size of 20)
    paginated_rows = db.execute(base.limit(initial_fetch_size)).all()

    if not paginated_rows:
        return {
            "status": 200,
            "data": Page(
                items=[],
                has_next=False,
                next_cursor=None,
                amount_in_hand=amount_in_hand,
                office=office_amt,
                owner=owner_amt,
            ),
        }

    # Step 2: Process rows ONE BY ONE and stop when we have enough items
    # This ensures we only complete bundles we actually need
    all_items = []
    processed_txn_ids = set()
    processed_due_bundles = set()

    for row in paginated_rows:
        # Stop if we already have more than enough items
        if len(all_items) >= page_size * 2:  # Get 2x to ensure we have enough after sorting
            break

        lt, fn, hp, loan_id, dc = row
        src = (lt.source or "").lower()

        # Skip already processed transactions
        if lt.txn_id in processed_txn_ids:
            continue
        processed_txn_ids.add(lt.txn_id)

        # Handle DUE transactions - fetch complete bundle dynamically
        if _is_due(src) and lt.txn_group and lt.customer_id is not None:
            bundle_key = (lt.txn_group, lt.customer_id)

            # Skip if we already processed this bundle
            if bundle_key in processed_due_bundles:
                continue
            processed_due_bundles.add(bundle_key)

            # Dynamically fetch ALL transactions for THIS specific bundle
            complete_dues_query = (
                select(LT, Customer.full_name, Customer.hp_id, Loan.loan_id, func.coalesce(Loan.dc, 0).label("dc"))
                .outerjoin(Customer, Customer.customer_id == LT.customer_id)
                .outerjoin(Loan, Loan.customer_id == LT.customer_id)
                .where(
                    LT.finance_id == finance_id,
                    LT.txn_group == lt.txn_group,
                    LT.customer_id == lt.customer_id,
                    or_(*[LT.source.ilike(f"%{key}%") for key in DUES_KEYS])
                )
            )

            # Apply date filters
            if start and end:
                complete_dues_query = complete_dues_query.where(LT.txn_date.between(start, end))
            elif start:
                complete_dues_query = complete_dues_query.where(LT.txn_date >= start)
            elif end:
                complete_dues_query = complete_dues_query.where(LT.txn_date <= end)

            # Apply search filter if present
            if q:
                if q.isdigit():
                    complete_dues_query = complete_dues_query.where(Customer.hp_id == q)
                elif len(q) >= 2:
                    complete_dues_query = complete_dues_query.where(Customer.full_name.ilike(f"%{q}%"))

            # Fetch complete bundle (could be 1 or 1000 transactions)
            bundle_data = db.execute(complete_dues_query).all()

            # Mark all transactions in this bundle as processed
            for bundle_row in bundle_data:
                processed_txn_ids.add(bundle_row[0].txn_id)

            # Create the bundle
            bundle_dict = _bundle_dues(bundle_data)
            if bundle_dict:
                all_items.extend(bundle_dict.values())

        # Handle VEHICLE transactions
        elif lt.ref_id is not None and lt.source in VEH_SOURCES:
            vehicle_item = _plain_rows([row], db)
            all_items.extend(vehicle_item)

        # Handle REGULAR transactions (loans, expenses, etc.)
        else:
            regular_item = _plain_rows([row], db)
            all_items.extend(regular_item)

    # Step 3: Sort all items by date and transaction ID
    all_items.sort(key=lambda x: (x.txn_date, x.last_txn_id), reverse=True)

    # Step 4: Apply final pagination while preserving bundle integrity
    final_items = []
    seen_bundles = set()
    
    for item in all_items:
        if isinstance(item, DuesBundle):
            bundle_key = (item.txn_group, item.customer_id)
            if bundle_key not in seen_bundles:
                if len(final_items) < page_size:
                    final_items.append(item)
                    seen_bundles.add(bundle_key)
                else:
                    break
        else:
            if len(final_items) < page_size:
                final_items.append(item)
            else:
                break

    # Step 5: Efficient pagination handling
    # Check if there are more items (bundles or transactions) beyond our current page
    has_next = False
    next_cursor = None

    if final_items:
        last_item = final_items[-1]
        last_date = last_item.txn_date
        last_id = last_item.last_txn_id

        # Smart detection: Check if we had more items in all_items than final_items
        # This means there are definitely more items to show
        if len(all_items) > len(final_items):
            has_next = True
        else:
            # Also check if there are more transactions in the database
            check_more_query = (
                select(func.count(LT.txn_id))
                .where(
                    LT.finance_id == finance_id,
                    or_(
                        LT.txn_date < last_date,
                        and_(LT.txn_date == last_date, LT.txn_id < last_id)
                    )
                )
            )

            # Apply the same filters as the main query
            if start and end:
                check_more_query = check_more_query.where(LT.txn_date.between(start, end))
            elif start:
                check_more_query = check_more_query.where(LT.txn_date >= start)
            elif end:
                check_more_query = check_more_query.where(LT.txn_date <= end)

            if q:
                check_more_query = check_more_query.outerjoin(Customer, Customer.customer_id == LT.customer_id)
                if q.isdigit():
                    check_more_query = check_more_query.where(Customer.hp_id == q)
                elif len(q) >= 2:
                    check_more_query = check_more_query.where(Customer.full_name.ilike(f"%{q}%"))

            more_count = db.execute(check_more_query).scalar() or 0
            has_next = more_count > 0

        if has_next:
            # Fix for bundle cursor collision: For DuesBundle, we need to ensure we move past
            # all transactions in the bundle by using a more aggressive cursor strategy
            if hasattr(last_item, 'txn_group') and last_item.txn_group:
                # For bundles, query for the minimum transaction ID in this specific bundle
                # to ensure we skip past ALL transactions in this bundle
                bundle_min_query = (
                    select(func.min(LT.txn_id))
                    .where(
                        LT.finance_id == finance_id,
                        LT.txn_group == last_item.txn_group,
                        LT.customer_id == getattr(last_item, 'customer_id', None),
                        LT.txn_date == last_date
                    )
                )
                min_txn_id = db.execute(bundle_min_query).scalar()

                # Use the minimum transaction ID minus 1 to ensure we move past this bundle
                cursor_id = min_txn_id - 1 if min_txn_id else last_id
                next_cursor = _encode_cursor(last_date, cursor_id)
            else:
                next_cursor = _encode_cursor(last_date, last_id)

    return {
        "status": 200,
        "data": Page(
            items=final_items,
            has_next=has_next,
            next_cursor=next_cursor,
            amount_in_hand=amount_in_hand,
            office=office_amt,
            owner=owner_amt,
        ),
    }

# ───────────────────────── group summary ─────────────────────────
class VehicleInfo(BaseModel):
    vehicle_id: int
    vehicle_type: Optional[str]
    vehicle_name: Optional[str]
    vehicle_model: Optional[str]
    registration_no: Optional[str]
    est_value: Optional[float]
    photo_id: Optional[int]

class Summary(BaseModel):
    txn_group: int
    customer_id: int
    full_name: str
    hp_id: str
    collector: str
    paid_date: date
    due_range: str
    total_principal: float
    total_interest: float
    total_penalty: float
    total_dues: float
    vehicles: List[VehicleInfo]
    office_amount: Optional[float] = None
    owner_amount: Optional[float] = None
    loan_id: Optional[int] = None

class GroupSummaryResponse(BaseModel):
    summary: Summary

def _vehicle_list(customer_id: int, db: Session) -> List[VehicleInfo]:
    rows = db.execute(select(Vehicle).where(Vehicle.customer_id == customer_id)).scalars().all()
    return [
        VehicleInfo(
            vehicle_id=v.vehicle_id,
            vehicle_type=v.vehicle_type,
            vehicle_name=v.vehicle_name,
            vehicle_model=v.vehicle_model,
            registration_no=v.registration_no,
            est_value=float(v.est_value) if v.est_value else None,
            photo_id=v.photo_id,
        )
        for v in rows
    ]

@router.get("/group_summary")
async def group_summary(
    finance_id: int = Query(...),
    txn_group: int = Query(..., ge=0),
    customer_id: int = Query(..., ge=0),
    db: Session = Depends(get_db),
):
    logger.info(
        f"group_summary called: finance_id={finance_id}, txn_group={txn_group}, customer_id={customer_id}"
    )
    rows = db.execute(
        select(LT, Customer.full_name, Customer.hp_id, Loan.loan_id)
        .join(Customer, Customer.customer_id == LT.customer_id)
        .outerjoin(Loan, Loan.customer_id == Customer.customer_id)
        .where(
            LT.txn_group == txn_group,
            LT.customer_id == customer_id,
            LT.finance_id == finance_id,
        )
        .order_by(LT.txn_id.asc())
    ).all()
    
    if not rows:
        raise HTTPException(status_code=404, detail="No rows for that group")

    lt0, fn, hp, loan_id0 = rows[0]
    collector = str(getattr(lt0.collector, "value", lt0.collector))
    paid_date = lt0.txn_date

    principal_sum = interest_sum = penalty_sum = 0.0
    due_set = set()

    for lt, *_ in rows:
        src = lt.source.lower()
        if "penalty" in src:
            penalty_sum += float(lt.amount)
        elif "principal" in src:
            principal_sum += float(lt.amount)
        elif "interest" in src:
            interest_sum += float(lt.amount)
        if lt.due is not None:
            due_set.add(lt.due)

    total_dues = principal_sum + interest_sum
    due_range = (
        "" if not due_set else f"{min(due_set)}" if len(due_set) == 1 else f"{min(due_set)}-{max(due_set)}"
    )

    office_amt = owner_amt = None
    if collector == "both":
        res = db.execute(
            select(
                func.max(LT.office_amount).label("office"),
                func.max(LT.owner_amount).label("owner"),
            )
            .where(LT.txn_group == txn_group, LT.customer_id == customer_id)
        ).first()
        office_amt = float(res.office) if res and res.office else 0.0
        owner_amt = float(res.owner) if res and res.owner else 0.0

    summary = Summary(
        txn_group=txn_group,
        customer_id=customer_id,
        full_name=fn,
        hp_id=str(hp or ""),
        collector=collector,
        paid_date=paid_date,
        due_range=due_range,
        total_principal=principal_sum,
        total_interest=interest_sum,
        total_penalty=penalty_sum,
        total_dues=total_dues,
        vehicles=_vehicle_list(customer_id, db),
        office_amount=office_amt,
        owner_amount=owner_amt,
        loan_id=loan_id0,
    )

    return {"status": 200, "data": GroupSummaryResponse(summary=summary)}
