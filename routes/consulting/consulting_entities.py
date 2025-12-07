"""
Consulting Entities Routes - Dealers, Workshops, Brokers for Auto Consulting Mode
"""

import os
import boto3
import logging
from botocore.config import Config
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, case
from sqlalchemy.orm import Session
from typing import Optional, List
from datetime import datetime, date
from decimal import Decimal

from database import get_db
from models import (
    ConsultingDealer, ConsultingWorkshop, ConsultingBroker,
    ConsultingBrokerCommission, ConsultingVehicle, VehicleExpense,
    Finance, AutoConsultingDoc, CommissionStatus
)
from services.consulting_ledger_service import ConsultingLedgerService

router = APIRouter(prefix="/consulting/entities", tags=["Consulting Entities"])
logger = logging.getLogger("routes.consulting.entities")

# AWS S3 Configuration
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")

s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)


def get_presigned_url(image_url: str) -> Optional[str]:
    """Generate presigned URL for S3 object"""
    if not image_url:
        return None
    try:
        return s3_client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": S3_BUCKET, "Key": image_url},
            ExpiresIn=3600,
        )
    except Exception as e:
        logger.error(f"Error generating presigned URL: {e}")
        return None


# ==================== DEALER SCHEMAS ====================

class AddDealerRequest(BaseModel):
    finance_id: int
    dealer_name: str = Field(..., min_length=1, max_length=120)
    mobile_number: Optional[str] = Field(None, max_length=15)
    location: Optional[str] = Field(None, max_length=200)
    photo_id: Optional[int] = None
    note: Optional[str] = None


class DealerItem(BaseModel):
    id: int
    dealer_name: str
    mobile_number: Optional[str] = None
    location: Optional[str] = None
    photo_url: Optional[str] = None
    created_at: datetime
    # Summary stats
    total_vehicles: int = 0
    total_buy_amount: int = 0
    total_profit: int = 0
    unsold_vehicles: int = 0
    # Payment tracking - Total, Paid, Remaining
    total_dealer_amount: int = 0  # Total amount owed to dealer (sum of buy prices)
    paid_amount: int = 0  # Total amount paid so far
    unpaid_amount: int = 0  # Amount still unpaid to dealer (remaining)


class DealerDetailItem(DealerItem):
    note: Optional[str] = None


class ViewDealersResponse(BaseModel):
    status: int = 200
    items: List[DealerItem]
    summary: dict


class DealerVehicleItem(BaseModel):
    id: int
    vehicle_num: str
    vehicle_name: str
    vehicle_model: str
    buy_price: int
    sold_price: Optional[int] = None
    profit: Optional[int] = None
    status: str
    bought_date: Optional[date] = None
    sold_date: Optional[date] = None
    # Dealer payment fields
    dealer_amount: int = 0  # Total amount owed
    dealer_paid_amount: int = 0  # Amount paid so far
    dealer_remaining: int = 0  # Amount still unpaid (dealer_amount - dealer_paid_amount)
    dealer_paid: bool = False  # True when fully paid
    dealer_paid_date: Optional[date] = None


class DealerDetailResponse(BaseModel):
    status: int = 200
    dealer: DealerDetailItem
    vehicles: List[DealerVehicleItem]


# ==================== WORKSHOP SCHEMAS ====================

class AddWorkshopRequest(BaseModel):
    finance_id: int
    workshop_name: str = Field(..., min_length=1, max_length=120)
    mobile_number: Optional[str] = Field(None, max_length=15)
    location: Optional[str] = Field(None, max_length=200)
    specialization: Optional[str] = Field(None, max_length=100)
    photo_id: Optional[int] = None
    note: Optional[str] = None


class WorkshopItem(BaseModel):
    id: int
    workshop_name: str
    mobile_number: Optional[str] = None
    location: Optional[str] = None
    specialization: Optional[str] = None
    photo_url: Optional[str] = None
    created_at: datetime
    # Summary stats
    total_vehicles: int = 0
    total_expenses: int = 0  # Total expense amount
    paid_amount: int = 0  # Total amount paid
    pending_amount: int = 0  # Remaining unpaid amount


class WorkshopDetailItem(WorkshopItem):
    note: Optional[str] = None


class ViewWorkshopsResponse(BaseModel):
    status: int = 200
    items: List[WorkshopItem]
    summary: dict


class WorkshopExpenseItem(BaseModel):
    id: int
    vehicle_id: int
    vehicle_num: str
    vehicle_name: str
    amount: int  # Total expense amount
    paid_amount: int = 0  # Amount paid so far
    remaining: int = 0  # Amount still unpaid (amount - paid_amount)
    expense_type: str
    expense_date: date
    is_settled: bool  # True when fully paid
    settled_date: Optional[date] = None
    note: Optional[str] = None


class WorkshopDetailResponse(BaseModel):
    status: int = 200
    workshop: WorkshopDetailItem
    expenses: List[WorkshopExpenseItem]


# ==================== BROKER SCHEMAS ====================

class AddBrokerRequest(BaseModel):
    finance_id: int
    broker_name: str = Field(..., min_length=1, max_length=120)
    mobile_number: Optional[str] = Field(None, max_length=15)
    commission_type: str = "fixed"  # 'fixed' | 'percentage'
    default_commission: Optional[int] = None
    photo_id: Optional[int] = None
    note: Optional[str] = None


class BrokerItem(BaseModel):
    id: int
    broker_name: str
    mobile_number: Optional[str] = None
    commission_type: str
    default_commission: Optional[int] = None
    photo_url: Optional[str] = None
    created_at: datetime
    # Summary stats
    total_deals: int = 0
    total_commission: int = 0
    pending_commission: int = 0
    paid_commission: int = 0


class BrokerDetailItem(BrokerItem):
    note: Optional[str] = None


class ViewBrokersResponse(BaseModel):
    status: int = 200
    items: List[BrokerItem]
    summary: dict


class BrokerCommissionItem(BaseModel):
    id: int
    vehicle_id: int
    vehicle_num: str
    vehicle_name: str
    commission_amount: int
    paid_amount: int = 0  # Amount paid so far (supports partial payments)
    commission_type: str  # 'buy' | 'sell'
    status: str
    paid_date: Optional[datetime] = None
    created_at: datetime


class BrokerDetailResponse(BaseModel):
    status: int = 200
    broker: BrokerDetailItem
    commissions: List[BrokerCommissionItem]


class AddCommissionRequest(BaseModel):
    finance_id: int
    broker_id: int
    vehicle_id: int
    commission_amount: int
    commission_type: str = "buy"  # 'buy' | 'sell'
    note: Optional[str] = None


class PayCommissionRequest(BaseModel):
    commission_id: int
    paid_amount: int  # Amount being paid now
    total_paid: Optional[int] = None  # New total paid (optional, calculated if not provided)
    is_full_payment: bool = False  # If true, mark as fully paid
    paid_date: Optional[date] = None
    note: Optional[str] = None


# ==================== DEALER ROUTES ====================

@router.post("/dealer/add")
async def add_dealer(req: AddDealerRequest, db: Session = Depends(get_db)):
    """Add a new dealer"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == req.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance not found")

        logger.info("CONSULTING DEALER: add request finance_id=%s", req.finance_id)

        dealer = ConsultingDealer(
            finance_id=req.finance_id,
            dealer_name=req.dealer_name.strip(),
            mobile_number=req.mobile_number.strip() if req.mobile_number else None,
            location=req.location.strip() if req.location else None,
            photo_id=req.photo_id,
            note=req.note,
        )

        db.add(dealer)
        db.commit()
        db.refresh(dealer)

        return {
            "status": 200,
            "message": "Dealer added successfully",
            "dealer_id": dealer.id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adding dealer: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add dealer: {str(e)}")


@router.get("/dealer/view")
async def view_dealers(finance_id: int, db: Session = Depends(get_db)):
    """View all dealers with summary stats"""
    try:
        logger.info("CONSULTING DEALER: view request finance_id=%s", finance_id)

        dealers = (
            db.query(ConsultingDealer)
            .filter(ConsultingDealer.finance_id == finance_id)
            .order_by(ConsultingDealer.created_at.desc())
            .all()
        )

        items = []
        total_dealers = len(dealers)
        total_profit_all = 0
        total_vehicles_all = 0

        # First, get "Any" dealer stats (vehicles with no dealer_id)
        any_dealer_vehicles = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.dealer_id == None,
            ConsultingVehicle.dealer_amount > 0  # Only vehicles with dealer amounts
        ).all()

        if any_dealer_vehicles:
            any_total_vehicles = len(any_dealer_vehicles)
            any_total_buy_amount = sum(int(v.buy_price or 0) for v in any_dealer_vehicles)
            any_total_profit = sum(int(v.profit or 0) for v in any_dealer_vehicles if v.status == 'sold')
            any_unsold_vehicles = sum(1 for v in any_dealer_vehicles if v.status != 'sold')
            any_total_dealer_amount = sum(int(v.dealer_amount or 0) for v in any_dealer_vehicles)
            any_paid_amount = sum(int(v.dealer_paid_amount or 0) for v in any_dealer_vehicles)
            any_unpaid_amount = sum(
                max(0, int(v.dealer_amount or 0) - int(v.dealer_paid_amount or 0))
                for v in any_dealer_vehicles
            )

            total_profit_all += any_total_profit
            total_vehicles_all += any_total_vehicles

            # Add "Any" dealer as the first item (id=0 to distinguish)
            items.append(DealerItem(
                id=0,  # Special ID for "Any" dealer
                dealer_name="Any",
                mobile_number=None,
                location=None,
                photo_url=None,
                created_at=datetime.now(),
                total_vehicles=any_total_vehicles,
                total_buy_amount=any_total_buy_amount,
                total_profit=any_total_profit,
                unsold_vehicles=any_unsold_vehicles,
                total_dealer_amount=any_total_dealer_amount,
                paid_amount=any_paid_amount,
                unpaid_amount=any_unpaid_amount,
            ))

        for dealer in dealers:
            photo_url = None
            if dealer.photo_id and dealer.photo:
                photo_url = get_presigned_url(dealer.photo.image_url)

            # Get vehicle stats for this dealer
            vehicles = db.query(ConsultingVehicle).filter(
                ConsultingVehicle.finance_id == finance_id,
                ConsultingVehicle.dealer_id == dealer.id
            ).all()

            total_vehicles = len(vehicles)
            total_buy_amount = sum(int(v.buy_price or 0) for v in vehicles)
            total_profit = sum(int(v.profit or 0) for v in vehicles if v.status == 'sold')
            unsold_vehicles = sum(1 for v in vehicles if v.status != 'sold')

            # Calculate dealer payment amounts - Total, Paid, Remaining
            total_dealer_amount = sum(int(v.dealer_amount or 0) for v in vehicles)
            paid_amount = sum(int(v.dealer_paid_amount or 0) for v in vehicles)
            unpaid_amount = sum(
                max(0, int(v.dealer_amount or 0) - int(v.dealer_paid_amount or 0))
                for v in vehicles
            )

            total_profit_all += total_profit
            total_vehicles_all += total_vehicles

            items.append(DealerItem(
                id=dealer.id,
                dealer_name=dealer.dealer_name,
                mobile_number=dealer.mobile_number,
                location=dealer.location,
                photo_url=photo_url,
                created_at=dealer.created_at,
                total_vehicles=total_vehicles,
                total_buy_amount=total_buy_amount,
                total_profit=total_profit,
                unsold_vehicles=unsold_vehicles,
                total_dealer_amount=total_dealer_amount,
                paid_amount=paid_amount,
                unpaid_amount=unpaid_amount,
            ))

        return ViewDealersResponse(
            items=items,
            summary={
                "total_dealers": total_dealers,
                "total_vehicles": total_vehicles_all,
                "total_profit": total_profit_all,
            }
        )

    except Exception as e:
        logger.error(f"Error viewing dealers: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch dealers: {str(e)}")


@router.get("/dealer/list")
async def list_dealers_dropdown(finance_id: int = Query(..., description="Finance ID"), db: Session = Depends(get_db)):
    """Get simple list of dealers for dropdowns - MUST be before {dealer_id} route"""
    try:
        dealers = db.query(ConsultingDealer).filter(
            ConsultingDealer.finance_id == finance_id
        ).order_by(ConsultingDealer.dealer_name).all()

        return {
            "status": 200,
            "items": [{"id": d.id, "dealer_name": d.dealer_name} for d in dealers]
        }
    except Exception as e:
        logger.error(f"Error listing dealers: {e}")
        return {"status": 200, "items": []}


@router.get("/dealer/any")
async def get_any_dealer_details(finance_id: int, db: Session = Depends(get_db)):
    """Get details for vehicles with 'Any' dealer (no specific dealer_id)"""
    try:
        # Get all vehicles with no dealer_id but have dealer_amount
        vehicles = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.dealer_id == None,
            ConsultingVehicle.dealer_amount > 0
        ).order_by(ConsultingVehicle.created_at.desc()).all()

        vehicle_items = []
        total_vehicles = len(vehicles)
        total_buy_amount = 0
        total_profit = 0
        unsold_vehicles = 0
        total_dealer_amount = 0
        total_paid_amount = 0
        unpaid_amount = 0

        for v in vehicles:
            buy_price = int(v.buy_price or 0)
            sold_price = int(v.sold_price or 0) if v.sold_price else None
            profit = int(v.profit or 0) if v.profit else None
            dealer_amount = int(v.dealer_amount or 0)
            dealer_paid_amount = int(v.dealer_paid_amount or 0)
            vehicle_unpaid = dealer_amount - dealer_paid_amount

            total_buy_amount += buy_price
            total_dealer_amount += dealer_amount
            total_paid_amount += dealer_paid_amount
            if vehicle_unpaid > 0:
                unpaid_amount += vehicle_unpaid
            if v.status == 'sold' and profit:
                total_profit += profit
            if v.status != 'sold':
                unsold_vehicles += 1

            vehicle_items.append(DealerVehicleItem(
                id=v.id,
                vehicle_num=v.vehicle_num,
                vehicle_name=v.vehicle_name,
                vehicle_model=v.vehicle_model,
                buy_price=buy_price,
                sold_price=sold_price,
                profit=profit,
                status=v.status,
                bought_date=v.bought_date,
                sold_date=v.sold_date,
                dealer_amount=dealer_amount,
                dealer_paid_amount=dealer_paid_amount,
                dealer_remaining=max(0, dealer_amount - dealer_paid_amount),
                dealer_paid=v.dealer_paid,
                dealer_paid_date=v.dealer_paid_date,
            ))

        dealer_detail = DealerDetailItem(
            id=0,  # Special ID for "Any" dealer
            dealer_name="Any",
            mobile_number=None,
            location=None,
            photo_url=None,
            created_at=datetime.now(),
            note="Vehicles purchased without a specific dealer",
            total_vehicles=total_vehicles,
            total_buy_amount=total_buy_amount,
            total_profit=total_profit,
            unsold_vehicles=unsold_vehicles,
            total_dealer_amount=total_dealer_amount,
            paid_amount=total_paid_amount,
            unpaid_amount=unpaid_amount,
        )

        return DealerDetailResponse(dealer=dealer_detail, vehicles=vehicle_items)

    except Exception as e:
        logger.error(f"Error getting any dealer details: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch any dealer details: {str(e)}")


@router.get("/dealer/{dealer_id}")
async def get_dealer_details(dealer_id: int, finance_id: int, db: Session = Depends(get_db)):
    """Get dealer details with all associated vehicles"""
    try:
        dealer = db.query(ConsultingDealer).filter(
            ConsultingDealer.id == dealer_id,
            ConsultingDealer.finance_id == finance_id
        ).first()

        if not dealer:
            raise HTTPException(status_code=404, detail="Dealer not found")

        photo_url = None
        if dealer.photo_id and dealer.photo:
            photo_url = get_presigned_url(dealer.photo.image_url)

        # Get all vehicles from this dealer
        vehicles = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.finance_id == finance_id,
            ConsultingVehicle.dealer_id == dealer_id
        ).order_by(ConsultingVehicle.created_at.desc()).all()

        vehicle_items = []
        total_vehicles = len(vehicles)
        total_buy_amount = 0
        total_profit = 0
        unsold_vehicles = 0
        total_dealer_amount = 0
        total_paid_amount = 0  # Sum of all dealer_paid_amount
        unpaid_amount = 0

        for v in vehicles:
            buy_price = int(v.buy_price or 0)
            sold_price = int(v.sold_price or 0) if v.sold_price else None
            profit = int(v.profit or 0) if v.profit else None
            dealer_amount = int(v.dealer_amount or 0)
            dealer_paid_amount = int(v.dealer_paid_amount or 0)
            vehicle_unpaid = dealer_amount - dealer_paid_amount

            total_buy_amount += buy_price
            total_dealer_amount += dealer_amount
            total_paid_amount += dealer_paid_amount  # Track paid amount
            # Calculate unpaid as total owed minus what's been paid
            if vehicle_unpaid > 0:
                unpaid_amount += vehicle_unpaid
            if v.status == 'sold' and profit:
                total_profit += profit
            if v.status != 'sold':
                unsold_vehicles += 1

            vehicle_items.append(DealerVehicleItem(
                id=v.id,
                vehicle_num=v.vehicle_num,
                vehicle_name=v.vehicle_name,
                vehicle_model=v.vehicle_model,
                buy_price=buy_price,
                sold_price=sold_price,
                profit=profit,
                status=v.status,
                bought_date=v.bought_date,
                sold_date=v.sold_date,
                dealer_amount=dealer_amount,
                dealer_paid_amount=dealer_paid_amount,
                dealer_remaining=max(0, dealer_amount - dealer_paid_amount),  # Remaining unpaid
                dealer_paid=v.dealer_paid,
                dealer_paid_date=v.dealer_paid_date,
            ))

        dealer_detail = DealerDetailItem(
            id=dealer.id,
            dealer_name=dealer.dealer_name,
            mobile_number=dealer.mobile_number,
            location=dealer.location,
            photo_url=photo_url,
            created_at=dealer.created_at,
            note=dealer.note,
            total_vehicles=total_vehicles,
            total_buy_amount=total_buy_amount,
            total_profit=total_profit,
            unsold_vehicles=unsold_vehicles,
            total_dealer_amount=total_dealer_amount,
            paid_amount=total_paid_amount,  # Total paid so far
            unpaid_amount=unpaid_amount,  # Remaining amount
        )

        return DealerDetailResponse(dealer=dealer_detail, vehicles=vehicle_items)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting dealer details: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch dealer details: {str(e)}")


# ==================== DEALER PAYMENT SETTLEMENT ====================

class SettleDealerPaymentRequest(BaseModel):
    vehicle_id: int
    amount: int  # Amount being paid now
    is_full_payment: bool = False  # If true, mark as fully paid regardless of amount
    paid_date: Optional[date] = None


class SettleMultipleDealerPaymentsRequest(BaseModel):
    vehicle_ids: List[int]
    is_paid: bool = True
    paid_date: Optional[date] = None


@router.post("/dealer/settle")
async def settle_dealer_payment(req: SettleDealerPaymentRequest, db: Session = Depends(get_db)):
    """Settle dealer payment - supports partial and full payments.
    Records the payment in the ledger on the settlement date with vehicle details.
    """
    try:
        vehicle = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id == req.vehicle_id
        ).first()

        if not vehicle:
            raise HTTPException(status_code=404, detail="Vehicle not found")

        dealer_amount = int(vehicle.dealer_amount or 0)
        current_paid = int(vehicle.dealer_paid_amount or 0)
        current_ledger = int(vehicle.dealer_ledger_amount or 0)
        payment_amount = req.amount
        settlement_date = req.paid_date or date.today()

        # Calculate how much to record in ledger (only new payment amount)
        ledger_amount_to_record = 0

        if req.is_full_payment:
            # Full payment - mark as fully paid
            remaining_to_pay = dealer_amount - current_paid
            vehicle.dealer_paid_amount = dealer_amount
            vehicle.dealer_paid = True
            vehicle.dealer_paid_date = settlement_date
            message = "Full payment settled"

            # Record only the remaining amount not yet in ledger
            ledger_amount_to_record = dealer_amount - current_ledger
        else:
            # Partial payment - add to paid amount
            new_paid_amount = current_paid + payment_amount
            vehicle.dealer_paid_amount = new_paid_amount

            # Check if now fully paid
            if new_paid_amount >= dealer_amount:
                vehicle.dealer_paid = True
                vehicle.dealer_paid_date = settlement_date
                message = "Payment completed - fully settled"
            else:
                vehicle.dealer_paid = False
                vehicle.dealer_paid_date = None
                remaining = dealer_amount - new_paid_amount
                message = f"Partial payment recorded. Remaining: ₹{remaining}"

            # Record the payment amount in ledger
            ledger_amount_to_record = payment_amount

        # Record in ledger if there's amount to record
        if ledger_amount_to_record > 0:
            ConsultingLedgerService.record_dealer_payment(
                finance_id=vehicle.finance_id,
                vehicle_id=vehicle.id,
                amount=ledger_amount_to_record,
                txn_date=settlement_date,
                vehicle_name=vehicle.vehicle_name,
                vehicle_num=vehicle.vehicle_num,
                vehicle_model=vehicle.vehicle_model,
                dealer_name=vehicle.dealer_name,
                db=db
            )
            # Update ledger tracking
            vehicle.dealer_ledger_amount = current_ledger + ledger_amount_to_record

        db.commit()

        return {
            "status": 200,
            "message": message,
            "vehicle_id": vehicle.id,
            "dealer_amount": dealer_amount,
            "dealer_paid_amount": int(vehicle.dealer_paid_amount or 0),
            "dealer_paid": vehicle.dealer_paid,
            "dealer_paid_date": vehicle.dealer_paid_date.isoformat() if vehicle.dealer_paid_date else None,
            "ledger_recorded": ledger_amount_to_record,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling dealer payment: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle dealer payment: {str(e)}")


@router.post("/dealer/settle-multiple")
async def settle_multiple_dealer_payments(req: SettleMultipleDealerPaymentsRequest, db: Session = Depends(get_db)):
    """Settle all dealer payments for multiple vehicles at once (full payment).
    Creates separate ledger entries for each vehicle with vehicle details.
    """
    try:
        if not req.vehicle_ids:
            raise HTTPException(status_code=400, detail="No vehicle IDs provided")

        paid_date = req.paid_date or date.today()
        updated_count = 0
        total_ledger_recorded = 0

        vehicles = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id.in_(req.vehicle_ids)
        ).all()

        for vehicle in vehicles:
            dealer_amount = int(vehicle.dealer_amount or 0)
            current_paid = int(vehicle.dealer_paid_amount or 0)
            current_ledger = int(vehicle.dealer_ledger_amount or 0)

            if req.is_paid:
                # Full payment for this vehicle
                if current_paid < dealer_amount:
                    vehicle.dealer_paid_amount = dealer_amount
                    vehicle.dealer_paid = True
                    vehicle.dealer_paid_date = paid_date
                    updated_count += 1

                    # Record only the amount not yet in ledger (split by vehicle)
                    ledger_amount = dealer_amount - current_ledger
                    if ledger_amount > 0:
                        ConsultingLedgerService.record_dealer_payment(
                            finance_id=vehicle.finance_id,
                            vehicle_id=vehicle.id,
                            amount=ledger_amount,
                            txn_date=paid_date,
                            vehicle_name=vehicle.vehicle_name,
                            vehicle_num=vehicle.vehicle_num,
                            vehicle_model=vehicle.vehicle_model,
                            dealer_name=vehicle.dealer_name,
                            db=db
                        )
                        vehicle.dealer_ledger_amount = dealer_amount
                        total_ledger_recorded += ledger_amount
            else:
                # Reset payment (unsettle) - also revert ledger entries
                if vehicle.dealer_paid or current_paid > 0:
                    # Revert ledger entries for this vehicle
                    if current_ledger > 0:
                        ConsultingLedgerService.revert_dealer_payment(
                            finance_id=vehicle.finance_id,
                            vehicle_id=vehicle.id,
                            amount=current_ledger,
                            db=db
                        )
                        vehicle.dealer_ledger_amount = 0

                    vehicle.dealer_paid_amount = 0
                    vehicle.dealer_paid = False
                    vehicle.dealer_paid_date = None
                    updated_count += 1

        db.commit()

        return {
            "status": 200,
            "message": f"{updated_count} dealer payments {'settled' if req.is_paid else 'unsettled'} successfully",
            "updated_count": updated_count,
            "total_ledger_recorded": total_ledger_recorded,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling multiple dealer payments: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle dealer payments: {str(e)}")


# ==================== WORKSHOP ROUTES ====================

@router.post("/workshop/add")
async def add_workshop(req: AddWorkshopRequest, db: Session = Depends(get_db)):
    """Add a new workshop"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == req.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance not found")

        logger.info("CONSULTING WORKSHOP: add request finance_id=%s", req.finance_id)

        workshop = ConsultingWorkshop(
            finance_id=req.finance_id,
            workshop_name=req.workshop_name.strip(),
            mobile_number=req.mobile_number.strip() if req.mobile_number else None,
            location=req.location.strip() if req.location else None,
            specialization=req.specialization.strip() if req.specialization else None,
            photo_id=req.photo_id,
            note=req.note,
        )

        db.add(workshop)
        db.commit()
        db.refresh(workshop)

        return {
            "status": 200,
            "message": "Workshop added successfully",
            "workshop_id": workshop.id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adding workshop: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add workshop: {str(e)}")


@router.get("/workshop/view")
async def view_workshops(finance_id: int, db: Session = Depends(get_db)):
    """View all workshops with summary stats"""
    try:
        logger.info("CONSULTING WORKSHOP: view request finance_id=%s", finance_id)

        workshops = (
            db.query(ConsultingWorkshop)
            .filter(ConsultingWorkshop.finance_id == finance_id)
            .order_by(ConsultingWorkshop.created_at.desc())
            .all()
        )

        items = []
        total_workshops = len(workshops)
        total_expenses_all = 0
        total_pending_all = 0

        # First, add "Any" workshop for expenses with no workshop_id
        # Get all vehicle_ids for this finance
        finance_vehicles = db.query(ConsultingVehicle.id).filter(
            ConsultingVehicle.finance_id == finance_id
        ).all()
        vehicle_ids = [v.id for v in finance_vehicles]

        if vehicle_ids:
            any_expenses = db.query(VehicleExpense).filter(
                VehicleExpense.vehicle_id.in_(vehicle_ids),
                VehicleExpense.workshop_id == None
            ).all()

            if any_expenses:
                any_total_expenses = sum(int(e.amount or 0) for e in any_expenses)
                any_paid_amount = sum(int(e.paid_amount or 0) for e in any_expenses)
                any_pending_amount = sum(
                    max(0, int(e.amount or 0) - int(e.paid_amount or 0))
                    for e in any_expenses
                )
                any_total_vehicles = len(set(e.vehicle_id for e in any_expenses))

                total_expenses_all += any_total_expenses
                total_pending_all += any_pending_amount

                # Add "Any" workshop as the first item with id=0
                items.append(WorkshopItem(
                    id=0,  # Special ID for "Any" workshop
                    workshop_name="Any",
                    mobile_number=None,
                    location=None,
                    specialization=None,
                    photo_url=None,
                    created_at=datetime.now(),
                    total_vehicles=any_total_vehicles,
                    total_expenses=any_total_expenses,
                    paid_amount=any_paid_amount,
                    pending_amount=any_pending_amount,
                ))

        for workshop in workshops:
            photo_url = None
            if workshop.photo_id and workshop.photo:
                photo_url = get_presigned_url(workshop.photo.image_url)

            # Get expense stats for this workshop
            expenses = db.query(VehicleExpense).filter(
                VehicleExpense.workshop_id == workshop.id
            ).all()

            total_expenses = sum(int(e.amount or 0) for e in expenses)
            # Calculate paid and pending amounts
            paid_amount = sum(int(e.paid_amount or 0) for e in expenses)
            pending_amount = sum(
                max(0, int(e.amount or 0) - int(e.paid_amount or 0))
                for e in expenses
            )
            total_vehicles = len(set(e.vehicle_id for e in expenses))

            total_expenses_all += total_expenses
            total_pending_all += pending_amount

            items.append(WorkshopItem(
                id=workshop.id,
                workshop_name=workshop.workshop_name,
                mobile_number=workshop.mobile_number,
                location=workshop.location,
                specialization=workshop.specialization,
                photo_url=photo_url,
                created_at=workshop.created_at,
                total_vehicles=total_vehicles,
                total_expenses=total_expenses,
                paid_amount=paid_amount,
                pending_amount=pending_amount,
            ))

        return ViewWorkshopsResponse(
            items=items,
            summary={
                "total_workshops": total_workshops,
                "total_expenses": total_expenses_all,
                "total_pending": total_pending_all,
            }
        )

    except Exception as e:
        logger.error(f"Error viewing workshops: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch workshops: {str(e)}")


@router.get("/workshop/list")
async def list_workshops_dropdown(finance_id: int = Query(..., description="Finance ID"), db: Session = Depends(get_db)):
    """Get simple list of workshops for dropdowns - MUST be before {workshop_id} route"""
    try:
        workshops = db.query(ConsultingWorkshop).filter(
            ConsultingWorkshop.finance_id == finance_id
        ).order_by(ConsultingWorkshop.workshop_name).all()

        return {
            "status": 200,
            "items": [{"id": w.id, "workshop_name": w.workshop_name, "specialization": w.specialization} for w in workshops]
        }
    except Exception as e:
        logger.error(f"Error listing workshops: {e}")
        return {"status": 200, "items": []}


@router.get("/workshop/any")
async def get_any_workshop_details(finance_id: int, db: Session = Depends(get_db)):
    """Get details for 'Any' workshop (expenses with no specific workshop_id)"""
    try:
        logger.info("CONSULTING WORKSHOP: get 'Any' workshop details finance_id=%s", finance_id)

        # Get all vehicle_ids for this finance
        finance_vehicles = db.query(ConsultingVehicle.id).filter(
            ConsultingVehicle.finance_id == finance_id
        ).all()
        vehicle_ids = [v.id for v in finance_vehicles]

        if not vehicle_ids:
            # Return empty response if no vehicles
            workshop_detail = WorkshopDetailItem(
                id=0,
                workshop_name="Any",
                mobile_number=None,
                location=None,
                specialization=None,
                photo_url=None,
                created_at=datetime.now(),
                note=None,
                total_vehicles=0,
                total_expenses=0,
                paid_amount=0,
                pending_amount=0,
            )
            return WorkshopDetailResponse(workshop=workshop_detail, expenses=[])

        # Get all expenses without a specific workshop for this finance's vehicles
        expenses = db.query(VehicleExpense).filter(
            VehicleExpense.vehicle_id.in_(vehicle_ids),
            VehicleExpense.workshop_id == None
        ).order_by(VehicleExpense.expense_date.desc()).all()

        expense_items = []
        total_expenses = 0
        total_paid = 0
        pending_amount = 0

        for e in expenses:
            amount = int(e.amount or 0)
            paid = int(e.paid_amount or 0)
            remaining = max(0, amount - paid)

            total_expenses += amount
            total_paid += paid
            pending_amount += remaining

            # Get vehicle info
            vehicle = db.query(ConsultingVehicle).filter(
                ConsultingVehicle.id == e.vehicle_id
            ).first()

            expense_items.append(WorkshopExpenseItem(
                id=e.id,
                vehicle_id=e.vehicle_id,
                vehicle_num=vehicle.vehicle_num if vehicle else "Unknown",
                vehicle_name=vehicle.vehicle_name if vehicle else "Unknown",
                amount=amount,
                paid_amount=paid,
                remaining=remaining,
                expense_type=e.expense_type,
                expense_date=e.expense_date,
                is_settled=e.is_settled,
                settled_date=e.settled_date,
                note=e.note,
            ))

        total_vehicles = len(set(e.vehicle_id for e in expenses))

        workshop_detail = WorkshopDetailItem(
            id=0,  # Special ID for "Any" workshop
            workshop_name="Any",
            mobile_number=None,
            location=None,
            specialization=None,
            photo_url=None,
            created_at=datetime.now(),
            note="Expenses without a specific workshop",
            total_vehicles=total_vehicles,
            total_expenses=total_expenses,
            paid_amount=total_paid,
            pending_amount=pending_amount,
        )

        return WorkshopDetailResponse(workshop=workshop_detail, expenses=expense_items)

    except Exception as e:
        logger.error(f"Error getting 'Any' workshop details: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch workshop details: {str(e)}")


@router.get("/workshop/{workshop_id}")
async def get_workshop_details(workshop_id: int, finance_id: int, db: Session = Depends(get_db)):
    """Get workshop details with all associated expenses"""
    try:
        workshop = db.query(ConsultingWorkshop).filter(
            ConsultingWorkshop.id == workshop_id,
            ConsultingWorkshop.finance_id == finance_id
        ).first()

        if not workshop:
            raise HTTPException(status_code=404, detail="Workshop not found")

        photo_url = None
        if workshop.photo_id and workshop.photo:
            photo_url = get_presigned_url(workshop.photo.image_url)

        # Get all expenses from this workshop
        expenses = db.query(VehicleExpense).filter(
            VehicleExpense.workshop_id == workshop_id
        ).order_by(VehicleExpense.expense_date.desc()).all()

        expense_items = []
        total_expenses = 0
        total_paid = 0  # Track total paid amount
        pending_amount = 0

        for e in expenses:
            amount = int(e.amount or 0)
            paid = int(e.paid_amount or 0)
            remaining = max(0, amount - paid)

            total_expenses += amount
            total_paid += paid  # Add to total paid
            pending_amount += remaining

            # Get vehicle info
            vehicle = db.query(ConsultingVehicle).filter(
                ConsultingVehicle.id == e.vehicle_id
            ).first()

            expense_items.append(WorkshopExpenseItem(
                id=e.id,
                vehicle_id=e.vehicle_id,
                vehicle_num=vehicle.vehicle_num if vehicle else "Unknown",
                vehicle_name=vehicle.vehicle_name if vehicle else "Unknown",
                amount=amount,
                paid_amount=paid,
                remaining=remaining,  # Amount still unpaid
                expense_type=e.expense_type,
                expense_date=e.expense_date,
                is_settled=e.is_settled,
                settled_date=e.settled_date,
                note=e.note,
            ))

        total_vehicles = len(set(e.vehicle_id for e in expenses))

        workshop_detail = WorkshopDetailItem(
            id=workshop.id,
            workshop_name=workshop.workshop_name,
            mobile_number=workshop.mobile_number,
            location=workshop.location,
            specialization=workshop.specialization,
            photo_url=photo_url,
            created_at=workshop.created_at,
            note=workshop.note,
            total_vehicles=total_vehicles,
            total_expenses=total_expenses,
            paid_amount=total_paid,  # Total paid so far
            pending_amount=pending_amount,  # Remaining unpaid
        )

        return WorkshopDetailResponse(workshop=workshop_detail, expenses=expense_items)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting workshop details: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch workshop details: {str(e)}")


# ==================== WORKSHOP EXPENSE SETTLEMENT ====================

from services.consulting_ledger_service import ConsultingLedgerService


class SettleExpenseRequest(BaseModel):
    expense_id: int
    is_settled: bool = True
    settled_date: Optional[date] = None  # Date when expense was settled


class SettleMultipleExpensesRequest(BaseModel):
    expense_ids: List[int]
    is_settled: bool = True
    settled_date: Optional[date] = None


class SettleExpensePaymentRequest(BaseModel):
    """Request for partial or full expense payment"""
    expense_id: int
    amount: int  # Amount being paid now
    is_full_payment: bool = False  # If true, mark as fully paid
    paid_date: Optional[date] = None


def recompute_vehicle_totals(db: Session, vehicle_id: int) -> None:
    """Recompute vehicle totals based on settled expenses only"""
    from sqlalchemy import func as sqlfunc

    # Only count SETTLED expenses for total_expenses
    settled_total = db.query(sqlfunc.coalesce(sqlfunc.sum(VehicleExpense.amount), 0)).filter(
        VehicleExpense.vehicle_id == vehicle_id,
        VehicleExpense.is_settled == True
    ).scalar()

    vehicle = db.query(ConsultingVehicle).filter(ConsultingVehicle.id == vehicle_id).first()
    if vehicle:
        vehicle.total_expenses = int(settled_total)
        # Recalculate profit if sold
        if vehicle.sold_price is not None:
            vehicle.profit = int(vehicle.sold_price) - (int(vehicle.buy_price) + int(vehicle.total_expenses))
        else:
            vehicle.profit = None
        db.flush()


@router.post("/workshop/expense/settle")
async def settle_workshop_expense(req: SettleExpenseRequest, db: Session = Depends(get_db)):
    """Settle or unsettle a single workshop expense - records in ledger when settling"""
    try:
        expense = db.query(VehicleExpense).filter(
            VehicleExpense.id == req.expense_id
        ).first()

        if not expense:
            raise HTTPException(status_code=404, detail="Expense not found")

        # Get the vehicle to find finance_id
        vehicle = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id == expense.vehicle_id
        ).first()

        if not vehicle:
            raise HTTPException(status_code=404, detail="Vehicle not found")

        was_settled = expense.is_settled
        now_settling = req.is_settled
        expense_amount = int(expense.amount or 0)
        current_paid = int(expense.paid_amount or 0)

        # Only process if status is changing
        if was_settled != now_settling:
            expense.is_settled = now_settling

            if now_settling:
                # SETTLING: Record REMAINING amount in ledger (money OUT)
                expense.settled_date = req.settled_date or date.today()
                remaining_to_pay = expense_amount - current_paid

                if remaining_to_pay > 0:
                    ConsultingLedgerService.record_workshop_payment(
                        finance_id=vehicle.finance_id,
                        expense_id=expense.id,
                        vehicle_id=vehicle.id,
                        amount=remaining_to_pay,  # Only record what's remaining
                        txn_date=expense.settled_date,
                        expense_type=expense.expense_type,
                        vehicle_name=vehicle.vehicle_name,
                        vehicle_num=vehicle.vehicle_num,
                        vehicle_model=vehicle.vehicle_model,
                        workshop_name=expense.workshop_name,
                        db=db
                    )

                # Mark as fully paid
                expense.paid_amount = expense_amount
                expense.payment_status = "paid"
                expense.ledger_recorded = True
            else:
                # UNSETTLING: Revert from ledger (all entries for this expense)
                expense.settled_date = None
                expense.paid_amount = 0
                expense.payment_status = "unpaid"
                ConsultingLedgerService.revert_workshop_payment(
                    finance_id=vehicle.finance_id,
                    expense_id=expense.id,
                    amount=0,  # Ignored - function calculates actual from entries
                    db=db
                )
                expense.ledger_recorded = False

            # Recompute vehicle totals (only settled expenses count)
            recompute_vehicle_totals(db, vehicle.id)

        db.commit()

        return {
            "status": 200,
            "message": f"Expense {'settled' if req.is_settled else 'unsettled'} successfully",
            "expense_id": expense.id,
            "is_settled": expense.is_settled,
            "settled_date": expense.settled_date.isoformat() if expense.settled_date else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling expense: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle expense: {str(e)}")


@router.post("/workshop/expense/settle-multiple")
async def settle_multiple_expenses(req: SettleMultipleExpensesRequest, db: Session = Depends(get_db)):
    """Settle or unsettle multiple workshop expenses at once - records in ledger"""
    try:
        if not req.expense_ids:
            raise HTTPException(status_code=400, detail="No expense IDs provided")

        settled_date = req.settled_date or date.today()
        updated_count = 0
        affected_vehicles = set()

        # Process each expense individually to handle ledger
        expenses = db.query(VehicleExpense).filter(
            VehicleExpense.id.in_(req.expense_ids)
        ).all()

        for expense in expenses:
            was_settled = expense.is_settled
            now_settling = req.is_settled
            expense_amount = int(expense.amount or 0)
            current_paid = int(expense.paid_amount or 0)

            if was_settled != now_settling:
                # Get vehicle for finance_id
                vehicle = db.query(ConsultingVehicle).filter(
                    ConsultingVehicle.id == expense.vehicle_id
                ).first()

                if not vehicle:
                    continue

                expense.is_settled = now_settling

                if now_settling:
                    expense.settled_date = settled_date
                    remaining_to_pay = expense_amount - current_paid

                    if remaining_to_pay > 0:
                        ConsultingLedgerService.record_workshop_payment(
                            finance_id=vehicle.finance_id,
                            expense_id=expense.id,
                            vehicle_id=vehicle.id,
                            amount=remaining_to_pay,  # Only record remaining
                            txn_date=settled_date,
                            expense_type=expense.expense_type,
                            vehicle_name=vehicle.vehicle_name,
                            vehicle_num=vehicle.vehicle_num,
                            vehicle_model=vehicle.vehicle_model,
                            workshop_name=expense.workshop_name,
                            db=db
                        )

                    # Mark as fully paid
                    expense.paid_amount = expense_amount
                    expense.payment_status = "paid"
                    expense.ledger_recorded = True
                else:
                    expense.settled_date = None
                    expense.paid_amount = 0
                    expense.payment_status = "unpaid"
                    ConsultingLedgerService.revert_workshop_payment(
                        finance_id=vehicle.finance_id,
                        expense_id=expense.id,
                        amount=0,  # Ignored - function calculates actual
                        db=db
                    )
                    expense.ledger_recorded = False

                affected_vehicles.add(vehicle.id)
                updated_count += 1

        # Recompute totals for all affected vehicles
        for vehicle_id in affected_vehicles:
            recompute_vehicle_totals(db, vehicle_id)

        db.commit()

        return {
            "status": 200,
            "message": f"{updated_count} expenses {'settled' if req.is_settled else 'unsettled'} successfully",
            "updated_count": updated_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling multiple expenses: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle expenses: {str(e)}")


@router.post("/workshop/expense/pay")
async def pay_workshop_expense(req: SettleExpensePaymentRequest, db: Session = Depends(get_db)):
    """Pay workshop expense - supports partial and full payments"""
    try:
        expense = db.query(VehicleExpense).filter(
            VehicleExpense.id == req.expense_id
        ).first()

        if not expense:
            raise HTTPException(status_code=404, detail="Expense not found")

        # Get the vehicle to find finance_id
        vehicle = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id == expense.vehicle_id
        ).first()

        if not vehicle:
            raise HTTPException(status_code=404, detail="Vehicle not found")

        expense_amount = int(expense.amount or 0)
        current_paid = int(expense.paid_amount or 0)
        payment_amount = req.amount
        paid_date = req.paid_date or date.today()

        if req.is_full_payment:
            # Full payment - mark as fully paid
            new_paid_amount = expense_amount
            expense.paid_amount = new_paid_amount
            expense.is_settled = True
            expense.settled_date = paid_date
            message = "Full payment settled"

            # Record remaining amount in ledger
            remaining_to_pay = expense_amount - current_paid
            if remaining_to_pay > 0:
                ConsultingLedgerService.record_workshop_payment(
                    finance_id=vehicle.finance_id,
                    expense_id=expense.id,
                    vehicle_id=vehicle.id,
                    amount=remaining_to_pay,
                    txn_date=paid_date,
                    expense_type=expense.expense_type,
                    vehicle_name=vehicle.vehicle_name,
                    vehicle_num=vehicle.vehicle_num,
                    vehicle_model=vehicle.vehicle_model,
                    workshop_name=expense.workshop_name,
                    db=db
                )
                expense.ledger_recorded = True
        else:
            # Partial payment - add to paid amount
            new_paid_amount = current_paid + payment_amount
            expense.paid_amount = new_paid_amount

            # Record partial payment in ledger
            ConsultingLedgerService.record_workshop_payment(
                finance_id=vehicle.finance_id,
                expense_id=expense.id,
                vehicle_id=vehicle.id,
                amount=payment_amount,
                txn_date=paid_date,
                expense_type=expense.expense_type,
                vehicle_name=vehicle.vehicle_name,
                vehicle_num=vehicle.vehicle_num,
                vehicle_model=vehicle.vehicle_model,
                workshop_name=expense.workshop_name,
                db=db
            )
            expense.ledger_recorded = True

            # Check if now fully paid
            if new_paid_amount >= expense_amount:
                expense.is_settled = True
                expense.settled_date = paid_date
                message = "Payment completed - fully settled"
            else:
                expense.is_settled = False
                expense.settled_date = None
                remaining = expense_amount - new_paid_amount
                message = f"Partial payment recorded. Remaining: ₹{remaining}"

        # Recompute vehicle totals
        recompute_vehicle_totals(db, vehicle.id)

        db.commit()

        return {
            "status": 200,
            "message": message,
            "expense_id": expense.id,
            "amount": expense_amount,
            "paid_amount": int(expense.paid_amount or 0),
            "is_settled": expense.is_settled,
            "settled_date": expense.settled_date.isoformat() if expense.settled_date else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error paying workshop expense: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to pay expense: {str(e)}")


@router.post("/workshop/expense/settle-all")
async def settle_all_workshop_expenses(workshop_id: int, finance_id: int, db: Session = Depends(get_db)):
    """Settle all pending expenses for a workshop at once (full payment)"""
    try:
        # Get all unsettled expenses for this workshop
        expenses = db.query(VehicleExpense).filter(
            VehicleExpense.workshop_id == workshop_id
        ).all()

        paid_date = date.today()
        updated_count = 0
        affected_vehicles = set()

        for expense in expenses:
            expense_amount = int(expense.amount or 0)
            current_paid = int(expense.paid_amount or 0)
            remaining = expense_amount - current_paid

            if remaining > 0:
                # Get vehicle for finance_id
                vehicle = db.query(ConsultingVehicle).filter(
                    ConsultingVehicle.id == expense.vehicle_id
                ).first()

                if not vehicle:
                    continue

                # Full payment
                expense.paid_amount = expense_amount
                expense.payment_status = "paid"
                expense.is_settled = True
                expense.settled_date = paid_date

                # Record in ledger
                ConsultingLedgerService.record_workshop_payment(
                    finance_id=vehicle.finance_id,
                    expense_id=expense.id,
                    vehicle_id=vehicle.id,
                    amount=remaining,
                    txn_date=paid_date,
                    expense_type=expense.expense_type,
                    vehicle_name=vehicle.vehicle_name,
                    vehicle_num=vehicle.vehicle_num,
                    vehicle_model=vehicle.vehicle_model,
                    workshop_name=expense.workshop_name,
                    db=db
                )
                expense.ledger_recorded = True

                affected_vehicles.add(vehicle.id)
                updated_count += 1

        # Recompute totals for all affected vehicles
        for vehicle_id in affected_vehicles:
            recompute_vehicle_totals(db, vehicle_id)

        db.commit()

        return {
            "status": 200,
            "message": f"{updated_count} expenses settled successfully",
            "updated_count": updated_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling all workshop expenses: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle expenses: {str(e)}")


@router.post("/workshop/expense/settle-all-any")
async def settle_all_any_workshop_expenses(finance_id: int, db: Session = Depends(get_db)):
    """Settle all pending expenses for 'Any' workshop (expenses with no specific workshop_id)"""
    try:
        # Get all vehicle_ids for this finance
        finance_vehicles = db.query(ConsultingVehicle.id).filter(
            ConsultingVehicle.finance_id == finance_id
        ).all()
        vehicle_ids = [v.id for v in finance_vehicles]

        if not vehicle_ids:
            return {
                "status": 200,
                "message": "No expenses to settle",
                "updated_count": 0,
            }

        # Get all unsettled expenses with no workshop_id for this finance's vehicles
        expenses = db.query(VehicleExpense).filter(
            VehicleExpense.vehicle_id.in_(vehicle_ids),
            VehicleExpense.workshop_id == None
        ).all()

        paid_date = date.today()
        updated_count = 0
        affected_vehicles = set()

        for expense in expenses:
            expense_amount = int(expense.amount or 0)
            current_paid = int(expense.paid_amount or 0)
            remaining = expense_amount - current_paid

            if remaining > 0:
                # Get vehicle for finance_id
                vehicle = db.query(ConsultingVehicle).filter(
                    ConsultingVehicle.id == expense.vehicle_id
                ).first()

                if not vehicle:
                    continue

                # Full payment
                expense.paid_amount = expense_amount
                expense.payment_status = "paid"
                expense.is_settled = True
                expense.settled_date = paid_date

                # Record in ledger
                ConsultingLedgerService.record_workshop_payment(
                    finance_id=vehicle.finance_id,
                    expense_id=expense.id,
                    vehicle_id=vehicle.id,
                    amount=remaining,
                    txn_date=paid_date,
                    expense_type=expense.expense_type,
                    vehicle_name=vehicle.vehicle_name,
                    vehicle_num=vehicle.vehicle_num,
                    vehicle_model=vehicle.vehicle_model,
                    workshop_name=expense.workshop_name or "Any",
                    db=db
                )
                expense.ledger_recorded = True

                affected_vehicles.add(vehicle.id)
                updated_count += 1

        # Recompute totals for all affected vehicles
        for vehicle_id in affected_vehicles:
            recompute_vehicle_totals(db, vehicle_id)

        db.commit()

        return {
            "status": 200,
            "message": f"{updated_count} expenses settled successfully",
            "updated_count": updated_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error settling all 'Any' workshop expenses: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to settle expenses: {str(e)}")


# ==================== BROKER ROUTES ====================

@router.post("/broker/add")
async def add_broker(req: AddBrokerRequest, db: Session = Depends(get_db)):
    """Add a new broker"""
    try:
        finance = db.query(Finance).filter(Finance.finance_id == req.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance not found")

        logger.info("CONSULTING BROKER: add request finance_id=%s", req.finance_id)

        broker = ConsultingBroker(
            finance_id=req.finance_id,
            broker_name=req.broker_name.strip(),
            mobile_number=req.mobile_number.strip() if req.mobile_number else None,
            commission_type=req.commission_type,
            default_commission=req.default_commission,
            photo_id=req.photo_id,
            note=req.note,
        )

        db.add(broker)
        db.commit()
        db.refresh(broker)

        return {
            "status": 200,
            "message": "Broker added successfully",
            "broker_id": broker.id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adding broker: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add broker: {str(e)}")


@router.get("/broker/view")
async def view_brokers(finance_id: int, db: Session = Depends(get_db)):
    """View all brokers with summary stats"""
    try:
        logger.info("CONSULTING BROKER: view request finance_id=%s", finance_id)

        brokers = (
            db.query(ConsultingBroker)
            .filter(ConsultingBroker.finance_id == finance_id)
            .order_by(ConsultingBroker.created_at.desc())
            .all()
        )

        items = []
        total_brokers = len(brokers)
        total_commission_all = 0
        total_pending_all = 0

        for broker in brokers:
            photo_url = None
            if broker.photo_id and broker.photo:
                photo_url = get_presigned_url(broker.photo.image_url)

            # Get commission stats for this broker - use actual paid_amount for partial payment support
            commissions = db.query(ConsultingBrokerCommission).filter(
                ConsultingBrokerCommission.broker_id == broker.id
            ).all()

            total_deals = len(commissions)
            total_commission = sum(int(c.commission_amount or 0) for c in commissions)
            paid_commission = sum(int(c.paid_amount or 0) for c in commissions)
            pending_commission = sum(
                int(c.commission_amount or 0) - int(c.paid_amount or 0)
                for c in commissions
            )

            total_commission_all += total_commission
            total_pending_all += pending_commission

            items.append(BrokerItem(
                id=broker.id,
                broker_name=broker.broker_name,
                mobile_number=broker.mobile_number,
                commission_type=broker.commission_type,
                default_commission=broker.default_commission,
                photo_url=photo_url,
                created_at=broker.created_at,
                total_deals=total_deals,
                total_commission=total_commission,
                pending_commission=pending_commission,
                paid_commission=paid_commission,
            ))

        return ViewBrokersResponse(
            items=items,
            summary={
                "total_brokers": total_brokers,
                "total_commission": total_commission_all,
                "total_pending": total_pending_all,
            }
        )

    except Exception as e:
        logger.error(f"Error viewing brokers: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch brokers: {str(e)}")


@router.get("/broker/list")
async def list_brokers_dropdown(finance_id: int = Query(..., description="Finance ID"), db: Session = Depends(get_db)):
    """Get simple list of brokers for dropdowns - MUST be before {broker_id} route"""
    try:
        brokers = db.query(ConsultingBroker).filter(
            ConsultingBroker.finance_id == finance_id
        ).order_by(ConsultingBroker.broker_name).all()

        return {
            "status": 200,
            "items": [{"id": b.id, "broker_name": b.broker_name, "default_commission": b.default_commission} for b in brokers]
        }
    except Exception as e:
        logger.error(f"Error listing brokers: {e}")
        return {"status": 200, "items": []}


@router.get("/broker/{broker_id}")
async def get_broker_details(broker_id: int, finance_id: int, db: Session = Depends(get_db)):
    """Get broker details with all associated commissions"""
    try:
        broker = db.query(ConsultingBroker).filter(
            ConsultingBroker.id == broker_id,
            ConsultingBroker.finance_id == finance_id
        ).first()

        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        photo_url = None
        if broker.photo_id and broker.photo:
            photo_url = get_presigned_url(broker.photo.image_url)

        # Get all commissions for this broker
        commissions = db.query(ConsultingBrokerCommission).filter(
            ConsultingBrokerCommission.broker_id == broker_id
        ).order_by(ConsultingBrokerCommission.created_at.desc()).all()

        commission_items = []
        total_commission = 0
        paid_commission = 0
        pending_commission = 0

        for c in commissions:
            commission_amount = int(c.commission_amount or 0)
            paid_amount = int(c.paid_amount or 0)
            remaining = commission_amount - paid_amount

            total_commission += commission_amount
            paid_commission += paid_amount
            pending_commission += remaining

            # Get vehicle info
            vehicle = db.query(ConsultingVehicle).filter(
                ConsultingVehicle.id == c.vehicle_id
            ).first()

            commission_items.append(BrokerCommissionItem(
                id=c.id,
                vehicle_id=c.vehicle_id,
                vehicle_num=vehicle.vehicle_num if vehicle else "Unknown",
                vehicle_name=vehicle.vehicle_name if vehicle else "Unknown",
                commission_amount=commission_amount,
                paid_amount=paid_amount,
                commission_type=c.commission_type,
                status=c.status.value,
                paid_date=c.paid_date,
                created_at=c.created_at,
            ))

        total_deals = len(commissions)

        broker_detail = BrokerDetailItem(
            id=broker.id,
            broker_name=broker.broker_name,
            mobile_number=broker.mobile_number,
            commission_type=broker.commission_type,
            default_commission=broker.default_commission,
            photo_url=photo_url,
            created_at=broker.created_at,
            note=broker.note,
            total_deals=total_deals,
            total_commission=total_commission,
            pending_commission=pending_commission,
            paid_commission=paid_commission,
        )

        return BrokerDetailResponse(broker=broker_detail, commissions=commission_items)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting broker details: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch broker details: {str(e)}")


@router.post("/broker/commission/add")
async def add_commission(req: AddCommissionRequest, db: Session = Depends(get_db)):
    """Add a commission for a broker"""
    try:
        # Verify broker exists
        broker = db.query(ConsultingBroker).filter(
            ConsultingBroker.id == req.broker_id,
            ConsultingBroker.finance_id == req.finance_id
        ).first()
        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        # Verify vehicle exists
        vehicle = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id == req.vehicle_id,
            ConsultingVehicle.finance_id == req.finance_id
        ).first()
        if not vehicle:
            raise HTTPException(status_code=404, detail="Vehicle not found")

        commission = ConsultingBrokerCommission(
            finance_id=req.finance_id,
            broker_id=req.broker_id,
            vehicle_id=req.vehicle_id,
            commission_amount=req.commission_amount,
            commission_type=req.commission_type,
            status=CommissionStatus.pending,
            paid_amount=0,
            ledger_amount=0,
            note=req.note,
        )

        db.add(commission)
        db.commit()
        db.refresh(commission)

        return {
            "status": 200,
            "message": "Commission added successfully",
            "commission_id": commission.id,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adding commission: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add commission: {str(e)}")


@router.post("/broker/commission/pay")
async def pay_commission(req: PayCommissionRequest, db: Session = Depends(get_db)):
    """Pay a broker commission - supports partial and full payments.
    Records the payment in the ledger on the settlement date with vehicle and broker details.
    """
    try:
        commission = db.query(ConsultingBrokerCommission).filter(
            ConsultingBrokerCommission.id == req.commission_id
        ).first()

        if not commission:
            raise HTTPException(status_code=404, detail="Commission not found")

        # Get current amounts
        total_commission = int(commission.commission_amount or 0)
        current_paid = int(commission.paid_amount or 0)
        current_ledger = int(commission.ledger_amount or 0)
        payment_amount = req.paid_amount
        settlement_date = req.paid_date or date.today()

        # Get vehicle and broker info for ledger note
        vehicle = db.query(ConsultingVehicle).filter(
            ConsultingVehicle.id == commission.vehicle_id
        ).first()
        broker = db.query(ConsultingBroker).filter(
            ConsultingBroker.id == commission.broker_id
        ).first()

        # Calculate how much to record in ledger (only new payment amount)
        ledger_amount_to_record = 0

        if req.is_full_payment:
            # Full payment - mark as fully paid
            remaining_to_pay = total_commission - current_paid
            commission.paid_amount = total_commission
            commission.status = CommissionStatus.paid
            commission.paid_date = settlement_date
            message = "Full payment settled"

            # Record only the remaining amount not yet in ledger
            ledger_amount_to_record = total_commission - current_ledger
        else:
            # Partial payment - add to paid amount
            new_paid_amount = current_paid + payment_amount
            commission.paid_amount = new_paid_amount

            # Check if now fully paid
            if new_paid_amount >= total_commission:
                commission.status = CommissionStatus.paid
                commission.paid_date = settlement_date
                message = "Payment completed - fully settled"
            else:
                # Keep as pending for partial
                remaining = total_commission - new_paid_amount
                message = f"Partial payment recorded. Remaining: ₹{remaining}"

            # Record the payment amount in ledger
            ledger_amount_to_record = payment_amount

        if req.note:
            commission.note = req.note

        # Record in ledger if there's amount to record
        if ledger_amount_to_record > 0 and vehicle:
            ConsultingLedgerService.record_broker_commission_payment(
                finance_id=commission.finance_id,
                commission_id=commission.id,
                vehicle_id=vehicle.id,
                amount=ledger_amount_to_record,
                txn_date=settlement_date,
                vehicle_name=vehicle.vehicle_name,
                vehicle_num=vehicle.vehicle_num,
                vehicle_model=vehicle.vehicle_model,
                broker_name=broker.broker_name if broker else None,
                db=db
            )
            # Update ledger tracking
            commission.ledger_amount = current_ledger + ledger_amount_to_record

        db.commit()

        return {
            "status": 200,
            "message": message,
            "commission_id": commission.id,
            "commission_amount": total_commission,
            "paid_amount": int(commission.paid_amount or 0),
            "commission_status": commission.status.value,
            "paid_date": commission.paid_date.isoformat() if commission.paid_date else None,
            "ledger_recorded": ledger_amount_to_record,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error paying commission: {e}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to pay commission: {str(e)}")
