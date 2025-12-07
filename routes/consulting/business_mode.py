"""
Business Mode Management API
=============================

This endpoint manages the business mode preference for owners.
It allows switching between 'finance' (loan/HP business) and 'consulting' (vehicle consulting).

The business mode is stored at the owner level and determines:
- Which APIs are available
- Which tabs appear in the frontend
- What data is shown on dashboards
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select
from pydantic import BaseModel
from typing import Literal
import logging

from database import get_db
from models import OwnerBusinessMode, Finance

router = APIRouter(prefix="/business-mode", tags=["Business-Mode"])
logger = logging.getLogger("routes.business_mode")


class BusinessModeUpdate(BaseModel):
    """Request model for updating business mode"""
    finance_id: int
    business_mode: Literal["finance", "consulting"]


class BusinessModeResponse(BaseModel):
    """Response model for business mode queries"""
    finance_id: int
    business_mode: str
    created_at: str
    updated_at: str


@router.get("/get")
async def get_business_mode(
    finance_id: int,
    db: Session = Depends(get_db),
):
    
    try:
        logger.info("Getting business mode for finance_id=%s", finance_id)

        # Check if finance exists
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance not found")

        # Get business mode preference
        mode_record = db.query(OwnerBusinessMode).filter(
            OwnerBusinessMode.finance_id == finance_id
        ).first()

        if not mode_record:
            # No preference exists, return default 'finance'
            return {
                "finance_id": finance_id,
                "business_mode": "finance",
                "created_at": None,
                "updated_at": None,
                "is_default": True
            }

        return {
            "finance_id": mode_record.finance_id,
            "business_mode": mode_record.business_mode,
            "created_at": mode_record.created_at.isoformat(),
            "updated_at": mode_record.updated_at.isoformat(),
            "is_default": False
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error getting business mode")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/update")
async def update_business_mode(
    request: BusinessModeUpdate,
    db: Session = Depends(get_db),
):
    """
    Update or create business mode preference for a finance company.

    This endpoint allows switching between finance and consulting modes.
    On first call, it creates the record. On subsequent calls, it updates it.

    Args:
        request: BusinessModeUpdate with finance_id and business_mode

    Returns:
        {
            "success": True,
            "finance_id": int,
            "business_mode": "finance" | "consulting",
            "action": "created" | "updated"
        }
    """
    try:
        logger.info(
            "Updating business mode for finance_id=%s to mode=%s",
            request.finance_id, request.business_mode
        )

        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance not found")

        # Check if record exists
        mode_record = db.query(OwnerBusinessMode).filter(
            OwnerBusinessMode.finance_id == request.finance_id
        ).first()

        action = "updated"
        if mode_record:
            # Update existing record
            mode_record.business_mode = request.business_mode
        else:
            # Create new record
            mode_record = OwnerBusinessMode(
                finance_id=request.finance_id,
                business_mode=request.business_mode
            )
            db.add(mode_record)
            action = "created"

        db.commit()
        db.refresh(mode_record)

        logger.info(
            "Successfully %s business mode for finance_id=%s: mode=%s",
            action, request.finance_id, request.business_mode
        )

        return {
            "success": True,
            "finance_id": mode_record.finance_id,
            "business_mode": mode_record.business_mode,
            "action": action,
            "created_at": mode_record.created_at.isoformat(),
            "updated_at": mode_record.updated_at.isoformat(),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error updating business mode")
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/check-by-finance")
async def check_business_mode_by_finance(
    finance_id: int,
    db: Session = Depends(get_db),
):
    """
    Get business mode by finance_id (convenience endpoint - same as /get).

    This is an alias to /get for backwards compatibility.

    Args:
        finance_id: The finance company ID

    Returns:
        {
            "finance_id": int,
            "business_mode": "finance" | "consulting"
        }
    """
    # Simply call the get_business_mode function
    return await get_business_mode(finance_id, db)
