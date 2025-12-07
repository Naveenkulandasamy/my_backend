"""
Location API routes for owner - Update office location and timings
"""
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session
from pydantic import BaseModel
from datetime import datetime
from typing import Optional
from database import get_db
from models import FinanceLocation

router = APIRouter()

class LocationUpdateRequest(BaseModel):
    finance_id: int
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    type: Optional[str] = "location"  # "location" or "timings"
    office_start_time: Optional[str] = None  # HH:MM format
    office_end_time: Optional[str] = None    # HH:MM format

class LocationResponse(BaseModel):
    success: bool
    message: str
    data: Optional[dict] = None

@router.post("/update", response_model=LocationResponse)
async def update_office_location(
    request: LocationUpdateRequest,
    db: Session = Depends(get_db)
):
    """
    Update office location and/or timings
    Type can be 'location' or 'timings' to update specific data
    Only creates DB record when user explicitly provides data
    """
    try:
        # Validate required fields based on type
        if request.type == "location" and (request.latitude is None or request.longitude is None):
            raise HTTPException(
                status_code=400,
                detail="Latitude and longitude are required for location updates"
            )

        # Check if location record exists
        location_record = db.query(FinanceLocation).filter(
            FinanceLocation.finance_id == request.finance_id
        ).first()

        if request.type == "location":
            # Handle location update only
            if location_record:
                location_record.latitude = request.latitude
                location_record.longitude = request.longitude
                location_record.updated_at = datetime.now()
            else:
                # Create new record with location only (no default timings)
                location_record = FinanceLocation(
                    finance_id=request.finance_id,
                    latitude=request.latitude,
                    longitude=request.longitude
                )
                db.add(location_record)

        elif request.type == "timings":
            # Handle timings update - require both start and end times
            if not request.office_start_time or not request.office_end_time:
                raise HTTPException(
                    status_code=400,
                    detail="Both office_start_time and office_end_time are required for timings update"
                )

            if location_record:
                # Update timings for existing record
                location_record.office_start_time = request.office_start_time
                location_record.office_end_time = request.office_end_time
                location_record.updated_at = datetime.now()
            else:
                # Create new record with timings only (no location required)
                location_record = FinanceLocation(
                    finance_id=request.finance_id,
                    office_start_time=request.office_start_time,
                    office_end_time=request.office_end_time
                )
                db.add(location_record)
        else:
            # Handle both location and timings update
            if location_record:
                location_record.latitude = request.latitude
                location_record.longitude = request.longitude
                if request.office_start_time:
                    location_record.office_start_time = request.office_start_time
                if request.office_end_time:
                    location_record.office_end_time = request.office_end_time
                location_record.updated_at = datetime.now()
            else:
                location_record = FinanceLocation(
                    finance_id=request.finance_id,
                    latitude=request.latitude,
                    longitude=request.longitude,
                    office_start_time=request.office_start_time,
                    office_end_time=request.office_end_time
                )
                db.add(location_record)

        db.commit()
        db.refresh(location_record)

        return LocationResponse(
            success=True,
            message=f"Office {request.type or 'location/timings'} updated successfully",
            data={
                "latitude": float(location_record.latitude) if location_record.latitude else None,
                "longitude": float(location_record.longitude) if location_record.longitude else None,
                "office_start_time": location_record.office_start_time,
                "office_end_time": location_record.office_end_time,
                "updated_at": location_record.updated_at.isoformat()
            }
        )

    except HTTPException as he:
        db.rollback()
        raise he
    except Exception as e:
        db.rollback()
        print(f"Unexpected error type: {type(e)}, value: {e}")
        raise HTTPException(status_code=500, detail=f"Error updating location: {str(e)}")

@router.get("/get/{finance_id}", response_model=LocationResponse)
async def get_office_location(
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get office location and timings for a finance company
    """
    try:
        location_record = db.query(FinanceLocation).filter(
            FinanceLocation.finance_id == finance_id
        ).first()

        if not location_record:
            return LocationResponse(
                success=False,
                message="Office location not found",
                data=None
            )

        return LocationResponse(
            success=True,
            message="Office location retrieved successfully",
            data={
                "latitude": float(location_record.latitude) if location_record.latitude else None,
                "longitude": float(location_record.longitude) if location_record.longitude else None,
                "office_start_time": location_record.office_start_time,
                "office_end_time": location_record.office_end_time,
                "created_at": location_record.created_at.isoformat(),
                "updated_at": location_record.updated_at.isoformat()
            }
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving location: {str(e)}")