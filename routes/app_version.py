from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from database import get_db
from models import AppVersion, Finance

router = APIRouter(prefix="/app", tags=["App Version"])


def _parse_version(value: Optional[str]) -> list[int]:
    if not value:
        return [0]
    parts = []
    for segment in str(value).split("."):
        try:
            parts.append(int(segment))
        except ValueError:
            # Strip non numeric suffixes (e.g. "1a")
            digits = "".join(ch for ch in segment if ch.isdigit())
            parts.append(int(digits) if digits else 0)
    return parts or [0]


def _is_version_lower(current: str, minimum: str) -> bool:
    current_parts = _parse_version(current)
    minimum_parts = _parse_version(minimum)
    length = max(len(current_parts), len(minimum_parts))
    current_parts += [0] * (length - len(current_parts))
    minimum_parts += [0] * (length - len(minimum_parts))
    return current_parts < minimum_parts


@router.get("/version")
def get_version_status(
    platform: str = Query(..., description="Platform identifier (android/ios)"),
    current_version: str = Query(..., description="Current app version"),
    finance_id: Optional[int] = Query(None, description="Finance ID for owner name"),
    db: Session = Depends(get_db),
):

 
    record: AppVersion | None = (
        db.query(AppVersion)
        .filter(AppVersion.platform == platform.lower())
        .first()
    )
   

    if not record:
        # No record configured for platform; allow app to continue
        return {
            "force_update": False,
            "update_required": False,
            "current_version": current_version,
        }
    
    
   

    needs_min_update = False
    if record.min_supported_version:
        needs_min_update = _is_version_lower(
            current_version, record.min_supported_version
        )

    force_update = record.force_update or needs_min_update
    

    # if record.current_version!=current_version:
    #     force_update=True

    # Fetch finance owner name if finance_id is provided
    owner_name = None
    if finance_id:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if finance and finance.owner_name:
            if isinstance(finance.owner_name, list):
                # owner_name is a list of dicts, extract the first key from first dict
                first_item = finance.owner_name[0]
                if isinstance(first_item, dict):
                    # Get the first key (the name) from the dict
                    owner_name = next(iter(first_item.keys())) if first_item else None
                else:
                    owner_name = first_item
            elif isinstance(finance.owner_name, dict):
                # If it's a single dict, get the first key
                owner_name = next(iter(finance.owner_name.keys())) if finance.owner_name else None
            else:
                # If it's a string or other type, use as-is
                owner_name = finance.owner_name

    response = {
        "force_update": bool(force_update),
        "update_required": bool(needs_min_update),
        "latest_version": record.current_version,
        "min_version": record.min_supported_version,
        "update_url": record.update_url,
        "title": "Update Required" if force_update else "Update Available",
        "message": record.message,
        "button_label": record.button_label,
        "owner_name": owner_name,
    }
    return response
