import os
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, constr, condecimal
from sqlalchemy.orm import Session, joinedload
from database import get_db
from models import Finance, Address, AuthUser,AutoConsultingDoc
import boto3
from botocore.config import Config

router = APIRouter(prefix="/myprofile", tags=["myprofile"])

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



class AddressPatch(BaseModel):

    line1: Optional[str] = None
    line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[int] = None
    latitude: Optional[int] = None
    longitude: Optional[int] = None

class MyProfilePatch(BaseModel):
    finance_id: int
    name: Optional[str] = None
    gst_number: Optional[int] = None
    owner_new_name: Optional[str] = None
    owner_new_phone: Optional[int] = None
    owner_old_phone: Optional[int] = None
    address: Optional[AddressPatch] = None


class MyProfileOut(BaseModel):
    finance_id: int
    name: Optional[str] = None
    gst_number: Optional[str] = None
    owner_name: Optional[List[Dict[str, Any]]] = None
    partner_name: Optional[List[Dict[str, Any]]] = None
    office_name: Optional[List[Dict[str, Any]]] = None
    address: Optional[Dict[str, Any]] = None

class MyProfileResponse(BaseModel):
    status: int
    data: Dict[str, Any]



def _finance_with_address(db: Session, finance_id: int) -> "Finance":
    fin = (
        db.query(Finance)
        .options(joinedload(Finance.address))
        .filter(Finance.finance_id == finance_id)
        .first()
    )
    if not fin:
        raise HTTPException(status_code=404, detail="Finance not found")
    return fin

def _addr_to_dict(addr: "Address") -> Dict[str, Any]:
    return {
        "address_id": addr.address_id,
        "line1": addr.line1,
        "line2": addr.line2,
        "city": addr.city,
        "state": addr.state,
        "pincode": addr.pincode,
        "latitude": addr.latitude,
        "longitude": addr.longitude,
    }

def _find_owner_users_for_finance(db: Session, finance_id: int) -> List["AuthUser"]:
    candidates = db.query(AuthUser).filter(AuthUser.owner_ids.isnot(None)).all()
    return [u for u in candidates if isinstance(u.owner_ids, list) and finance_id in u.owner_ids]


# @router.get("/get_profile", response_model=MyProfileResponse)
# async def get_myprofile(finance_id: int = Query(...), db: Session = Depends(get_db)):
#     try:
#         fin = _finance_with_address(db, finance_id)
#         data = {
#             "finance_id": fin.finance_id,
#             "name": fin.name,
#             "gst_number": fin.gst_number,
#             "owner_name": fin.owner_name,
#             "partner_name": fin.partner_name,
#             "office_name": fin.office_name,
#             "address": (_addr_to_dict(fin.address) if fin.address else None),
#         }
#         print("data", data)
#         return MyProfileResponse(status=200, data=data)
#     except HTTPException:
#         raise
#     except Exception as exc:
#         raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


@router.get("/get_profile", response_model=MyProfileResponse)
async def get_myprofile(finance_id: int = Query(...), db: Session = Depends(get_db)):
    try:
        VALID_TYPES = {
            "loan_client": "Loan_client_dp",
            "loan_guarantor": "Loan_guarantor_dp",
            "loan_vehicle_data": "Loan_Rc_Books",
            "auto_consulting_vehicle": "auto_consulting_vehicles",
            "auto_consulting_exp_bills": "auto_consulting_expenses",
            "auto_consulting_docs": "auto_consulting_docs",
            "profile_pic": "profile_pics",  # Used for owner_pic
        }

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


        fin = _finance_with_address(db, finance_id)

        owner_pic_id = db.query(Finance).filter(Finance.finance_id==finance_id).first()
        owner_pic_ids=owner_pic_id.owner_dp
        print("owner_pic_ids",owner_pic_ids)
        owner_pic_urls = _presigned_list_for_doc_ids(owner_pic_ids)

        data = {
            "finance_id": fin.finance_id,
            "name": fin.name,
            "gst_number": fin.gst_number,
            "owner_name": fin.owner_name,
            "partner_name": fin.partner_name,
            "office_name": fin.office_name,
            "address": (_addr_to_dict(fin.address) if fin.address else None),
            "owner_dp": owner_pic_urls,  
        }

        print("get_profile data:", data)
        return MyProfileResponse(status=200, data=data)

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")


@router.patch("/update", response_model=MyProfileResponse)
async def patch_myprofile(payload: MyProfilePatch, db: Session = Depends(get_db)):
    try:
        fin = _finance_with_address(db, payload.finance_id)
        if payload.name is not None:
            fin.name = payload.name.strip()
        if payload.gst_number is not None:
            fin.gst_number = payload.gst_number.strip()

        updated_owner_phone = None
        if payload.owner_new_name is not None:
            owners = fin.owner_name or []
            if not owners:
                owners = [{payload.owner_new_name:payload.phone_no}]
            
            first = owners[0]
            print("first", first)
            if payload.owner_new_name is not None:
                
                old_key, value = next(iter(first.items()))
                first[payload.owner_new_name] = first.pop(old_key)
            owners[0] = first
            fin.owner_name = owners

        # 3) Address upsert/edit (inside MyProfile)
        if payload.address is not None:
            addr = fin.address
            addr_updates = payload.address.dict(exclude_unset=True)

            if addr:
                for k, v in addr_updates.items():
                    setattr(addr, k, v)
                db.add(addr)
            else:
                required = ("line2", "city", "state", "pincode", "latitude", "longitude")
                missing = [k for k in required if addr_updates.get(k) is None]
                if missing:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Missing required address fields for creation: {', '.join(missing)}"
                    )
                new_addr = Address(
                    line1=addr_updates.get("line1"),
                    line2=addr_updates["line2"],
                    city=addr_updates["city"],
                    state=addr_updates["state"],
                    pincode=addr_updates["pincode"],
                    latitude=addr_updates["latitude"],
                    longitude=addr_updates["longitude"],
                )
                db.add(new_addr)
                db.flush()  # get address_id
                fin.address_id = new_addr.address_id

        db.add(fin)
        db.flush()


        if updated_owner_phone:
            existing = db.query(AuthUser).filter(AuthUser.phone_no == updated_owner_phone).first()
            if existing:
                raise HTTPException(status_code=409, detail="Another user already uses the new phone number")

            owner_users = _find_owner_users_for_finance(db, payload.finance_id)
            if owner_users:
                # If multiple, require owner_old_phone to pick the right row
                target = None
                if payload.owner_old_phone:
                    for u in owner_users:
                        if u.phone_no == payload.owner_old_phone:
                            target = u
                            break
                    if not target:
                        raise HTTPException(status_code=404, detail="Owner user with given old phone not found")
                else:
                    if len(owner_users) > 1:
                        raise HTTPException(
                            status_code=409,
                            detail="Multiple owner users found; provide owner_old_phone to disambiguate"
                        )
                    target = owner_users[0]

                target.phone_no = updated_owner_phone
                db.add(target)

        # 5) Commit & return
        db.commit()
        db.refresh(fin)
        if fin.address_id:
            db.refresh(fin.address)

        data = {
            "finance_id": fin.finance_id,
            "name": fin.name,
            "gst_number": fin.gst_number,
            "owner_name": fin.owner_name,
            "partner_name": fin.partner_name,
            "office_name": fin.office_name,
            "address": (_addr_to_dict(fin.address) if fin.address else None),
        }
        return MyProfileResponse(status=200, data=data)

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")

class OwnerPicsUpdateRequest(BaseModel):
    finance_id: int
    owner_pic: List[int]

@router.post("/change_dp")
async def set_owner_pics(payload: OwnerPicsUpdateRequest, db: Session = Depends(get_db)):

    fin = db.query(Finance).filter(Finance.finance_id==payload.finance_id).first()
    if not fin:
        raise HTTPException(status_code=404, detail="Finance not found")

    try:
        fin.owner_dp=payload.owner_pic
        db.add(fin)
        db.commit()
        db.refresh(fin)
        return {
            "status": 200
            }
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update owner pics: {exc}")
