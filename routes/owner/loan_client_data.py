# customer_profile_api.py  – fixed address+vehicle lookup
import json
from typing import List, Optional,Dict,Any

from fastapi import APIRouter, Depends, HTTPException, Query,Body
from sqlalchemy.orm import Session, joinedload
from botocore.config import Config
from database import get_db
from models import (
    Customer, CustomerPhone,
    Address, Vehicle, Attachment,AutoConsultingDoc,
    Guarantor,Loan
)
from urllib.parse import urlparse
from typing import Any
import os
import boto3

VIEW_TTL = 900

AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")
S3_BASE_PATH = "auto_consulting_docs"

# Force regional, virtual-hosted–style, SigV4
s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)


router = APIRouter(prefix="/customer", tags=["CustomerProfile"])


def addr_dict(a: Address):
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


def url(att: Optional[Attachment]) -> Optional[str]:
    return att.file_url if att else None


def parse_ids(raw) -> List[int]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [int(i) for i in raw]
    try:
        return [int(i) for i in json.loads(raw)]
    except Exception:
        return []



@router.get("/profile")
async def customer_profile(
    customer_id: int = Query(...),
    db: Session = Depends(get_db),
):

    VALID_TYPES = {
        "loan_client": "Loan_client_dp",
        "loan_guarantor": "Loan_guarantor_dp",
        "loan_vehicle_data": "Loan_Rc_Books",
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

    def _doc_by_id(doc_id: int | None) -> AutoConsultingDoc | None:
        if not doc_id:
            return None
        return db.get(AutoConsultingDoc, doc_id)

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
        """Coerce Loan JSON column (list/dict/CSV/JSON-string/int) to list[int]."""
        import json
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
            # accept {"ids":[1,2]} or {"0":1,"1":2} etc.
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
            # try JSON first
            if s.startswith("[") or s.startswith("{"):
                try:
                    return _ids_from_any(json.loads(s))
                except Exception:
                    pass
            # fallback CSV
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
        """
        Robust key builder:
        - If image_url already looks like a key/path -> use it.
        - If it's just a filename, prefix with VALID_TYPES[doc.type] and doc.type.
        """
        raw = _extract_key(doc.image_url)
        if not raw:
            return None
        # If it already contains '/', assume it's a full key path
        if "/" in raw:
            return raw
        # Otherwise, treat as filename; prefix by base folder + type
        base = VALID_TYPES.get(doc.type)
        if base:
            return f"{base}/{doc.type}/{raw}"
        return raw

    def _presigned_list_for_doc_ids(ids: list[int]) -> list[str]:
        if not ids:
            return []
        docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
        # preserve input order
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

    def url(doc_or_id_or_key: Any):
        """Existing util kept intact (still used for other pieces if needed)."""
        if doc_or_id_or_key is None:
            return None
        if isinstance(doc_or_id_or_key, (list, tuple, set)):
            out = []
            for x in doc_or_id_or_key:
                u = url(x)
                if u:
                    out.append(u)
            return out
        if isinstance(doc_or_id_or_key, AutoConsultingDoc):
            key = _extract_key(doc_or_id_or_key.image_url)
            return _presign_get(key)
        if isinstance(doc_or_id_or_key, int):
            d = _doc_by_id(doc_or_id_or_key)
            key = _extract_key(d.image_url if d else None)
            return _presign_get(key)
        if isinstance(doc_or_id_or_key, str):
            key = _extract_key(doc_or_id_or_key)
            return _presign_get(key)
        return None

    try:
        cust: Optional[Customer] = (
            db.query(Customer)
            .options(
                joinedload(Customer.photo),
                joinedload(Customer.phones),
                joinedload(Customer.guarantor).joinedload(Guarantor.photo),
            )
            .filter(Customer.customer_id == customer_id)
            .first()
        )
        if not cust:
            raise HTTPException(404, "Customer not found")

        # -------- lookup the Loan row for this customer (for pic IDs) ----------
        loan_row: Optional[Loan] = (
            db.query(Loan).filter(Loan.customer_id == cust.customer_id).first()
        )

        # -------------------- addresses --------------------
        addr_ids = parse_ids(cust.address_list)
        if not addr_ids and cust.address_id:
            addr_ids = [cust.address_id]
        addresses: List[Address] = (
            db.query(Address).filter(Address.address_id.in_(addr_ids)).all() if addr_ids else []
        )
        addr_block = [addr_dict(a) for a in addresses]

        # -------------------- phones -----------------------
        phones_sorted = sorted(cust.phones, key=lambda p: 0 if p.is_primary else 1)
        phone_block = [{"phone_no": p.phone_no, "phone_label": p.phone_label, "is_primary": p.is_primary} for p in phones_sorted]

        # -------------------- vehicles ---------------------
        veh_ids = parse_ids(cust.vehicle_id)
        vehicles: List[Vehicle] = (
            db.query(Vehicle)
            .options(joinedload(Vehicle.photo))
            .filter(Vehicle.vehicle_id.in_(veh_ids))
            .all()
            if veh_ids
            else []
        )

        veh_block = [
            {
                "vehicle_id": v.vehicle_id,
                "vehicle_name": v.vehicle_name,
                "vehicle_model": v.vehicle_model,
                "registration_no": v.registration_no,
                "vehicle_type": v.vehicle_type,
                "colour": v.colour,
                "est_value": float(v.est_value or 0),
                "photo": url(v.photo),          # unchanged
                "veh_photo": v.veh_photo_id,    # unchanged
                "rc_photo": v.rc_photo_id,      # unchanged (as requested)
            }
            for v in vehicles
        ]

        # -------------------- pics from LOAN row ---------------------
        client_pic_urls = _presigned_list_for_doc_ids(
            _ids_from_any(loan_row.client_pic) if loan_row else []
        )
        guarantor_pic_urls = _presigned_list_for_doc_ids(
            _ids_from_any(loan_row.guarantor_pic) if loan_row else []
        )
        vehicle_pic_urls = _presigned_list_for_doc_ids(
            _ids_from_any(loan_row.vehicle_pic) if loan_row else []
        )

        # -------------------- guarantor block -------------------------
        guar_block = None
        if cust.guarantor:
            g = cust.guarantor
            
            # Read guarantor addresses from address_list JSON field only
            guarantor_addresses = []
            
            if g.address_list:
                try:
                    addr_ids = parse_ids(g.address_list)
                    if addr_ids:
                        addresses = db.query(Address).filter(Address.address_id.in_(addr_ids)).all()
                        guarantor_addresses = [addr_dict(a) for a in addresses]
                except Exception as e:
                    print("error is",e)
            
        
            guar_block = {
                "guarantor_id": g.guarantor_id,
                "full_name": g.full_name,
                "job": g.job,
                "phone_no": g.phone_no,
                "address": guarantor_addresses[0] if guarantor_addresses else None,  # Keep for backward compatibility
                "addresses": guarantor_addresses,  # New field for multiple addresses
                # replaced: return list of URLs (0..n)
                "photo": guarantor_pic_urls,
            }

        # -------------------- client block ----------------------------
        client_block = {
            "customer_id": cust.customer_id,
            "full_name": cust.full_name,
            "job": cust.job,
            "aadhaar": cust.aadhaar,
            "phones": phone_block,
            "addresses": addr_block,
            # replaced: return list of URLs (0..n)
            "photo": client_pic_urls,
        }

        # You may also want to surface vehicle pics from Loan:
        # (kept separate from each vehicle; RC logic untouched)
        loan_vehicle_photos = vehicle_pic_urls

        # Also return the vehicle photo IDs for frontend to track for uploads
        loan_vehicle_photo_ids = _ids_from_any(loan_row.vehicle_pic) if loan_row else []



        return {
            "status": 200,
            "data": {
                "client": client_block,
                "guarantor": guar_block,
                "vehicles": veh_block,
                "vehicle_photos": loan_vehicle_photos,  # list[str]; new field
                "vehicle_photo_ids": loan_vehicle_photo_ids,  # list[int]; for tracking uploads
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        # optionally: log e
        raise HTTPException(status_code=400, detail="Internal processing error")

@router.get("/contact_numbers")
async def get_contact_numbers(
    customer_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """
    Get all contact numbers for a customer and their guarantors
    Returns structured phone numbers for easy calling from mobile app
    """
    try:
        # Get customer with phones and guarantor
        cust: Optional[Customer] = (
            db.query(Customer)
            .options(
                joinedload(Customer.phones),
                joinedload(Customer.guarantor),
            )
            .filter(Customer.customer_id == customer_id)
            .first()
        )

        if not cust:
            raise HTTPException(404, "Customer not found")

        contact_data = []

        # Add client phone numbers
        if cust.phones:
            client_phones = []
            for phone in sorted(cust.phones, key=lambda p: 0 if p.is_primary else 1):
                client_phones.append({
                    "number": phone.phone_no,
                    "label": phone.phone_label or "Personal",
                    "is_primary": phone.is_primary
                })

            if client_phones:
                contact_data.append({
                    "person_type": "client",
                    "person_name": cust.full_name,
                    "phone_numbers": client_phones
                })

        # Add guarantor phone numbers
        if cust.guarantor and cust.guarantor.phone_no:
            guarantor_phones = [{
                "number": cust.guarantor.phone_no,
                "label": "Guarantor",
                "is_primary": True
            }]

            contact_data.append({
                "person_type": "guarantor",
                "person_name": cust.guarantor.full_name,
                "phone_numbers": guarantor_phones
            })

        return {
            "status": 200,
            "data": contact_data
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail="Failed to fetch contact numbers")

def json_ids(obj) -> List[int]:
    if not obj:
        return []
    if isinstance(obj, list):
        return [int(x) for x in obj]
    try:
        return [int(x) for x in json.loads(obj)]
    except Exception:
        return []

def sync_child_rows(
    *,
    db: Session,
    parent_ids: List[int],
    incoming: List[Dict[str, Any]],
    model,
    pk_field: str,
    update_fields: List[str],
):
    """
    Generic helper that:
      • updates rows whose pk is in incoming
      • inserts rows where pk is None / 0
      • deletes rows whose pk is in parent_ids but not in incoming list
    Returns list of (kept + newly‑inserted) primary‑keys.
    """
    incoming_map = {row.get(pk_field): row for row in incoming if row.get(pk_field)}
    keep_ids = []

    # ── update existing rows ------------------------------------------------
    for existing_id in parent_ids:
        if existing_id in incoming_map:
            row_obj = db.get(model, existing_id)
            for f in update_fields:
                if f in incoming_map[existing_id]:
                    setattr(row_obj, f, incoming_map[existing_id][f])
            keep_ids.append(existing_id)
        else:
            # deleted on client
            db.query(model).filter(getattr(model, pk_field) == existing_id).delete()

    # ── insert new rows -----------------------------------------------------
    for row in incoming:
        if not row.get(pk_field):
            obj = model(**{f: row.get(f) for f in update_fields})
            db.add(obj)
            db.flush()  # to get autogenerated PK
            keep_ids.append(getattr(obj, pk_field))

    return keep_ids


@router.put("/edit_profile")
async def update_profile(
    customer_id: int,
    payload: Dict[str, Any] = Body(..., description="full profile payload"),
    db: Session = Depends(get_db),
):
    customer: Customer = db.query(Customer).filter_by(customer_id=customer_id).first()


    if not customer:
        raise HTTPException(404, "Customer not found")

    try:

        client = payload.get("client", {})
        veh_in = payload.get("vehicles", [])
        guar_data = payload.get("guarantor")
        for field in ["full_name", "aadhaar"]:
            if field in client:
                setattr(customer, field, client[field])

        phones_in = client.get("phones", [])
        old_phone_ids = [p.phone_id for p in customer.phones]
        keep_phone_ids = sync_child_rows(
            db=db,
            parent_ids=old_phone_ids,
            incoming=phones_in,
            model=CustomerPhone,
            pk_field="phone_id",
            update_fields=["customer_id", "phone_no", "is_primary"],
        )
        (
            db.query(CustomerPhone)
            .filter(CustomerPhone.phone_id.in_(keep_phone_ids))
            .update({CustomerPhone.customer_id: customer_id}, synchronize_session=False)
        )


        addr_in = client.get("addresses", [])
        old_addr_ids = json_ids(customer.address_list) or (
            [customer.address_id] if customer.address_id else []
        )
        keep_addr_ids = sync_child_rows(
            db=db,
            parent_ids=old_addr_ids,
            incoming=addr_in,
            model=Address,
            pk_field="address_id",
            update_fields=[
                "line1",
                "line2",
                "city",
                "state",
                "pincode",
                "latitude",
                "longitude",
            ],
        )
        # store list back to JSON column
        customer.address_list = json.dumps(keep_addr_ids)

        # pick first address as main one (optional)
        if keep_addr_ids:
            customer.address_id = keep_addr_ids[0]



        client_pic=client.get("photo_ids",[])
        g_pic=guar_data.get("photo_ids",[])
        v_pic=payload.get("vehicle_photo_ids",[])

        pic=db.query(Loan).filter(Loan.customer_id==customer_id).first()
        if pic:
            pic.client_pic=client_pic if client_pic else pic.client_pic
            pic.guarantor_pic=g_pic if g_pic else pic.guarantor_pic
            pic.vehicle_pic=v_pic if v_pic else pic.vehicle_pic

        # ------------------------------------------------------------------
        # 4️⃣ VEHICLES
        # ------------------------------------------------------------------
        
        old_veh_ids = json_ids(customer.vehicle_id)
        keep_veh_ids = sync_child_rows(
            db=db,
            parent_ids=old_veh_ids,
            incoming=veh_in,
            model=Vehicle,
            pk_field="vehicle_id",
            update_fields=[
                "customer_id",
                "vehicle_name",
                "vehicle_model",
                "registration_no",
                "vehicle_type",
                "colour",
                "est_value",
                "veh_photo_id",
                "rc_photo_id",
            ],
        )
        # make sure they belong to this customer
        (
            db.query(Vehicle)
            .filter(Vehicle.vehicle_id.in_(keep_veh_ids))
            .update({Vehicle.customer_id: customer_id}, synchronize_session=False)
        )
        customer.vehicle_id = json.dumps(keep_veh_ids)

        
        if guar_data:
            # upsert guarantor
            if customer.guarantor_id:
                guar = db.get(Guarantor, customer.guarantor_id)
            else:
                guar = Guarantor()
                db.add(guar)
                db.flush()
                customer.guarantor_id = guar.guarantor_id

            for f in ["full_name", "phone_no", "job"]:
                if f in guar_data:
                    setattr(guar, f, guar_data[f])

            # Handle multiple addresses for guarantor
            addr_in = guar_data.get("addresses", [])
            if addr_in:
                # Use address_list for multiple addresses (new format)
                old_addr_ids = json_ids(guar.address_list) or (
                    [guar.address_id] if guar.address_id else []
                )
                keep_addr_ids = sync_child_rows(
                    db=db,
                    parent_ids=old_addr_ids,
                    incoming=addr_in,
                    model=Address,
                    pk_field="address_id",
                    update_fields=[
                        "relationship_type",
                        "relationship_name", 
                        "line1",
                        "line2",
                        "landmark",
                        "city",
                        "state",
                        "pincode",
                        "latitude",
                        "longitude",
                    ],
                )
                guar.address_list = json.dumps(keep_addr_ids)
                # Set first address as primary for backward compatibility
                if keep_addr_ids:
                    guar.address_id = keep_addr_ids[0]
            else:
                # Handle single address (backward compatibility)
                g_addr_data = guar_data.get("address")
                if g_addr_data:
                    if guar.address_id:
                        g_addr = db.get(Address, guar.address_id)
                    else:
                        g_addr = Address()
                        db.add(g_addr)
                        db.flush()
                        guar.address_id = g_addr.address_id
                    for f in ["relationship_type", "relationship_name", "line1", "line2", "landmark", "city", "state", "pincode", "latitude", "longitude"]:
                        if f in g_addr_data:
                            setattr(g_addr, f, g_addr_data[f])
                    # Update address_list to include this single address
                    guar.address_list = json.dumps([guar.address_id])
        
           
        
        else:
            # client removed guarantor
            customer.guarantor_id = None

        db.commit()
        return {"status": 200}
    except Exception as exc:
        db.rollback()
        raise



# @router.put("/edit_client_data")
# async def update_profile(
#     customer_id: int,
#     payload: Dict[str, Any] = Body(..., description="full profile payload"),
#     db: Session = Depends(get_db),
# ):
#     customer: Customer = db.query(Customer).filter_by(customer_id=customer_id).first()
#     if not customer:
#         raise HTTPException(404, "Customer not found")

#     try:
#         Get or create loan record for storing image IDs
#         loan_row: Optional[Loan] = (
#             db.query(Loan).filter(Loan.customer_id == customer_id).first()
#         )
#         if not loan_row:
#             Create a basic loan record if it doesn't exist
#             loan_row = Loan(
#                 customer_id=customer_id,
#                 loan_amount=0,
#                 term_months=0,
#                 dc=0,
#                 interest_rate=0,
#                 client_pic=[],
#                 guarantor_pic=[],
#                 vehicle_pic=[]
#             )
#             db.add(loan_row)
#             db.flush()

#         ==================== CLIENT DATA ====================
#         client = payload.get("client", {})
        
#         Update basic client fields
#         for field in ["full_name", "aadhaar"]:
#             if field in client:
#                 setattr(customer, field, client[field])

#         Handle client photos
#         if "photo_ids" in client and isinstance(client["photo_ids"], list):
#             loan_row.client_pic = client["photo_ids"]

#         Handle phones
#         phones_in = client.get("phones", [])
#         old_phone_ids = [p.phone_id for p in customer.phones]
#         keep_phone_ids = sync_child_rows(
#             db=db,
#             parent_ids=old_phone_ids,
#             incoming=phones_in,
#             model=CustomerPhone,
#             pk_field="phone_id",
#             update_fields=["customer_id", "phone_no", "is_primary"],
#         )
#         Ensure all phones belong to this customer
#         db.query(CustomerPhone).filter(CustomerPhone.phone_id.in_(keep_phone_ids)).update(
#             {CustomerPhone.customer_id: customer_id}, synchronize_session=False
#         )

#         Handle addresses
#         addr_in = client.get("addresses", [])
#         old_addr_ids = json_ids(customer.address_list) or (
#             [customer.address_id] if customer.address_id else []
#         )
#         keep_addr_ids = sync_child_rows(
#             db=db,
#             parent_ids=old_addr_ids,
#             incoming=addr_in,
#             model=Address,
#             pk_field="address_id",
#             update_fields=[
#                 "line1", "line2", "city", "state", "pincode", "latitude", "longitude",
#             ],
#         )
#         customer.address_list = keep_addr_ids
#         if keep_addr_ids:
#             customer.address_id = keep_addr_ids[0]

#         ==================== GUARANTOR DATA ====================
#         guar_data = payload.get("guarantor")
#         if guar_data:
#             Handle guarantor photos
#             if "photo_ids" in guar_data and isinstance(guar_data["photo_ids"], list):
#                 loan_row.guarantor_pic = guar_data["photo_ids"]

#             Upsert guarantor
#             if customer.guarantor_id:
#                 guar = db.get(Guarantor, customer.guarantor_id)
#             else:
#                 guar = Guarantor()
#                 db.add(guar)
#                 db.flush()
#                 customer.guarantor_id = guar.guarantor_id

#             Update guarantor fields
#             for f in ["full_name", "phone_no"]:
#                 if f in guar_data:
#                     setattr(guar, f, guar_data[f])

#             Handle guarantor address
#             g_addr_data = guar_data.get("address")
#             if g_addr_data:
#                 if guar.address_id:
#                     g_addr = db.get(Address, guar.address_id)
#                 else:
#                     g_addr = Address()
#                     db.add(g_addr)
#                     db.flush()
#                     guar.address_id = g_addr.address_id
                
#                 for f in ["line1", "line2", "city", "state", "pincode", "latitude", "longitude"]:
#                     if f in g_addr_data:
#                         setattr(g_addr, f, g_addr_data[f])
#         else:
#             Client removed guarantor
#             customer.guarantor_id = None
#             loan_row.guarantor_pic = []

#         ==================== VEHICLES DATA ====================
#         vehicles_data = payload.get("vehicles", [])
        
#         Handle vehicle photos
#         vehicle_photo_ids = payload.get("vehicle_photo_ids", [])
#         if isinstance(vehicle_photo_ids, list):
#             loan_row.vehicle_pic = vehicle_photo_ids

#         Handle vehicle records
#         old_veh_ids = json_ids(customer.vehicle_id)
#         keep_veh_ids = sync_child_rows(
#             db=db,
#             parent_ids=old_veh_ids,
#             incoming=vehicles_data,
#             model=Vehicle,
#             pk_field="vehicle_id",
#             update_fields=[
#                 "customer_id", "vehicle_name", "vehicle_model", "registration_no",
#                 "vehicle_type", "colour", "est_value", "veh_photo_id", "rc_photo_id",
#             ],
#         )
#         Ensure all vehicles belong to this customer
#         db.query(Vehicle).filter(Vehicle.vehicle_id.in_(keep_veh_ids)).update(
#             {Vehicle.customer_id: customer_id}, synchronize_session=False
#         )
#         customer.vehicle_id = keep_veh_ids

#         db.commit()
#         return {"status": "200", "message": "Profile updated successfully"}

#     except Exception as exc:
#         db.rollback()
#         print(f"Error updating profile: {exc}")
#         raise HTTPException(status_code=400, detail=f"Failed to update profile: {str(exc)}")


# def json_ids(obj) -> List[int]:
#     """Helper function to parse JSON IDs"""
#     if not obj:
#         return []
#     if isinstance(obj, list):
#         return [int(x) for x in obj if x]
#     try:
#         parsed = json.loads(obj)
#         if isinstance(parsed, list):
#             return [int(x) for x in parsed if x]
#         return []
#     except Exception:
#         return []


# def sync_child_rows(
#     *,
#     db: Session,
#     parent_ids: List[int],
#     incoming: List[Dict[str, Any]],
#     model,
#     pk_field: str,
#     update_fields: List[str],
# ):
#     """
#     Generic helper that:
#       • updates rows whose pk is in incoming
#       • inserts rows where pk is None / 0
#       • deletes rows whose pk is in parent_ids but not in incoming list
#     Returns list of (kept + newly‑inserted) primary‑keys.
#     """
#     incoming_map = {row.get(pk_field): row for row in incoming if row.get(pk_field)}
#     keep_ids = []

#     # Update existing rows
#     # inside sync_child_rows
#     for existing_id in parent_ids:
#         if existing_id in incoming_map:
#             row_obj = db.get(model, existing_id)
#             if row_obj:
#                 for f in update_fields:
#                     if f in incoming_map[existing_id]:
#                         setattr(row_obj, f, incoming_map[existing_id][f])
#                 keep_ids.append(existing_id)
#         else:
#             # ⚠️ Safe delete: prevent deleting FK-bound rows
#             if model.__tablename__ == "addresses":
#                 from models import Customer, Guarantor  # adjust if needed
#                 used_by_customer = db.query(Customer).filter(Customer.address_id == existing_id).first()
#                 used_by_guarantor = db.query(Guarantor).filter(Guarantor.address_id == existing_id).first()
#                 if used_by_customer or used_by_guarantor:
#                     continue  # skip deletion
#             db.query(model).filter(getattr(model, pk_field) == existing_id).delete()


#     # Insert new rows
#     for row in incoming:
#         if not row.get(pk_field):
#             # Create new record
#             new_data = {f: row.get(f) for f in update_fields if f in row}
#             obj = model(**new_data)
#             db.add(obj)
#             db.flush()  # Get the auto-generated PK
#             keep_ids.append(getattr(obj, pk_field))

#     return keep_ids

