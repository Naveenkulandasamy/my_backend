from __future__ import annotations
import calendar
import json
import logging
from datetime import date
import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import List, Optional
from sqlalchemy.dialects.mysql import insert as mysql_insert
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request, Query
from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update, func, text, or_, literal, case
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import get_db
from models import (
    Address, Customer, CustomerPhone, Guarantor, Loan, LoanSchedule, PayMode, RollupDaily, AuthUser, LedgerTxn,
    Vehicle, LoanStatus, ReHpTracking, Finance, ExpoToken
)
from services.amount_in_hand_service import AmountInHandService
from datetime import date
from decimal import Decimal
from typing import List, Tuple
from dateutil.relativedelta import relativedelta
from routes.owner.overall_financials import full_recompute_all_months
from routes.notifications import send_expo_notifications

router = APIRouter(prefix="/create_loan", tags=["Loans"])
logger = logging.getLogger("routes.owner.create_loan")

async def send_loan_notification_task(finance_id: int, customer_name: str, hp_id: str,
                                    loan_amount: float, dc_amount: float,
                                    principal_per_due: float, interest_per_due: float,
                                    term_months: int, user_role: str, loan_date: date):
    """
    Send notification to owner tokens when office user creates a loan for today's date
    """
    try:
        # 1. Check if user role is office
        if user_role != "office":
            print(f"❌ SKIPPING LOAN NOTIFICATION: User role is {user_role}, not office")
            return {"status": "skipped", "reason": "Only office role triggers loan notifications"}

        # 2. Check if loan date is today
        if loan_date != date.today():
            print(f"❌ SKIPPING LOAN NOTIFICATION: Loan date {loan_date} is not today")
            return {"status": "skipped", "reason": "Notifications only sent for today's loan creation"}

        # 3. Get finance details (finance_id, finance name) - need new DB session
        from database import get_db
        db = next(get_db())

        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            print(f"❌ Finance not found for ID: {finance_id}")
            return {"status": "error", "reason": "Finance not found"}

        finance_name = finance.name or f"Finance {finance_id}"

        # 4. Get owner phone numbers from finance table's owner_names field
        if not finance.owner_name:
            print(f"❌ No owner_names found in finance table for finance {finance_id}")
            return {"status": "no_owners", "reason": "No owner_names found in finance table"}

        # Extract phone numbers from owner_names structure [{name:phone}]
        owner_phones = []
        try:
            import json
            if isinstance(finance.owner_name, str):
                owner_data = json.loads(finance.owner_name)
            else:
                owner_data = finance.owner_name

            # Handle both list and dict formats
            if isinstance(owner_data, list):
                for owner_entry in owner_data:
                    if isinstance(owner_entry, dict):
                        for name, phone in owner_entry.items():
                            owner_phones.append(str(phone))
            elif isinstance(owner_data, dict):
                for name, phone in owner_data.items():
                    owner_phones.append(str(phone))

        except Exception as e:
            print(f"❌ Error parsing owner_names: {e}")
            return {"status": "error", "reason": f"Error parsing owner_names: {e}"}

        if not owner_phones:
            print(f"❌ No phone numbers extracted from owner_names")
            return {"status": "no_owners", "reason": "No phone numbers found in owner_names"}

        print(f"✅ Found {len(owner_phones)} owner phone numbers from finance table: {owner_phones}")

        # 5. Get all active and logged-in expo tokens for owners
        expo_tokens = db.query(ExpoToken).filter(
            ExpoToken.mobile_number.in_(owner_phones),
            ExpoToken.finance_id == finance_id,
            ExpoToken.role == "owner",
            ExpoToken.is_active == True,
            ExpoToken.is_logged_in == True
        ).all()

        if not expo_tokens:
            print(f"❌ No active logged-in expo tokens found for owners")
            return {"status": "no_tokens", "reason": "No active logged-in expo tokens found for owners"}

        print(f"✅ Found {len(expo_tokens)} active expo tokens for owners")

        # 6. Prepare notification content with all required loan details
        title = f"💰 {loan_amount} - New Loan "

        # Calculate due amount (principal + interest per due)
        due_amount = principal_per_due + interest_per_due

        body_parts = [
            f"▪️ Finance: {finance_name}",
            f"▪️ Customer: {customer_name}",
            f"▪️ HP ID: {hp_id}",
            f"▪️ Loan Amount: ₹{loan_amount:,.2f}",
            f"▪️ DC Amount: ₹{dc_amount:,.2f}",
            f"▪️ Due Amount: ₹{due_amount:,.2f}",
            f"▪️ Due Month: {term_months}"
        ]

        body = "\n".join(body_parts)

        # 7. Send notifications to all expo tokens
        expo_messages = []
        for token in expo_tokens:
            message = {
                "to": token.expo_token,
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": {
                    "type": "loan_creation",
                    "finance_id": finance_id,
                    "customer_name": customer_name,
                    "hp_id": hp_id,
                    "loan_amount": loan_amount,
                    "dc_amount": dc_amount,
                    "due_amount": due_amount,
                    "term_months": term_months,
                    "date": loan_date.isoformat()
                }
            }
            expo_messages.append(message)

        print(f"📱 Sending loan notifications to {len(expo_messages)} devices")

        # Send notifications using existing working function
        expo_results = await send_expo_notifications(expo_messages)

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")

        print(f"✅ Loan notification sent successfully to {success_count}/{len(expo_messages)} tokens")

        return {
            "status": "sent",
            "message": f"Loan notifications sent to {success_count} owner devices",
            "details": {
                "finance_name": finance_name,
                "successful_sends": success_count,
                "total_tokens": len(expo_tokens),
                "customer_name": customer_name,
                "hp_id": hp_id,
                "loan_amount": loan_amount,
                "due_amount": due_amount
            }
        }

    except Exception as e:
        print(f"❌ Error in send_loan_notification_task: {str(e)}")
        return {"status": "error", "message": str(e)}


def insert_and_pk(conn: Session, table, **vals) -> int:
    res = conn.execute(insert(table).values(**vals))
    return res.lastrowid

def ceil50(x: Decimal) -> Decimal:
    return Decimal("50") * (x / 50).quantize(0, ROUND_CEILING)

def round50(x: Decimal) -> Decimal:
    return Decimal("50") * (x / 50).quantize(0, ROUND_HALF_UP)

def flat_interest(amount: Decimal, rate: Decimal) -> Decimal:
    return round(amount * rate / 100)

def add_months(d: date, months: int) -> date:
    return d + relativedelta(months=months)

def build_schedule(
    amount: Decimal,
    term:   int,
    p_due:  Decimal,
    i_due:  Decimal,
    first:  date,
) -> List[Tuple[date, Decimal, Decimal]]:
    """
    Return a list of (due_date, principal_due, interest_due)
    where the first due_date is first + 1 month,
    and then +2, +3, … up to term months.
    """
    sched: List[Tuple[date, Decimal, Decimal]] = []
    for n in range(1, term + 1):
        due = add_months(first, n)
        sched.append((due, p_due, i_due))
    return sched

class AddressIn(BaseModel):
    relationship_type: Optional[str] = "S/O"
    relationship_name: Optional[str] = None
    line1: Optional[str] = None
    line2: Optional[str] = None
    landmark: Optional[str] = None
    city : Optional[str] = None
    state: Optional[str] = None
    pincode: str
    latitude : Optional[Decimal] = None
    longitude: Optional[Decimal] = None
    is_primary: bool = False

class PhoneIn(BaseModel):
    number: str
    label: str = "Personal"

class VehicleIn(BaseModel):
    vehicle_name : str
    vehicle_model: str
    registration_no: str
    est_value    : Decimal
    vehicle_type : str
    owner        : int
    colour       : str
    veh_photo_id : Optional[int] = None
    rc_photo_id  : Optional[int] = None

class WizardPayload(BaseModel):
    finance_id : int
    hp_id      : str
    hp_date : date
    loan_date: Optional[date]=None
    user_role: Optional[str] = None
    full_name  : str
    job        : Optional[str] = None
    aadhaar    : Optional[str] = None

    # ReHP fields - flexible linking
    is_rehp: bool = False
    linked_from_hp_id: Optional[str] = None  # HP ID this loan is linked from (can be any HP)
    addresses  : List[AddressIn] = Field(min_items=1)
    phones     : List[PhoneIn]   = Field(min_items=1)
    primary_phone: str
    guarantor_name : Optional[str]='NA'
    guarantor_job  : Optional[str] = None
    guarantor_phone: Optional[str]='NA'
    guarantor_addr : Optional[AddressIn] = None  # Single address (backward compatibility)
    guarantor_addresses : Optional[List[AddressIn]] = None  # Multiple addresses (new format)

    vehicles : List[VehicleIn] = Field(min_items=1)

    loan_amount        : Decimal
    term_months        : int
    interest_rate      : Decimal
    first_due          : date
    principal_per_due  : Decimal
    interest_per_due   : Decimal
    loan_type          : str = "normal"  # 'normal' or 'binding'

    doc_charge : Decimal = Decimal(0)
    pay_mode   : PayMode
    collector  : str
    office_part: Optional[int]
    owner_part: Optional[int]

    client_pic:Optional[List[int]] = None  # List of S3 URLs
    guarantor_pic:Optional[List[int]] = None  # List of S3 URLs
    vehicle_pic:Optional[List[int]] = None  # List of S3 URLs


def get_rehp_chain_root(db: Session, finance_id: int, hp_id: str) -> str:
    """
    Get the root HP ID for a given HP (traverses the chain backwards to find root).
    """
    # Check if this HP is already in a ReHP chain
    rehp_record = (
        db.query(ReHpTracking)
        .filter(
            ReHpTracking.finance_id == finance_id,
            ReHpTracking.current_hp_id == hp_id
        )
        .first()
    )

    if rehp_record:
        return rehp_record.root_hp_id
    else:
        # This HP is not in any chain, so it's potentially a root
        return hp_id


def validate_rehp_linking(db: Session, finance_id: int, current_hp_id: str, linked_from_hp_id: str) -> dict:
    """
    Validate that ReHP linking is valid and return chain info.
    """
    # 1. Check if linked_from_hp_id exists
    linked_from_customer = db.scalar(
        select(Customer)
        .where(Customer.finance_id == finance_id, Customer.hp_id == linked_from_hp_id)
    )
    if not linked_from_customer:
        raise HTTPException(404, f"Linked HP ID '{linked_from_hp_id}' not found in this finance")

    # 2. Check if current HP ID already exists (should not)
    current_exists = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(Customer.finance_id == finance_id, Customer.hp_id == current_hp_id)
    )
    if current_exists:
        raise HTTPException(409, f"HP ID '{current_hp_id}' already exists for this finance")

    # 3. Prevent circular linking (current HP cannot be in the chain of linked_from HP)
    root_hp_id = get_rehp_chain_root(db, finance_id, linked_from_hp_id)

    # Get full chain to check for circular reference
    chain_hp_ids = get_full_chain_hp_ids(db, finance_id, root_hp_id)
    if current_hp_id in chain_hp_ids:
        raise HTTPException(400, f"Circular reference detected: HP '{current_hp_id}' already exists in the chain")

    # 4. Calculate chain position
    linked_from_position = 1  # Default position for root
    if linked_from_hp_id != root_hp_id:
        # Find position of linked_from HP
        linked_from_record = (
            db.query(ReHpTracking)
            .filter(
                ReHpTracking.finance_id == finance_id,
                ReHpTracking.current_hp_id == linked_from_hp_id
            )
            .first()
        )
        linked_from_position = linked_from_record.chain_position if linked_from_record else 1

    new_position = linked_from_position + 1

    return {
        "root_hp_id": root_hp_id,
        "chain_position": new_position,
        "linked_from_customer_id": linked_from_customer.customer_id
    }


def get_full_chain_hp_ids(db: Session, finance_id: int, root_hp_id: str) -> list[str]:
    """
    Get all HP IDs in a ReHP chain given the root HP ID.
    """
    chain_records = (
        db.query(ReHpTracking.current_hp_id)
        .filter(
            ReHpTracking.finance_id == finance_id,
            ReHpTracking.root_hp_id == root_hp_id
        )
        .all()
    )

    return [record.current_hp_id for record in chain_records]


@router.get("/validate_hp_id")
async def validate_hp_id(
    finance_id: int = Query(...),
    hp_id: str = Query(...),
    db: Session = Depends(get_db),
):
    """
    Validate if HP ID is available for use in the given finance.
    Used when user moves from calculator to client form.
    """
    try:
        # Check if HP ID already exists for this finance
        exists = db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(
                Customer.finance_id == finance_id,
                Customer.hp_id == hp_id
            )
        )

        if exists:
            return {
                "status": 400,
                "available": False,
                "message": f"HP ID '{hp_id}' already exists. Please choose another HP ID."
            }
        else:
            return {
                "status": 200,
                "available": True,
                "message": f"HP ID '{hp_id}' is available."
            }

    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error validating HP ID: {exc}")

@router.get("/next_hp_id")
async def next_hp(
    finance_id: int = Query(...),
    db: Session = Depends(get_db),
):
    import re

    # For flexible ReHP system, we just generate the next regular HP ID
    # Users can manually specify any HP ID they want for ReHP linking

    # Regular HP ID generation logic
    # Get all hp_ids and group by series pattern
    all_hp_ids = db.scalars(
        select(Customer.hp_id)
        .where(Customer.finance_id == finance_id)
    ).all()

    if not all_hp_ids:
        return {"status": 200, "data": "1"}

    # Group HP IDs by their series pattern and find the highest in each series
    def extract_series_info(hp_id):
        match = re.match(r'^([A-Za-z]*)(\d+)([A-Za-z]*)$', str(hp_id))
        if match:
            prefix, number, suffix = match.groups()
            return (prefix, int(number), suffix)
        try:
            return ("", int(hp_id), "")
        except:
            return ("", 0, "")

    # Group by exact series pattern including position of letters
    series_groups = {}
    for hp_id in all_hp_ids:
        prefix, number, suffix = extract_series_info(hp_id)

        # Create unique series key that distinguishes prefix vs suffix patterns
        if prefix and suffix:
            series_key = f"{prefix}#{suffix}"  # e.g. "A#B"
        elif prefix:
            series_key = f"{prefix}#"  # e.g. "B#", "A#"
        elif suffix:
            series_key = f"#{suffix}"  # e.g. "#A", "#B"
        else:
            series_key = "#"  # pure numeric

        if series_key not in series_groups:
            series_groups[series_key] = []
        series_groups[series_key].append((hp_id, number))

    # Find the most recently created customer to determine which series to continue
    latest_customer = db.execute(
        select(Customer)
        .where(Customer.finance_id == finance_id)
        .order_by(Customer.customer_id.desc())
        .limit(1)
    ).scalar_one_or_none()

    if not latest_customer:
        return {"status": 200, "data": "1"}

    latest_customer_hp = latest_customer.hp_id
    latest_prefix, latest_number, latest_suffix = extract_series_info(latest_customer_hp)

    # Determine which series the latest customer belongs to
    if latest_prefix and latest_suffix:
        latest_series_key = f"{latest_prefix}#{latest_suffix}"
    elif latest_prefix:
        latest_series_key = f"{latest_prefix}#"
    elif latest_suffix:
        latest_series_key = f"#{latest_suffix}"
    else:
        latest_series_key = "#"

    # Get the highest HP ID in the same series as the latest customer
    if latest_series_key in series_groups:
        latest_hp_id = max(series_groups[latest_series_key], key=lambda x: x[1])[0]
        selected_series = latest_series_key
    else:
        # Fallback - shouldn't happen but just in case
        latest_hp_id = latest_customer_hp
        selected_series = latest_series_key

    # Extract numeric part and increment
    def get_next_hp_id(hp_id: str) -> str:
        # Pattern to match letters at start, numbers in middle, letters at end
        # e.g., A123, 123A, A123B, 123, HP001
        match = re.match(r'^([A-Za-z]*)(\d+)([A-Za-z]*)$', str(hp_id))

        if match:
            prefix, number, suffix = match.groups()
            next_number = int(number) + 1
            # Preserve leading zeros by maintaining the same width
            if number.startswith('0') and len(number) > 1:
                # Format with leading zeros
                formatted_number = str(next_number).zfill(len(number))
            else:
                formatted_number = str(next_number)
            return f"{prefix}{formatted_number}{suffix}"
        else:
            # If no pattern matches, treat as pure number or append 1
            try:
                return str(int(hp_id) + 1)
            except ValueError:
                return f"{hp_id}1"

    next_id = get_next_hp_id(latest_hp_id)
    return {"status": 200, "data": next_id}

_NUM_FIELDS = (
    "loans","dc","principal","interest","penalty","expense",
    "profit","amount_in_hand","office","owner","due",
    "new_cust","closed_cust","vehicle_bought","vehicle_sold","vehicle_expense"
)

def _zero_out_nulls(row: RollupDaily) -> None:
    for f in _NUM_FIELDS:
        if getattr(row, f, None) is None:
            setattr(row, f, 0)

def get_latest_rollup_for_finance(db: Session, finance_id: int) -> RollupDaily:
    """Get the latest rollup row for this finance_id"""
    return (
        db.query(RollupDaily)
        .filter(RollupDaily.finance_id == finance_id)
        .order_by(RollupDaily.roll_date.desc())
        .first()
    )

def should_carry_forward_balances(db: Session, finance_id: int, roll_date: date) -> bool:
    """
    Determine if we should carry forward balances for this date.
    True if: today OR latest date for this finance
    False if: historical date (not latest)
    """
    if roll_date == date.today():
        return True

    latest_rollup = get_latest_rollup_for_finance(db, finance_id)
    if latest_rollup is None:
        return True  # No previous data, this becomes the latest

    return roll_date >= latest_rollup.roll_date

def _ensure_rollup(db: Session, finance_id: int, roll_date: date, carry_forward: bool) -> RollupDaily:
    """
    Create if missing.
    • If carry_forward=True: carry forward AIH/office/owner from latest prior day.
    • Else: start **all zeros** (do not carry forward for historical dates).
    """
    row = db.get(RollupDaily, (finance_id, roll_date))
    if row:
        _zero_out_nulls(row)
        return row

    aih0 = off0 = own0 = 0
    if carry_forward:
        prev = (
            db.query(RollupDaily)
            .filter(RollupDaily.finance_id == finance_id, RollupDaily.roll_date < roll_date)
            .order_by(RollupDaily.roll_date.desc())
            .first()
        )
        if prev:
            aih0 = int(prev.amount_in_hand or 0)
            off0 = int(prev.office or 0)
            own0 = int(prev.owner or 0)

    row = RollupDaily(
        finance_id=finance_id, roll_date=roll_date,
        loans=0, dc=0, principal=0, interest=0, penalty=0, expense=0, profit=0,
        amount_in_hand=aih0, office=off0, owner=own0, due=0,
        new_cust=0, closed_cust=0, vehicle_bought=0, vehicle_sold=0, vehicle_expense=0,
    )
    db.add(row)
    return row

def ensure_auth_user_customer_role(db: Session, phone_no: str, finance_id: int) -> None:
    user: Optional[AuthUser] = db.scalar(select(AuthUser).where(AuthUser.phone_no == phone_no))
    if not user:
        user = AuthUser(
            phone_no=phone_no,
            customer_ids=[finance_id],
            owner_ids=[],
            partner_ids=[],
            office_ids=[],
        )
        db.add(user)
        return

    if user.customer_ids is None:
        user.customer_ids = []
    if finance_id not in user.customer_ids:
        user.customer_ids.append(finance_id)
    db.add(user)

@router.post("/create", status_code=201)
async def create_loan(
    payload: WizardPayload,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):

    finance = db.query(Finance).filter(Finance.finance_id == payload.finance_id).first()
    finance_name = finance.name if finance and finance.name else "Unknown"
    logger.info("CREATE_LOAN: create request finance_id=%s finance_name=%s hp_id=%s", payload.finance_id, finance_name, payload.hp_id)

    client_pics = payload.client_pic or []
    print("client_pics",client_pics)
    guarantor_pics = payload.guarantor_pic or []
    print("guarantor_pics",guarantor_pics)

    vehicle_pics = payload.vehicle_pic or []
    print("vehicle_pics",vehicle_pics)

    tx_date = payload.loan_date

    # Unique HP-ID per finance
    exists = db.scalar(
        select(func.count())
        .select_from(Customer)
        .where(
            Customer.finance_id == payload.finance_id,
            Customer.hp_id == payload.hp_id
        )
    )
    if exists:
        raise HTTPException(409, "HP-ID already exists for this finance")

    # ReHP validation - flexible linking
    rehp_info = None
    if payload.is_rehp and payload.linked_from_hp_id:
        # Validate flexible ReHP linking
        rehp_info = validate_rehp_linking(
            db, payload.finance_id, payload.hp_id, payload.linked_from_hp_id
        )

    try:
        # 1) Addresses
        addr_ids: List[int] = []
        for a in payload.addresses:
            addr = Address(
                relationship_type=a.relationship_type,
                relationship_name=a.relationship_name,
                line1=a.line1, line2=a.line2, landmark=a.landmark,
                city=a.city, state=a.state,
                pincode=a.pincode, latitude=a.latitude, longitude=a.longitude
            )
            db.add(addr)
            db.flush()
            addr_ids.append(addr.address_id)

        # 2) Customer
        customer = Customer(
            finance_id=payload.finance_id,
            hp_id=payload.hp_id,
            full_name=payload.full_name,
            job=payload.job,
            aadhaar=payload.aadhaar,
            address_id=addr_ids[0],
            address_list=addr_ids,
            vehicle_id=[],  # will fill after vehicles
        )
        db.add(customer)
        db.flush()
        cust_id = customer.customer_id

        # 3) Phones
        for ph in payload.phones:
            db.add(CustomerPhone(
                customer_id=cust_id,
                phone_no=ph.number,
                phone_label=ph.label,
                is_primary=(ph.number == payload.primary_phone)
            ))

        # 4) Guarantor + addresses
        guarantor_address_ids = []
        
        # Handle multiple addresses (new format)
        if payload.guarantor_addresses:
            for addr_data in payload.guarantor_addresses:
                g_addr = Address(
                    relationship_type=addr_data.relationship_type,
                    relationship_name=addr_data.relationship_name,
                    line1=addr_data.line1,
                    line2=addr_data.line2,
                    landmark=addr_data.landmark,
                    city=addr_data.city,
                    state=addr_data.state,
                    pincode=addr_data.pincode,
                    latitude=addr_data.latitude,
                    longitude=addr_data.longitude
                )
                db.add(g_addr)
                db.flush()
                guarantor_address_ids.append(g_addr.address_id)
        
        # Handle single address (backward compatibility)
        elif payload.guarantor_addr:
            g_addr = Address(
                relationship_type=payload.guarantor_addr.relationship_type,
                relationship_name=payload.guarantor_addr.relationship_name,
                line1=payload.guarantor_addr.line1,
                line2=payload.guarantor_addr.line2,
                landmark=payload.guarantor_addr.landmark,
                city=payload.guarantor_addr.city,
                state=payload.guarantor_addr.state,
                pincode=payload.guarantor_addr.pincode,
                latitude=getattr(payload.guarantor_addr, 'latitude', None),
                longitude=getattr(payload.guarantor_addr, 'longitude', None)
            )
            db.add(g_addr)
            db.flush()
            guarantor_address_ids.append(g_addr.address_id)

        # Create guarantor with address_list only
        guar = Guarantor(
            full_name=payload.guarantor_name,
            job=payload.guarantor_job,
            phone_no=payload.guarantor_phone,
            address_list=json.dumps(guarantor_address_ids) if guarantor_address_ids else None
        )
        db.add(guar)
        db.flush()
        customer.guarantor_id = guar.guarantor_id
        db.add(customer)

        # 5) Vehicles (use SAVEPOINT per row to isolate IntegrityError)
        veh_ids: List[int] = []
        for v in payload.vehicles:
            veh = Vehicle(
                customer_id=cust_id,
                vehicle_name=v.vehicle_name,
                vehicle_model=v.vehicle_model,
                registration_no=v.registration_no,
                est_value=v.est_value,
                vehicle_type=v.vehicle_type,
                owner=v.owner,
                colour=v.colour,
                veh_photo_id=v.veh_photo_id,
                rc_photo_id=v.rc_photo_id
            )

            # SAVEPOINT so a failed flush doesn't poison the whole request

            with db.begin_nested():
                db.add(veh)
                db.flush()


            veh_ids.append(veh.vehicle_id)

        customer.vehicle_id = veh_ids
        db.add(customer)

        # 6) Loan
        loan = Loan(
            customer_id=cust_id,
            loan_amount=payload.loan_amount,
            term_months=payload.term_months,
            interest_rate=payload.interest_rate,
            dc=payload.doc_charge,
            status="active",
            balloon_date=payload.loan_date,
            interest_only=(payload.loan_type == "binding"),  # Set True for binding loans
            client_pic=client_pics,
            guarantor_pic=guarantor_pics,
            vehicle_pic=vehicle_pics
        )
        db.add(loan)
        db.flush()
        loan_id = loan.loan_id

        # 6.1) ReHP Tracking - flexible linking
        if payload.is_rehp and payload.linked_from_hp_id and rehp_info:
            rehp_tracking = ReHpTracking(
                finance_id=payload.finance_id,
                current_hp_id=payload.hp_id,
                linked_from_hp_id=payload.linked_from_hp_id,
                customer_id=cust_id,
                loan_id=loan_id,
                chain_position=rehp_info["chain_position"],
                root_hp_id=rehp_info["root_hp_id"]
            )
            db.add(rehp_tracking)
            db.flush()

        # 7) Schedule
        p_due = Decimal(payload.principal_per_due)
        i_due = Decimal(payload.interest_per_due)
        for d, p, i in build_schedule(
            Decimal(payload.loan_amount),
            payload.term_months,
            p_due, i_due,
            payload.loan_date
        ):
            db.add(LoanSchedule(
                loan_id=loan_id,
                due_date=d,
                principal_due=p,
                interest_due=i,
                penalty=0
            ))

        # 8) Ledger entries  (CHANGE #1: set ref_id=loan_id)
        txn_grp = int(datetime.datetime.now().strftime("%Y%m%d%H%M%S"))

        db.add(LedgerTxn(
            finance_id=payload.finance_id,
            txn_group=txn_grp,
            txn_date=payload.loan_date,
            direction="out",                 # loan given
            amount=payload.loan_amount,
            source="loan",
            ref_id=loan_id,                 # ← ADDED
            customer_id=cust_id,
            collector=payload.collector,
            pay_mode=payload.pay_mode,
            office_amount=None,
            owner_amount=None,
        ))

        if payload.doc_charge and Decimal(payload.doc_charge) > 0:
            db.add(LedgerTxn(
                finance_id=payload.finance_id,
                txn_group=txn_grp,
                txn_date=payload.loan_date,
                direction="in",
                amount=payload.doc_charge,
                source="dc",
                ref_id=loan_id,             # ← ADDED
                customer_id=cust_id,
                collector="office",
                pay_mode=payload.pay_mode,
            ))


        loan_amount = Decimal(payload.loan_amount)
        dc_amount = Decimal(payload.doc_charge or 0)

        # PRESERVE: Update rollup fields for business tracking
        should_carry_forward = should_carry_forward_balances(db, payload.finance_id, tx_date)
        rollup = _ensure_rollup(db, payload.finance_id, tx_date, carry_forward=should_carry_forward)

        rollup.loans += int(loan_amount)        # Track loan disbursements
        rollup.dc += int(dc_amount)             # Track document charges
        rollup.profit += int(dc_amount)         # DC contributes to profit
        rollup.new_cust += 1                    # New customer count

        # Calculate net cash flow (loan goes out, dc comes in)
        coll = (payload.collector or "office").lower()
        if coll == "office":
            # Office gives loan, receives DC
            office_delta = -loan_amount + dc_amount  # negative for loan out, positive for dc in
            owner_delta = 0
        elif coll == "owner":
            # Owner gives loan, office receives DC
            office_delta = dc_amount  # office only gets dc
            owner_delta = -loan_amount  # owner gives loan
        else:  # both
            office_part = Decimal(getattr(payload, "office_part", None) or loan_amount)
            owner_part = Decimal(getattr(payload, "owner_part", None) or 0)
            if office_part + owner_part != loan_amount:
                owner_part = loan_amount - office_part

            # Office: gives office_part of loan, receives all DC
            office_delta = -office_part + dc_amount
            # Owner: gives owner_part of loan
            owner_delta = -owner_part

        # CHANGED: Use AmountInHandService ONLY for amount in hand tracking (not rollup.amount_in_hand/office/owner)
        AmountInHandService.apply_transaction_delta(
            finance_id=payload.finance_id,
            delta_office=int(office_delta),
            delta_owner=int(owner_delta),
            db=db,
            source_description=f"Loan creation: HP-{payload.hp_id}, Amount={loan_amount}, DC={dc_amount}"
        )

        # 10) Roles
        ensure_auth_user_customer_role(db, payload.primary_phone, payload.finance_id)

        db.commit()
        
        # Start background recompute for ALL months (don't wait for it)
        print(f"MAIN: Starting background recompute for finance_id={payload.finance_id}")
        background_tasks.add_task(full_recompute_all_months, payload.finance_id)

        # 🔔 Send loan creation notification to owners
        try:
            print(f"🔔 Attempting to send loan creation notification...")
            print(f"   User Role: {payload.user_role}")
            print(f"   Loan Date: {payload.loan_date}")
            print(f"   Finance ID: {payload.finance_id}")
            print(f"   Customer: {payload.full_name}")
            print(f"   HP ID: {payload.hp_id}")

            # Send notification using background task
            background_tasks.add_task(
                send_loan_notification_task,
                finance_id=payload.finance_id,
                customer_name=payload.full_name,
                hp_id=payload.hp_id,
                loan_amount=float(payload.loan_amount),
                dc_amount=float(payload.doc_charge),
                principal_per_due=float(payload.principal_per_due),
                interest_per_due=float(payload.interest_per_due),
                term_months=payload.term_months,
                user_role=payload.user_role or "unknown",
                loan_date=payload.loan_date or payload.hp_date
            )

            print(f"✅ Loan notification task added to background queue")

        except Exception as e:
            # Don't block loan creation on notification failures
            print(f"⚠️ Loan notification error (non-blocking): {str(e)}")
            pass

        return {
            "loan_id": loan_id,
            "txn_group": txn_grp,
            "first_due": payload.first_due
        }

    except HTTPException:
        raise
    except Exception as exc:
        print("Error during loan creation:", exc)
        db.rollback()
        raise HTTPException(500, f"DB error: {exc}")

class PreviewReq(BaseModel):
    finance_id    : int
    loan_amount   : Decimal
    interest_rate : Decimal
    term_months   : int | None = None
    desired_due   : Decimal | None = None
    loan_type     : str = "normal"  # 'normal' or 'binding'

def pick_best_due(amount: Decimal, rate: Decimal, wish: Decimal,
                  term_min=3, term_max=120, is_binding=False):
    i_due = flat_interest(amount, rate)
    best = None
    for term in range(term_min, term_max + 1):
        if is_binding:
            # For binding loans: principal = 0, only interest in monthly due
            p_due = Decimal(0)
            due = i_due  # Only interest
        else:
            # For normal loans: principal + interest
            p_due = ceil50(amount / term)
            due = p_due + i_due
        
        delta = abs(due - wish)
        if best is None or delta < best[0]:
            best = (delta, term, p_due, due)
            if delta == 0:
                break
    _, t, p, d = best
    return t, p, i_due, d

@router.post("/preview_dues")
async def preview(
    req: PreviewReq,
    request: Request,
    db: Session = Depends(get_db),
):
    A = Decimal(req.loan_amount)
    r = Decimal(req.interest_rate)
    is_binding = req.loan_type == "binding"

    print("PreviewReq", req)

    if (req.term_months is None) == (req.desired_due is None):
        raise HTTPException(400, "Provide either term_months or desired_due")
    
    if req.term_months==0:
        raise HTTPException(400, "Please provide atleast 1 month")



    if req.term_months is not None:
        term = req.term_months
        i_due = flat_interest(A, r)
        
        if is_binding:
            # For binding loans: principal = 0, only interest in monthly due
            p_due = Decimal(0)
            due = i_due  # Only interest in monthly payment
        else:
            # For normal loans: principal + interest
            p_due = ceil50(A / term)
            due = p_due + i_due
    else:
        term, p_due, i_due, due = pick_best_due(
            A, r, round50(req.desired_due), is_binding=is_binding
        )

    first_due = date.today()

    print(f"Loan type: {req.loan_type}, Monthly due: {float(due)}")

    return {
        "nearest_due": float(due),
        "principal_per_due": float(p_due),
        "interest_per_due": float(i_due),
        "term_months": term,
        "total_amount": float(A + (i_due * term)),  # Principal + total interest
        "loan_type": req.loan_type
    }

# Response models for rehp APIs
class AllClientHit(BaseModel):
    full_name: str
    hp_id: str
    customer_id: int
    address: dict
    vehicle: Optional[str] = None
    vehicle_no: Optional[str] = None
    status: str  # active, inactive, etc.
    loan_count: int

class AllClientsResponse(BaseModel):
    status: int
    data: List[AllClientHit]
    total_count: Optional[int] = None
    has_more: Optional[bool] = None

class ClientDetailData(BaseModel):
    customer_id: int
    hp_id: str
    full_name: str
    aadhaar: Optional[str] = None
    mobile_numbers: List[dict]  # Changed to support phone objects with label and is_primary
    primary_phone: Optional[str] = None
    address: dict  # Keep for backward compatibility
    addresses: List[dict] = []  # New field for multiple addresses
    guarantor: dict
    vehicles: List[dict]
    loan_history: List[dict]

class ClientDetailResponse(BaseModel):
    status: int
    data: ClientDetailData

# TEST API to debug the issue
@router.get("/rehp/test")
async def test_customer_access(db: Session = Depends(get_db)):
    try:
        # Test basic customer query
        customers = db.query(Customer).limit(1).all()
        if customers:
            c = customers[0]
            return {"customer_id": c.customer_id, "full_name": c.full_name}
        else:
            return {"message": "No customers found"}
    except Exception as e:
        return {"error": str(e)}

# API 1: Search all clients (including inactive ones)
@router.get("/rehp/search_clients", response_model=AllClientsResponse)
async def search_all_clients(
    finance_id: int,
    q: str,
    limit: int = 25,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """
    Search all clients (active and inactive) by name, HP ID, vehicle number, or vehicle name/model
    """
    try:
        # Simple direct query and return the data without complex processing
        # Search by name or HP ID
        search_term = q.strip()
        search_filter = or_(
            Customer.full_name.ilike(f"%{search_term}%"),
            Customer.hp_id.ilike(f"%{search_term}%")
        )

        cust_rows = (
            db.query(Customer)
            .filter(
                Customer.finance_id == finance_id,
                search_filter
            )
            .offset(offset)
            .limit(limit)
            .all()
        )

        total_count = (
            db.query(Customer)
            .filter(
                Customer.finance_id == finance_id,
                search_filter
            )
            .count()
        )
        
        # Get customer IDs for address lookup
        cust_ids = [c.customer_id for c in cust_rows]
        
        # Get addresses for customers
        addresses = {}
        vehicles_data = {}
        if cust_ids:
            for customer in cust_rows:
                # Get address
                if customer.address_id:
                    addr = db.query(Address).filter(Address.address_id == customer.address_id).first()
                    if addr:
                        addresses[customer.customer_id] = {
                            "line1": addr.line1 or "",
                            "line2": addr.line2 or "",
                            "city": addr.city or "",
                            "state": addr.state or "",
                            "pincode": addr.pincode or ""
                        }
                    else:
                        addresses[customer.customer_id] = {}
                else:
                    addresses[customer.customer_id] = {}
                
                # Get vehicles for this customer
                vehicles = db.execute(
                    select(Vehicle)
                    .where(Vehicle.customer_id == customer.customer_id)
                ).scalars().all()
                
                if vehicles:
                    first_vehicle = vehicles[0]  # Get first vehicle for display
                    vehicles_data[customer.customer_id] = {
                        "vehicle": first_vehicle.vehicle_name,
                        "vehicle_no": first_vehicle.registration_no,
                        "all_vehicles": [
                            {
                                "vehicle_id": v.vehicle_id,
                                "vehicle_name": v.vehicle_name,
                                "vehicle_model": v.vehicle_model,
                                "registration_no": v.registration_no,
                                "vehicle_type": v.vehicle_type,
                                "colour": v.colour
                            } for v in vehicles
                        ]
                    }
                else:
                    vehicles_data[customer.customer_id] = {
                        "vehicle": None,
                        "vehicle_no": None,
                        "all_vehicles": []
                    }
        
        results = []
        for customer in cust_rows:
            address_info = addresses.get(customer.customer_id, {})
            vehicle_info = vehicles_data.get(customer.customer_id, {"vehicle": None, "vehicle_no": None, "all_vehicles": []})
            
            results.append({
                "customer_id": int(customer.customer_id),
                "full_name": str(customer.full_name),
                "hp_id": str(customer.hp_id),
                "address": address_info,
                "vehicle": vehicle_info["vehicle"],
                "vehicle_no": vehicle_info["vehicle_no"],
                "vehicles": vehicle_info["all_vehicles"],  # Include all vehicles
                "status": "active",
                "loan_count": 0
            })

        print("results",results)

        return {
            "status": 200, 
            "data": results,
            "total_count": total_count,
            "has_more": offset + limit < total_count
        }

    except HTTPException:
        raise
    except Exception as exc:
        print("exc",exc)
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

# API 2: Get complete client data by hp_id
@router.get("/rehp/client_data", response_model=ClientDetailResponse)
async def get_client_data(
    finance_id: int,
    hp_id: str,
    db: Session = Depends(get_db),
):
    """
    Get complete client data including address, mobile numbers, guarantor, vehicles, and loan history
    """
    try:
        # Get customer basic info
        customer = db.execute(
            select(Customer)
            .where(
                Customer.finance_id == finance_id,
                Customer.hp_id == hp_id
            )
        ).scalar_one_or_none()

        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")

        # Get customer phone numbers (multiple phones structure)
        phones = db.execute(
            select(CustomerPhone)
            .where(CustomerPhone.customer_id == customer.customer_id)
        ).scalars().all()

        phones_sorted = sorted(phones, key=lambda p: 0 if p.is_primary else 1)
        mobile_numbers = [{"phone_no": p.phone_no, "phone_label": p.phone_label, "is_primary": p.is_primary} for p in phones_sorted]
        primary_phone = next((p.phone_no for p in phones if p.is_primary), None)

        # Get customer addresses (multiple addresses structure using address_list)
        def parse_ids(raw):
            import json
            if not raw:
                return []
            if isinstance(raw, list):
                return [int(i) for i in raw]
            try:
                return [int(i) for i in json.loads(raw)]
            except Exception:
                return []

        def addr_dict(a):
            return {
                "address_id": a.address_id,
                "relationship_type": a.relationship_type,
                "relationship_name": a.relationship_name,
                "line1": a.line1,
                "line2": a.line2,
                "landmark": a.landmark,
                "city": a.city,
                "state": a.state,
                "pincode": a.pincode,
                "latitude": float(a.latitude) if a.latitude is not None else None,
                "longitude": float(a.longitude) if a.longitude is not None else None,
            }

        # Get customer addresses from address_list
        addr_ids = parse_ids(customer.address_list)
        if not addr_ids and customer.address_id:
            addr_ids = [customer.address_id]

        addresses_data = []
        if addr_ids:
            addresses = db.execute(
                select(Address)
                .where(Address.address_id.in_(addr_ids))
            ).scalars().all()
            addresses_data = [addr_dict(a) for a in addresses]

        # Keep single address for backward compatibility
        address_data = addresses_data[0] if addresses_data else {}

        # Get guarantor info
        guarantor_data = {}
        if customer.guarantor_id:
            guarantor = db.execute(
                select(Guarantor)
                .where(Guarantor.guarantor_id == customer.guarantor_id)
            ).scalar_one_or_none()

            if guarantor:
                # Get guarantor addresses from address_list (new structure)
                guarantor_addresses = []

                if guarantor.address_list:
                    try:
                        g_addr_ids = parse_ids(guarantor.address_list)
                        if g_addr_ids:
                            g_addresses = db.execute(
                                select(Address)
                                .where(Address.address_id.in_(g_addr_ids))
                            ).scalars().all()
                            guarantor_addresses = [addr_dict(a) for a in g_addresses]
                    except Exception as e:
                        print(f"Error parsing guarantor address_list: {e}")

                # Fallback to single address for backward compatibility
                if not guarantor_addresses and guarantor.address_id:
                    g_addr = db.execute(
                        select(Address)
                        .where(Address.address_id == guarantor.address_id)
                    ).scalar_one_or_none()

                    if g_addr:
                        guarantor_addresses = [addr_dict(g_addr)]

                guarantor_data = {
                    "full_name": guarantor.full_name,
                    "job": guarantor.job,
                    "phone_no": guarantor.phone_no,
                    "address": guarantor_addresses[0] if guarantor_addresses else {},  # Keep for backward compatibility
                    "addresses": guarantor_addresses,  # New field for multiple addresses
                }

        # Get vehicles
        vehicles = db.execute(
            select(Vehicle)
            .where(Vehicle.customer_id == customer.customer_id)
        ).scalars().all()

        vehicles_data = []
        for v in vehicles:
            vehicles_data.append({
                "vehicle_id": v.vehicle_id,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "registration_no": v.registration_no,
                "est_value": float(v.est_value) if v.est_value else None,
                "vehicle_type": v.vehicle_type,
                "owner": v.owner,
                "colour": v.colour,
                "veh_photo_id": v.veh_photo_id,
                "rc_photo_id": v.rc_photo_id
            })

        # Get loan history
        loans = db.execute(
            select(Loan)
            .where(Loan.customer_id == customer.customer_id)
            .order_by(Loan.loan_id.desc())
        ).scalars().all()

        loan_history = []
        for loan in loans:
            loan_history.append({
                "loan_id": loan.loan_id,
                "loan_amount": float(loan.loan_amount) if loan.loan_amount else None,
                "term_months": loan.term_months,
                "interest_rate": float(loan.interest_rate) if loan.interest_rate else None,
                "dc": float(loan.dc) if loan.dc else None,
                "status": loan.status.value if loan.status else None,
                "balloon_date": loan.balloon_date.isoformat() if loan.balloon_date else None,
                "client_pic": loan.client_pic,
                "guarantor_pic": loan.guarantor_pic,
                "vehicle_pic": loan.vehicle_pic
            })

        client_detail = ClientDetailData(
            customer_id=customer.customer_id,
            hp_id=customer.hp_id,
            full_name=customer.full_name,
            aadhaar=customer.aadhaar,
            mobile_numbers=mobile_numbers,
            primary_phone=primary_phone,
            address=address_data,
            addresses=addresses_data,  # Add multiple addresses
            guarantor=guarantor_data,
            vehicles=vehicles_data,
            loan_history=loan_history
        )

        return ClientDetailResponse(status=200, data=client_detail)

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


# Flexible ReHP Management APIs

@router.get("/rehp/get_linkable_customers")
async def get_linkable_customers(
    finance_id: int,
    search: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """
    Get customers who can be linked FROM (all customers with existing loans).
    For flexible ReHP: any HP can link to any other HP.
    """
    try:
        query = (
            db.query(Customer)
            .join(Loan, Loan.customer_id == Customer.customer_id)
            .filter(Customer.finance_id == finance_id)
        )

        if search and search.strip():
            search_term = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    Customer.full_name.ilike(search_term),
                    Customer.hp_id.ilike(search_term)
                )
            )

        # Get unique customers (some may have multiple loans)
        customers = query.distinct().all()

        result = []
        for customer in customers:
            # Get active loans count for this customer
            active_loans_count = (
                db.query(func.count(Loan.loan_id))
                .filter(
                    Loan.customer_id == customer.customer_id,
                    Loan.status == LoanStatus.active
                )
                .scalar() or 0
            )

            # Check if this HP is part of any ReHP chain
            chain_info = (
                db.query(ReHpTracking)
                .filter(
                    ReHpTracking.finance_id == finance_id,
                    ReHpTracking.current_hp_id == customer.hp_id
                )
                .first()
            )

            # Count how many HPs are directly linked from this HP
            direct_links_count = (
                db.query(func.count(ReHpTracking.rehp_id))
                .filter(
                    ReHpTracking.finance_id == finance_id,
                    ReHpTracking.linked_from_hp_id == customer.hp_id
                )
                .scalar() or 0
            )

            result.append({
                "customer_id": customer.customer_id,
                "hp_id": customer.hp_id,
                "full_name": customer.full_name,
                "active_loans_count": active_loans_count,
                "is_in_chain": chain_info is not None,
                "chain_position": chain_info.chain_position if chain_info else None,
                "root_hp_id": chain_info.root_hp_id if chain_info else customer.hp_id,
                "direct_links_count": direct_links_count
            })

        return {"status": 200, "data": result}

    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching linkable customers: {exc}")


@router.get("/rehp/get_chain/{root_hp_id}")
async def get_flexible_rehp_chain(
    root_hp_id: str,
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get complete flexible ReHP chain for a given root HP ID.
    Shows the tree/chain structure: HP1 -> HP100 -> HP150
    """
    try:
        # Verify root HP ID exists
        root_customer = db.scalar(
            select(Customer)
            .where(Customer.finance_id == finance_id, Customer.hp_id == root_hp_id)
        )
        if not root_customer:
            raise HTTPException(404, f"Root HP ID '{root_hp_id}' not found")

        # Get all ReHPs in this chain (by root_hp_id)
        chain_rehps = (
            db.query(ReHpTracking, Customer, Loan)
            .join(Customer, Customer.customer_id == ReHpTracking.customer_id)
            .join(Loan, Loan.loan_id == ReHpTracking.loan_id)
            .filter(
                ReHpTracking.finance_id == finance_id,
                ReHpTracking.root_hp_id == root_hp_id
            )
            .order_by(ReHpTracking.chain_position)
            .all()
        )

        chain = []
        for rehp_tracking, customer, loan in chain_rehps:
            chain.append({
                "rehp_id": rehp_tracking.rehp_id,
                "hp_id": rehp_tracking.current_hp_id,
                "customer_id": customer.customer_id,
                "customer_name": customer.full_name,
                "loan_id": loan.loan_id,
                "loan_amount": float(loan.loan_amount),
                "loan_status": loan.status.value,
                "position": rehp_tracking.chain_position,
                "linked_from_hp_id": rehp_tracking.linked_from_hp_id,
                "created_at": rehp_tracking.created_at.isoformat() if rehp_tracking.created_at else None
            })

        return {
            "status": 200,
            "data": {
                "root_hp_id": root_hp_id,
                "root_customer": {
                    "customer_id": root_customer.customer_id,
                    "full_name": root_customer.full_name
                },
                "total_in_chain": len(chain),
                "rehp_chain": chain,
                "chain_summary": f"{root_hp_id}" + (" -> " + " -> ".join([r["hp_id"] for r in chain]) if chain else "")
            }
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching ReHP chain: {exc}")


@router.post("/rehp/validate_linking")
async def validate_rehp_linking_api(
    finance_id: int,
    current_hp_id: str,
    linked_from_hp_id: str,
    db: Session = Depends(get_db)
):
    """
    API endpoint to validate if ReHP linking is possible.
    Returns validation result and chain information.
    """
    try:
        # Use the validation function
        validation_result = validate_rehp_linking(db, finance_id, current_hp_id, linked_from_hp_id)

        return {
            "status": 200,
            "valid": True,
            "data": validation_result,
            "message": f"HP '{current_hp_id}' can be linked from HP '{linked_from_hp_id}'"
        }

    except HTTPException as http_exc:
        return {
            "status": http_exc.status_code,
            "valid": False,
            "error": http_exc.detail
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error validating ReHP linking: {exc}")
