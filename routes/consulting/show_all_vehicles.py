"""
Show All Vehicles API - Consulting Mode
========================================

This endpoint lists all vehicles in the consulting inventory.
This replaces the "show_all_loans.py" functionality when in consulting mode.

Features:
- Paginated vehicle list
- Filtering by vehicle type, status, price range
- Sorting by various fields
- Search functionality
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import Optional, List
import logging

from database import get_db
# TODO: Import vehicle models once created
# from models import VehicleInventory, VehicleDocument

router = APIRouter(prefix="/consulting/vehicles", tags=["Consulting-Vehicles"])
logger = logging.getLogger("routes.consulting.vehicles")

# Pagination constants
PAGE_SIZE = 15


@router.get("/list")
async def show_all_vehicles(
    finance_id: int,
    veh_type: Optional[str] = Query(None, description="Filter by vehicle type: car, bike, truck, etc."),
    status: Optional[str] = Query(None, description="Filter by status: in_stock, sold, pending"),
    price_min: Optional[float] = Query(None, description="Minimum price filter"),
    price_max: Optional[float] = Query(None, description="Maximum price filter"),
    sort: Optional[str] = Query("date_desc", description="Sort: date_asc, date_desc, price_asc, price_desc, name"),
    search: Optional[str] = Query(None, description="Search by vehicle name, model, registration"),
    offset: int = Query(0, ge=0, description="Pagination offset for offset-based sorts"),
    after_vehicle_id: Optional[int] = Query(None, description="Cursor for keyset pagination"),
    db: Session = Depends(get_db),
):
    """
    Get paginated list of vehicles in consulting inventory.

    Returns:
    - List of vehicles with details
    - Pagination cursors
    - has_more flag
    - Total inventory statistics
    """
    try:
        logger.info(
            "CONSULTING VEHICLES: list request finance_id=%s veh_type=%s status=%s sort=%s",
            finance_id, veh_type, status, sort
        )

        # TODO: Implement actual vehicle querying once models are created
        # For now, return empty structure

        vehicles = []
        has_more = False
        next_offset = 0
        next_after_vehicle_id = None

        # Placeholder response structure
        return {
            "vehicles": vehicles,
            "has_more": has_more,
            "next_offset": next_offset,
            "next_after_vehicle_id": next_after_vehicle_id,
            "total_in_stock": 0,
            "total_value": 0,
            "filters_applied": {
                "veh_type": veh_type,
                "status": status,
                "price_min": price_min,
                "price_max": price_max,
                "sort": sort,
                "search": search,
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error in show_all_vehicles")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/details/{vehicle_id}")
async def get_vehicle_details(
    vehicle_id: int,
    finance_id: int,
    db: Session = Depends(get_db),
):
    """
    Get detailed information about a specific vehicle.

    Returns complete vehicle data including:
    - Basic info (make, model, year, registration)
    - Purchase details
    - Current status
    - Documents
    - Service history
    - Sale information (if sold)
    """
    try:
        logger.info("CONSULTING: get vehicle details vehicle_id=%s finance_id=%s",
                   vehicle_id, finance_id)

        # TODO: Implement once VehicleInventory model exists
        return {
            "vehicle_id": vehicle_id,
            "status": "not_implemented",
            "message": "Vehicle details endpoint - to be implemented with vehicle models"
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error in get_vehicle_details")
        raise HTTPException(status_code=500, detail=str(e))
