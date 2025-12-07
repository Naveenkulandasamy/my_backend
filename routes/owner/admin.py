# routes/owner/contacts.py
from typing import List, Literal, Optional, Dict, Any, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import Body
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from database import get_db
from models import AuthUser, Finance

router = APIRouter(prefix="/admin", tags=["Admin"])

# ---------- helpers to normalize items in JSON columns ----------
def _to_kv_list(items: Optional[List[Any]]) -> List[Dict[str, str]]:
    """
    Normalize Finance.<role>_name list into a list of {name: phone} dicts.
    Accepts mixed legacy shapes:
      - {"name": "...", "phone_no": "..."}
      - {"Name": "...", "phone": "..."}
      - {"<name>": "<phone>"}  # already desired
    """
    out: List[Dict[str, str]] = []
    if not items:
        return out

    for it in items:
        if isinstance(it, dict):
            # already single-key style? {"naveen":"7373"}
            if len(it) == 1:
                k, v = next(iter(it.items()))
                if isinstance(k, str) and isinstance(v, (str, int)):
                    out.append({k: str(v)})
                    continue

            # named fields style: try common keys
            name = None
            phone = None
            for nk in ("name", "Name", "full_name"):
                if nk in it and isinstance(it[nk], str):
                    name = it[nk].strip()
                    break
            for pk in ("phone_no", "phone", "mobile"):
                if pk in it and isinstance(it[pk], (str, int)):
                    phone = str(it[pk]).strip()
                    break

            if name and phone:
                out.append({name: phone})

    return out

def _append_unique_kv(lst: Optional[List[Any]], name: str, phone: str) -> Tuple[List[Dict[str, str]], bool]:
    """
    Append {name: phone} into list if not already present (by exact name & phone).
    Returns (new_list, changed?)
    """
    norm = _to_kv_list(lst)
    # avoid duplicates
    for d in norm:
        k, v = next(iter(d.items()))
        if k == name and v == phone:
            return norm, False
    norm.append({name: phone})
    return norm, True


# ---------- role column maps ----------
ROLE_TO_IDS_COL = {
    "owner": "owner_ids",
    "partner": "partner_ids",
    "office": "office_ids",
}

ROLE_TO_NAME_COL = {
    "owner": "owner_name",
    "partner": "partner_name",
    "office": "office_name",
}

# ---------- GET: build response purely from Finance JSON columns ----------
@router.get("/get_data")
async def contacts_by_finance(
    finance_id: int = Query(..., description="Finance / tenant ID"),
    db: Session = Depends(get_db),
):
    """
    Response shape:
    {
      "status": 200,
      "data": {
        "finance_id": 123,
        "owner":  [ {"naveen":"7373"}, {"kumar":"7373987933"} ],
        "partner":[ {"...":"..."} ],
        "office": [ {"...":"..."} ]
      }
    }
    """
    try:
        fin = (
            db.execute(select(Finance).where(Finance.finance_id == finance_id))
            .scalars()
            .first()
        )
        if fin is None:
            raise HTTPException(status_code=404, detail="Finance not found")

        owners  = _to_kv_list(fin.owner_name)
        partners = _to_kv_list(fin.partner_name)
        offices = _to_kv_list(fin.office_name)
        data={
                "finance_id": finance_id,
                "owner": owners,
                "partner": partners,
                "office": offices,
            }
        
        print("dataa is",data)

        return {
            "status": 200,
            "data": data,
        }

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Error fetching contacts: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}") from exc


# ---------- POST: add to Finance JSON list AND upsert AuthUser ----------
class AssignContactRequest(BaseModel):
    finance_id: int = Field(..., description="Finance / tenant ID")
    phone_no: str = Field(..., max_length=15, description="Phone number")
    name: str = Field(..., min_length=1, description="Display name")
    role: Literal["owner", "partner", "office"]

@router.post("/assign_contact")
async def assign_contact(
    payload: AssignContactRequest = Body(...),
    db: Session = Depends(get_db),
):
    """
    - Upsert AuthUser by phone_no (and attach finance_id to role-specific JSON list in auth_users).
    - Append {name: phone_no} to Finance.<role>_name (JSON list) with de-dupe.
    - Return the normalized per-role lists in the same shape as GET.
    """
    try:
        # 1) Finance must exist
        fin = (
            db.execute(select(Finance).where(Finance.finance_id == payload.finance_id))
            .scalars()
            .first()
        )
        if fin is None:
            return {"status": 404, "data": f"Finance {payload.finance_id} not found"}

        # 2) Upsert AuthUser
        user = (
            db.execute(select(AuthUser).where(AuthUser.phone_no == payload.phone_no))
            .scalars()
            .first()
        )
        created_user = False
        if user is None:
            user = AuthUser(
                phone_no=payload.phone_no,
                customer_ids=[],
                owner_ids=[],
                partner_ids=[],
                office_ids=[],
            )
            db.add(user)
            created_user = True

        # 3) Link finance_id into the role-specific JSON list in AuthUser
        ids_attr = ROLE_TO_IDS_COL[payload.role]
        ids_list: List[int] = getattr(user, ids_attr) or []
        if payload.finance_id not in ids_list:
            ids_list.append(payload.finance_id)
            setattr(user, ids_attr, ids_list)

        # 4) Append {name: phone_no} into Finance.<role>_name (JSON list)
        name_attr = ROLE_TO_NAME_COL[payload.role]
        current_list = getattr(fin, name_attr) or []
        new_list, changed = _append_unique_kv(current_list, payload.name.strip(), payload.phone_no.strip())
        if changed:
            setattr(fin, name_attr, new_list)

        # 5) Commit & return refreshed lists in the same output format as GET
        db.commit()
        db.refresh(fin)

        owners  = _to_kv_list(fin.owner_name)
        partners = _to_kv_list(fin.partner_name)
        offices = _to_kv_list(fin.office_name)

        return {
            "status": 200,
            "data": {
                "finance_id": payload.finance_id,
                "owner": owners,
                "partner": partners,
                "office": offices,
            },
        }

    except Exception as exc:
        db.rollback()
        return {"status": 500, "data": f"Internal server error: {exc}"}



# Add these to your routes/owner/contacts.py file

# ---------- PUT: edit contact in Finance JSON list ----------
class EditContactRequest(BaseModel):
    finance_id: int = Field(..., description="Finance / tenant ID")
    old_phone_no: str = Field(..., max_length=15, description="Current phone number")
    new_phone_no: str = Field(..., max_length=15, description="New phone number")
    new_name: str = Field(..., min_length=1, description="New display name")
    role: Literal["owner", "partner", "office"]

@router.put("/edit_contact")
async def edit_contact(
    payload: EditContactRequest = Body(...),
    db: Session = Depends(get_db),
):
    """
    - Update contact in Finance.<role>_name (JSON list)
    - Update AuthUser phone_no if changed and update finance_id associations
    - Return the normalized per-role lists in the same shape as GET
    """
    try:
        # 1) Finance must exist
        fin = (
            db.execute(select(Finance).where(Finance.finance_id == payload.finance_id))
            .scalars()
            .first()
        )
        if fin is None:
            return {"status": 404, "data": f"Finance {payload.finance_id} not found"}

        # 2) Get current JSON list for the role
        name_attr = ROLE_TO_NAME_COL[payload.role]
        current_list = getattr(fin, name_attr) or []
        
        # 3) Find and update the contact in Finance JSON list
        updated_list = []
        contact_found = False
        
        for contact in current_list:
            if isinstance(contact, dict) and len(contact) == 1:
                existing_name, existing_phone = next(iter(contact.items()))
                if existing_phone == payload.old_phone_no:
                    # Update this contact
                    updated_list.append({payload.new_name.strip(): payload.new_phone_no.strip()})
                    contact_found = True
                else:
                    # Keep existing contact
                    updated_list.append(contact)
            else:
                # Keep malformed contacts as-is
                updated_list.append(contact)
        
        if not contact_found:
            return {"status": 404, "data": "Contact not found in the specified role"}
        
        # 4) Update Finance JSON column
        setattr(fin, name_attr, updated_list)
        
        # 5) Handle AuthUser updates if phone number changed
        if payload.old_phone_no != payload.new_phone_no:
            # Find old user
            old_user = (
                db.execute(select(AuthUser).where(AuthUser.phone_no == payload.old_phone_no))
                .scalars()
                .first()
            )
            
            # Check if new phone already exists
            new_user = (
                db.execute(select(AuthUser).where(AuthUser.phone_no == payload.new_phone_no))
                .scalars()
                .first()
            )
            
            if old_user:
                if new_user:
                    # New phone exists - transfer finance_id and delete old user
                    ids_attr = ROLE_TO_IDS_COL[payload.role]
                    old_ids = getattr(old_user, ids_attr) or []
                    new_ids = getattr(new_user, ids_attr) or []
                    
                    if payload.finance_id in old_ids and payload.finance_id not in new_ids:
                        new_ids.append(payload.finance_id)
                        setattr(new_user, ids_attr, new_ids)
                    
                    # Remove finance_id from old user
                    if payload.finance_id in old_ids:
                        old_ids.remove(payload.finance_id)
                        setattr(old_user, ids_attr, old_ids)
                    
                    # Delete old user if no more associations
                    if not any([getattr(old_user, col) for col in ["customer_ids", "owner_ids", "partner_ids", "office_ids"]]):
                        db.delete(old_user)
                else:
                    # Update old user's phone number
                    old_user.phone_no = payload.new_phone_no
        
        # 6) Commit & return refreshed lists
        db.commit()
        db.refresh(fin)

        owners = _to_kv_list(fin.owner_name)
        partners = _to_kv_list(fin.partner_name)
        offices = _to_kv_list(fin.office_name)

        return {
            "status": 200,
            "data": {
                "finance_id": payload.finance_id,
                "owner": owners,
                "partner": partners,
                "office": offices,
            },
        }

    except Exception as exc:
        db.rollback()
        return {"status": 500, "data": f"Internal server error: {exc}"}


# ---------- DELETE: remove contact from Finance JSON list ----------
class DeleteContactRequest(BaseModel):
    finance_id: int = Field(..., description="Finance / tenant ID")
    phone_no: str = Field(..., max_length=15, description="Phone number to remove")
    role: Literal["owner", "partner", "office"]

@router.delete("/delete_contact")
async def delete_contact(
    payload: DeleteContactRequest = Body(...),
    db: Session = Depends(get_db),
):
    """
    - Remove contact from Finance.<role>_name (JSON list)
    - Remove finance_id from AuthUser role-specific JSON list
    - Delete AuthUser if no more associations exist
    - Return the normalized per-role lists in the same shape as GET
    """
    try:
        # 1) Finance must exist
        fin = (
            db.execute(select(Finance).where(Finance.finance_id == payload.finance_id))
            .scalars()
            .first()
        )
        if fin is None:
            return {"status": 404, "data": f"Finance {payload.finance_id} not found"}

        # 2) Get current JSON list for the role
        name_attr = ROLE_TO_NAME_COL[payload.role]
        current_list = getattr(fin, name_attr) or []
        
        # 3) Remove the contact from Finance JSON list
        updated_list = []
        contact_found = False
        
        for contact in current_list:
            if isinstance(contact, dict) and len(contact) == 1:
                existing_name, existing_phone = next(iter(contact.items()))
                if existing_phone == payload.phone_no:
                    # Skip this contact (delete it)
                    contact_found = True
                else:
                    # Keep this contact
                    updated_list.append(contact)
            else:
                # Keep malformed contacts as-is
                updated_list.append(contact)
        
        if not contact_found:
            return {"status": 404, "data": "Contact not found in the specified role"}
        
        # 4) Update Finance JSON column
        setattr(fin, name_attr, updated_list)
        
        # 5) Handle AuthUser cleanup
        user = (
            db.execute(select(AuthUser).where(AuthUser.phone_no == payload.phone_no))
            .scalars()
            .first()
        )
        
        if user:
            # Remove finance_id from role-specific list
            ids_attr = ROLE_TO_IDS_COL[payload.role]
            ids_list = getattr(user, ids_attr) or []
            
            if payload.finance_id in ids_list:
                ids_list.remove(payload.finance_id)
                setattr(user, ids_attr, ids_list)
            
            # Check if user has any remaining associations
            has_associations = any([
                getattr(user, col) for col in ["customer_ids", "owner_ids", "partner_ids", "office_ids"]
                if getattr(user, col)  # Only count non-empty lists
            ])
            
            if not has_associations:
                # Delete user if no associations remain
                db.delete(user)
        
        # 6) Commit & return refreshed lists
        db.commit()
        db.refresh(fin)

        owners = _to_kv_list(fin.owner_name)
        partners = _to_kv_list(fin.partner_name)
        offices = _to_kv_list(fin.office_name)

        return {
            "status": 200,
            "data": {
                "finance_id": payload.finance_id,
                "owner": owners,
                "partner": partners,
                "office": offices,
            },
        }

    except Exception as exc:
        db.rollback()
        return {"status": 500, "data": f"Internal server error: {exc}"}
