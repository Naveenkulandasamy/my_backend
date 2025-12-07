from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, constr
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from models import Address, Finance,AuthUser
from database import get_db                           

router = APIRouter(prefix="/finance", tags=["finance"])

class AddressIn(BaseModel):
    line1: Optional[str] = ""
    line2: str
    city: str
    state: str
    pincode: int
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class FinanceIn(BaseModel):
    name: str
    gst_number: Optional[str] = None
    address: AddressIn


class RegisterPayload(BaseModel):
    phone_no: int
    owner_name:str
    finances: List[FinanceIn]


class FinanceOut(BaseModel):
    finance_id: int
    name: str
    location: str
    role: str = "owner"


class RegisterResponse(BaseModel):
    created: List[FinanceOut]
    existing: List[FinanceOut]


def _addr_string(addr: Address) -> str:
    return ", ".join(filter(None, [addr.line1, addr.line2, addr.city, addr.state]))


@router.post("/register")
async def register_finances(
    payload: RegisterPayload,
    db: Session = Depends(get_db),
):
    try:
        user: AuthUser | None = db.scalar(
            select(AuthUser).where(AuthUser.phone_no == payload.phone_no)
        )
        # If this phone number is already registered as an owner, block duplicate registration
        if user and user.owner_ids and len(user.owner_ids) > 0:
            raise HTTPException(status_code=400, detail="Number already registered please login")
        if not user:
            # create new auth_user record
            user = AuthUser(
                phone_no=payload.phone_no,
                owner_ids=[],
                customer_ids=[],
                partner_ids=[],
                created_at=datetime.now(),
            )
            db.add(user)
            db.flush()

        created, existing = [], []
        owner_ids = user.owner_ids or []

        for fin_in in payload.finances:

            addr = Address(**fin_in.address.dict())
            db.add(addr)
            db.flush()

            # Format owner_name as list of dicts
            formatted_owner_name = [{payload.owner_name: payload.phone_no}]

            fin = Finance(
                name=fin_in.name,
                gst_number=fin_in.gst_number,
                address_id=addr.address_id,
                owner_name=formatted_owner_name,  # <-- set here
            )
            db.add(fin)
            db.flush()

            created.append(
                FinanceOut(
                    finance_id=fin.finance_id,
                    name=fin.name,
                    location=_addr_string(addr),
                )
            )
            owner_ids.append(fin.finance_id)

        user.owner_ids = owner_ids
        db.commit()

        return {"status":200, "data":"Finance added"}

    except IntegrityError as ie:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"DB integrity error: {ie.orig}")
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print("###################exc",e)
        raise HTTPException(status_code=500, detail=f"Internal error: {e}")


class AddFinancePayload(BaseModel):
    phone_no: int
    finance_id: int
    finance: FinanceIn


@router.post("/add-finance")
async def add_finance_to_existing_user(
    payload: AddFinancePayload,
    db: Session = Depends(get_db),
):
    """Add a single new finance to an existing user"""
    try:
        # Get the user
        user: AuthUser | None = db.scalar(
            select(AuthUser).where(AuthUser.phone_no == payload.phone_no)
        )

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Get owner name from existing finance
        existing_finance: Finance | None = db.scalar(
            select(Finance).where(Finance.finance_id == payload.finance_id)
        )

        if not existing_finance:
            raise HTTPException(status_code=404, detail="Current finance not found")

        # Extract owner name from owner_name JSON field
        owner_name = None
        if existing_finance.owner_name:
            for owner_dict in existing_finance.owner_name:
                if isinstance(owner_dict, dict):
                    for name, phone in owner_dict.items():
                        if str(phone) == str(payload.phone_no):
                            owner_name = name
                            break
                if owner_name:
                    break

        if not owner_name:
            raise HTTPException(status_code=404, detail="Owner name not found for this phone number")


        addr = Address(**payload.finance.address.dict())
        db.add(addr)
        db.flush()

        # Format owner_name as list of dicts
        formatted_owner_name = [{owner_name: payload.phone_no}]

        # Create new Finance
        fin = Finance(
            name=payload.finance.name,
            gst_number=payload.finance.gst_number,
            address_id=addr.address_id,
            owner_name=formatted_owner_name,
        )
        db.add(fin)
        db.flush()

        # Add to user's owner_ids
        owner_ids = user.owner_ids or []
        owner_ids.append(fin.finance_id)
        user.owner_ids = owner_ids

        db.commit()

        # Format location string from address
        location = _addr_string(addr)

        return {
            "status": 200,
            "data": "Finance added successfully",
            "finance": {
                "finance_id": fin.finance_id,
                "name": fin.name,
                "location": location
            }
        }

    except IntegrityError as ie:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"DB integrity error: {ie.orig}")
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print("###################exc", e)
        raise HTTPException(status_code=500, detail=f"Internal error: {e}")
