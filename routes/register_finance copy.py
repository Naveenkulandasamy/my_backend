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
            dup_fin = db.scalar(
                select(Finance)
                .join(Address)
                .where(
                    Finance.name == fin_in.name,
                    Address.pincode == fin_in.address.pincode,
                    Address.city == fin_in.address.city,
                )
            )
            if dup_fin:
                existing.append(
                    FinanceOut(
                        finance_id=dup_fin.finance_id,
                        name=dup_fin.name,
                        location=_addr_string(dup_fin.address),
                    )
                )
                if dup_fin.finance_id not in owner_ids:
                    owner_ids.append(dup_fin.finance_id)
                continue

            # Create new Address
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
