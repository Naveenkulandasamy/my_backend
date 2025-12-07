"""
Broker Commission Management Routes
Handles viewing, filtering, and payment of broker commissions
"""

import os
import boto3
import logging
from botocore.config import Config
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import Optional, List
from datetime import datetime, date

from database import get_db
from models import (
    Broker, BrokerCommission, CommissionStatus, Loan, Customer,
    Vehicle, Attachment, Finance
)

router = APIRouter(prefix="/broker-commissions", tags=["Broker Commissions"])
logger = logging.getLogger("routes.owner.broker_commissions")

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


# ==================== Schemas ====================

class BrokerInfo(BaseModel):
    id: int
    broker_name: str
    mobile_number: str
    photo_url: Optional[str] = None


class CommissionSummary(BaseModel):
    total_vehicles: int
    total_commission: int
    total_paid: int
    total_pending: int


class VehicleInfo(BaseModel):
    vehicle_id: int
    registration_no: str
    vehicle_model: str
    vehicle_name: str


class CommissionItem(BaseModel):
    id: int
    loan_id: int
    hp_id: str
    customer_name: str
    vehicles: List[VehicleInfo]
    commission_amount: int
    status: str
    paid_date: Optional[datetime] = None
    note: Optional[str] = None
    created_at: datetime


class BrokerCommissionsResponse(BaseModel):
    status: int = 200
    broker: BrokerInfo
    summary: CommissionSummary
    commissions: List[CommissionItem]


class PayCommissionRequest(BaseModel):
    commission_id: int
    paid_date: Optional[date] = None
    note: Optional[str] = None


class UpdateCommissionRequest(BaseModel):
    commission_id: int
    commission_amount: Optional[int] = None
    status: Optional[str] = None  # 'paid' or 'pending'
    paid_date: Optional[date] = None
    note: Optional[str] = None


# ==================== Routes ====================

@router.get("/broker/{broker_id}")
async def get_broker_commissions(
    broker_id: int,
    finance_id: int,
    status_filter: Optional[str] = None,  # 'all', 'paid', 'pending'
    db: Session = Depends(get_db)
):
    """
    Get all commissions for a broker with summary and details
    """
    try:
        # Get broker info
        broker = db.query(Broker).filter(
            Broker.id == broker_id,
            Broker.finance_id == finance_id
        ).first()

        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        # Generate photo URL if exists
        photo_url = None
        if broker.photo_id and broker.photo:
            try:
                photo_url = s3_client.generate_presigned_url(
                    ClientMethod="get_object",
                    Params={
                        "Bucket": S3_BUCKET,
                        "Key": broker.photo.image_url,
                    },
                    ExpiresIn=3600,
                )
            except Exception as e:
                print(f"Error generating presigned URL: {e}")

        broker_info = BrokerInfo(
            id=broker.id,
            broker_name=broker.broker_name,
            mobile_number=broker.mobile_number,
            photo_url=photo_url
        )

        # Get all commissions for this broker
        query = db.query(BrokerCommission).filter(
            BrokerCommission.broker_id == broker_id,
            BrokerCommission.finance_id == finance_id
        )

        # Apply status filter
        if status_filter and status_filter != "all":
            if status_filter == "paid":
                query = query.filter(BrokerCommission.status == CommissionStatus.paid)
            elif status_filter == "pending":
                query = query.filter(BrokerCommission.status == CommissionStatus.pending)

        commissions = query.order_by(BrokerCommission.created_at.desc()).all()

        # Calculate summary
        all_commissions = db.query(BrokerCommission).filter(
            BrokerCommission.broker_id == broker_id,
            BrokerCommission.finance_id == finance_id
        ).all()

        total_vehicles = sum(len(c.vehicle_ids) if isinstance(c.vehicle_ids, list) else 0
                           for c in all_commissions)
        total_commission = sum(c.commission_amount for c in all_commissions)
        total_paid = sum(c.commission_amount for c in all_commissions
                        if c.status == CommissionStatus.paid)
        total_pending = total_commission - total_paid

        summary = CommissionSummary(
            total_vehicles=total_vehicles,
            total_commission=total_commission,
            total_paid=total_paid,
            total_pending=total_pending
        )

        # Build commission items with vehicle and customer details
        commission_items = []
        for commission in commissions:
            # Get loan details
            loan = commission.loan
            if not loan:
                continue

            customer = loan.customer
            hp_id = customer.hp_id if customer else "N/A"
            customer_name = customer.full_name if customer else "N/A"

            # Get vehicle details from vehicle_ids JSON
            vehicles = []
            if commission.vehicle_ids and isinstance(commission.vehicle_ids, list):
                for vehicle_data in commission.vehicle_ids:
                    # vehicle_data is a dict with vehicle information
                    if isinstance(vehicle_data, dict):
                        # Try to get the actual vehicle from DB for latest data
                        reg_no = vehicle_data.get('registration_no', '')
                        vehicle_db = db.query(Vehicle).filter(
                            Vehicle.registration_no == reg_no
                        ).first()

                        if vehicle_db:
                            vehicles.append(VehicleInfo(
                                vehicle_id=vehicle_db.vehicle_id,
                                registration_no=vehicle_db.registration_no,
                                vehicle_model=vehicle_db.vehicle_model,
                                vehicle_name=vehicle_db.vehicle_name
                            ))
                        else:
                            # Use stored data if vehicle not found in DB
                            vehicles.append(VehicleInfo(
                                vehicle_id=vehicle_data.get('vehicle_id', 0),
                                registration_no=vehicle_data.get('registration_no', 'N/A'),
                                vehicle_model=vehicle_data.get('vehicle_model', 'N/A'),
                                vehicle_name=vehicle_data.get('vehicle_name', 'N/A')
                            ))

            commission_items.append(CommissionItem(
                id=commission.id,
                loan_id=commission.loan_id,
                hp_id=hp_id,
                customer_name=customer_name,
                vehicles=vehicles,
                commission_amount=commission.commission_amount,
                status=commission.status.value,
                paid_date=commission.paid_date,
                note=commission.note,
                created_at=commission.created_at
            ))

        return BrokerCommissionsResponse(
            broker=broker_info,
            summary=summary,
            commissions=commission_items
        )

    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching broker commissions: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch commissions: {str(e)}")


@router.post("/pay")
async def pay_commission(req: PayCommissionRequest, db: Session = Depends(get_db)):
    """
    Mark a commission as paid
    """
    try:
        commission = db.query(BrokerCommission).filter(
            BrokerCommission.id == req.commission_id
        ).first()

        if not commission:
            raise HTTPException(status_code=404, detail="Commission not found")

        if commission.status == CommissionStatus.paid:
            raise HTTPException(status_code=400, detail="Commission already marked as paid")

        # Update commission
        commission.status = CommissionStatus.paid
        commission.paid_date = req.paid_date or datetime.now()
        if req.note:
            commission.note = req.note

        db.commit()
        db.refresh(commission)

        return {
            "status": 200,
            "message": "Commission marked as paid successfully",
            "commission_id": commission.id,
            "paid_date": commission.paid_date
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Error paying commission: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to pay commission: {str(e)}")


@router.get("/loan/{loan_id}")
async def get_loan_commission(loan_id: int, db: Session = Depends(get_db)):
    """
    Get commission details for a specific loan
    """
    try:
        commission = db.query(BrokerCommission).filter(
            BrokerCommission.loan_id == loan_id
        ).first()

        if not commission:
            return {
                "status": 200,
                "message": "No commission found for this loan",
                "commission": None
            }

        broker = commission.broker

        return {
            "status": 200,
            "commission": {
                "id": commission.id,
                "broker_id": commission.broker_id,
                "broker_name": broker.broker_name if broker else "N/A",
                "commission_amount": commission.commission_amount,
                "status": commission.status.value,
                "paid_date": commission.paid_date,
                "created_at": commission.created_at
            }
        }

    except Exception as e:
        print(f"Error fetching loan commission: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch commission: {str(e)}")


@router.get("/finance-summary/{finance_id}")
async def get_finance_broker_summary(
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get overall broker commission summary for a finance
    Returns: Total loans with brokers, total commission, unpaid commission
    """
    try:
        # Get all commissions for this finance
        commissions = db.query(BrokerCommission).filter(
            BrokerCommission.finance_id == finance_id
        ).all()

        # Calculate totals
        total_loans = len(set([c.loan_id for c in commissions]))  # Unique loans
        total_commission = sum([c.commission_amount for c in commissions])
        unpaid_commission = sum([
            c.commission_amount
            for c in commissions
            if c.status == CommissionStatus.pending
        ])
        paid_commission = sum([
            c.commission_amount
            for c in commissions
            if c.status == CommissionStatus.paid
        ])

        return {
            "status": 200,
            "summary": {
                "total_loans": total_loans,
                "total_commission": total_commission,
                "paid_commission": paid_commission,
                "unpaid_commission": unpaid_commission
            }
        }

    except Exception as e:
        print(f"Error fetching finance broker summary: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch summary: {str(e)}")


@router.get("/all-commissions/{finance_id}")
async def get_all_commissions_for_finance(
    finance_id: int,
    status_filter: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """
    Get all commissions for a finance (across all brokers)
    """
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("BROKER_COMMISSIONS: all-commissions request finance_id=%s finance_name=%s", finance_id, finance_name)

        # Base query
        query = db.query(BrokerCommission).filter(
            BrokerCommission.finance_id == finance_id
        )

        # Apply status filter
        if status_filter and status_filter.lower() != "all":
            if status_filter.lower() == "paid":
                query = query.filter(BrokerCommission.status == CommissionStatus.paid)
            elif status_filter.lower() == "pending":
                query = query.filter(BrokerCommission.status == CommissionStatus.pending)

        commissions = query.order_by(BrokerCommission.created_at.desc()).all()

        # Build response
        commission_list = []
        for commission in commissions:
            # Get loan details
            loan = db.query(Loan).filter(Loan.loan_id == commission.loan_id).first()
            if not loan:
                continue

            # Get customer name
            customer = db.query(Customer).filter(Customer.customer_id == loan.customer_id).first()
            customer_name = customer.full_name if customer else "N/A"

            # Get broker details
            broker = db.query(Broker).filter(Broker.id == commission.broker_id).first()

            # Get vehicle details from vehicle_ids JSON
            vehicles = []
            if commission.vehicle_ids:
                for vehicle_data in commission.vehicle_ids:
                    vehicles.append({
                        "registration_no": vehicle_data.get("registration_no", "N/A"),
                        "vehicle_model": vehicle_data.get("vehicle_model", "N/A"),
                        "vehicle_name": vehicle_data.get("vehicle_name", "N/A"),
                    })

            # Get hp_id from customer
            hp_id = customer.hp_id if customer else "N/A"

            commission_list.append({
                "id": commission.id,
                "loan_id": commission.loan_id,
                "hp_id": hp_id,
                "customer_name": customer_name,
                "broker_id": commission.broker_id,
                "broker_name": broker.broker_name if broker else "N/A",
                "broker_mobile": broker.mobile_number if broker else "N/A",
                "vehicles": vehicles,
                "commission_amount": commission.commission_amount,
                "status": commission.status.value,
                "paid_date": commission.paid_date,
                "note": commission.note,
                "created_at": commission.created_at
            })

        return {
            "status": 200,
            "commissions": commission_list
        }

    except Exception as e:
        print(f"Error fetching all commissions: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch commissions: {str(e)}")


@router.put("/update")
async def update_commission(
    req: UpdateCommissionRequest,
    db: Session = Depends(get_db)
):
    """
    Update commission details (amount, status, note)
    """
    try:
        commission = db.query(BrokerCommission).filter(
            BrokerCommission.id == req.commission_id
        ).first()

        if not commission:
            raise HTTPException(status_code=404, detail="Commission not found")

        # Update fields if provided
        if req.commission_amount is not None:
            commission.commission_amount = req.commission_amount

        if req.status:
            if req.status.lower() == "paid":
                commission.status = CommissionStatus.paid
                commission.paid_date = req.paid_date or datetime.now()
            elif req.status.lower() == "pending":
                commission.status = CommissionStatus.pending
                commission.paid_date = None

        if req.note is not None:
            commission.note = req.note

        db.commit()

        return {
            "status": 200,
            "message": "Commission updated successfully",
            "commission_id": commission.id
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Error updating commission: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to update commission: {str(e)}")


@router.delete("/delete/{commission_id}")
async def delete_commission(
    commission_id: int,
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Delete a commission record
    """
    try:
        commission = db.query(BrokerCommission).filter(
            BrokerCommission.id == commission_id,
            BrokerCommission.finance_id == finance_id
        ).first()

        if not commission:
            raise HTTPException(status_code=404, detail="Commission not found")

        db.delete(commission)
        db.commit()

        return {
            "status": 200,
            "message": "Commission deleted successfully"
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Error deleting commission: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to delete commission: {str(e)}")


@router.get("/brokers-list/{finance_id}")
async def get_brokers_with_commission_summary(
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get all brokers for a finance with their commission summary
    Returns: List of brokers with photo, name, mobile, and total commission count
    """
    try:
        # Get all brokers for this finance
        brokers = db.query(Broker).filter(
            Broker.finance_id == finance_id
        ).order_by(Broker.created_at.desc()).all()

        broker_list = []
        for broker in brokers:
            # Generate photo URL if exists
            photo_url = None
            if broker.photo_id and broker.photo:
                try:
                    photo_url = s3_client.generate_presigned_url(
                        ClientMethod="get_object",
                        Params={
                            "Bucket": S3_BUCKET,
                            "Key": broker.photo.image_url,
                        },
                        ExpiresIn=3600,
                    )
                except Exception as e:
                    print(f"Error generating presigned URL: {e}")

            # Get commission summary for this broker
            commissions = db.query(BrokerCommission).filter(
                BrokerCommission.broker_id == broker.id,
                BrokerCommission.finance_id == finance_id
            ).all()

            total_loans = len(set([c.loan_id for c in commissions]))
            total_commission = sum([c.commission_amount for c in commissions])
            unpaid_commission = sum([
                c.commission_amount
                for c in commissions
                if c.status == CommissionStatus.pending
            ])

            broker_list.append({
                "id": broker.id,
                "broker_name": broker.broker_name,
                "mobile_number": broker.mobile_number,
                "photo_url": photo_url,
                "total_loans": total_loans,
                "total_commission": total_commission,
                "unpaid_commission": unpaid_commission
            })

        return {
            "status": 200,
            "brokers": broker_list
        }

    except Exception as e:
        print(f"Error fetching brokers list: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch brokers: {str(e)}")


@router.get("/broker-detail/{broker_id}")
async def get_broker_detail_with_commissions(
    broker_id: int,
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get broker details with summary cards and commission list
    Returns: Broker info, summary (total loans, total commission, unpaid commission), and commission list
    """
    try:
        # Get broker info
        broker = db.query(Broker).filter(
            Broker.id == broker_id,
            Broker.finance_id == finance_id
        ).first()

        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        # Generate photo URL if exists
        photo_url = None
        if broker.photo_id and broker.photo:
            try:
                photo_url = s3_client.generate_presigned_url(
                    ClientMethod="get_object",
                    Params={
                        "Bucket": S3_BUCKET,
                        "Key": broker.photo.image_url,
                    },
                    ExpiresIn=3600,
                )
            except Exception as e:
                print(f"Error generating presigned URL: {e}")

        # Get all commissions for this broker
        commissions = db.query(BrokerCommission).filter(
            BrokerCommission.broker_id == broker_id,
            BrokerCommission.finance_id == finance_id
        ).order_by(BrokerCommission.created_at.desc()).all()

        # Calculate summary
        total_loans = len(set([c.loan_id for c in commissions]))
        total_commission = sum([c.commission_amount for c in commissions])
        unpaid_commission = sum([
            c.commission_amount
            for c in commissions
            if c.status == CommissionStatus.pending
        ])

        # Build commission list with loan and vehicle details
        commission_list = []
        for commission in commissions:
            # Get loan details
            loan = db.query(Loan).filter(Loan.loan_id == commission.loan_id).first()
            if not loan:
                continue

            # Get customer name and hp_id
            customer = db.query(Customer).filter(Customer.customer_id == loan.customer_id).first()
            customer_name = customer.full_name if customer else "N/A"
            hp_id = customer.hp_id if customer else "N/A"

            # Get vehicle details - just the registration numbers
            vehicle_numbers = []
            if commission.vehicle_ids and isinstance(commission.vehicle_ids, list):
                for vehicle_data in commission.vehicle_ids:
                    if isinstance(vehicle_data, dict):
                        vehicle_numbers.append(vehicle_data.get("registration_no", "N/A"))

            commission_list.append({
                "id": commission.id,
                "loan_id": commission.loan_id,
                "hp_id": hp_id,
                "customer_name": customer_name,
                "vehicle_numbers": vehicle_numbers,
                "commission_amount": commission.commission_amount,
                "status": commission.status.value,
                "paid_date": commission.paid_date,
                "note": commission.note,
                "created_at": commission.created_at
            })

        return {
            "status": 200,
            "broker": {
                "id": broker.id,
                "broker_name": broker.broker_name,
                "mobile_number": broker.mobile_number,
                "photo_url": photo_url
            },
            "summary": {
                "total_loans": total_loans,
                "total_commission": total_commission,
                "unpaid_commission": unpaid_commission
            },
            "commissions": commission_list
        }

    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching broker detail: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch broker detail: {str(e)}")


@router.post("/add-commission")
async def add_commission_to_existing_loan(
    req: dict,
    db: Session = Depends(get_db)
):
    """
    Add broker commission to an existing loan
    Payload:
    {
        "finance_id": int,
        "broker_id": int,
        "loan_id": int,
        "commission_amount": int,
        "commission_paid": bool
    }
    """
    try:
        finance_id = req.get("finance_id")
        broker_id = req.get("broker_id")
        loan_id = req.get("loan_id")
        commission_amount = req.get("commission_amount")
        commission_paid = req.get("commission_paid", False)

        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("BROKER_COMMISSIONS: add-commission request finance_id=%s finance_name=%s", finance_id, finance_name)

        # Validate required fields
        if not all([finance_id, broker_id, loan_id, commission_amount]):
            raise HTTPException(status_code=400, detail="Missing required fields")

        # Check if broker exists
        broker = db.query(Broker).filter(
            Broker.id == broker_id,
            Broker.finance_id == finance_id
        ).first()

        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        # Check if loan exists
        loan = db.query(Loan).filter(Loan.loan_id == loan_id).first()
        if not loan:
            raise HTTPException(status_code=404, detail="Loan not found")

        # Get vehicle details for this loan through customer
        customer = db.query(Customer).filter(Customer.customer_id == loan.customer_id).first()

        vehicle_ids = []
        if customer and customer.vehicles:
            for vehicle in customer.vehicles:
                vehicle_ids.append({
                    "vehicle_id": vehicle.vehicle_id,
                    "registration_no": vehicle.registration_no,
                    "vehicle_model": vehicle.vehicle_model,
                    "vehicle_name": vehicle.vehicle_name
                })

        # Check if commission already exists for this broker and loan
        existing_commission = db.query(BrokerCommission).filter(
            BrokerCommission.broker_id == broker_id,
            BrokerCommission.loan_id == loan_id,
            BrokerCommission.finance_id == finance_id
        ).first()

        if existing_commission:
            raise HTTPException(
                status_code=400,
                detail="Commission already exists for this broker and loan"
            )

        # Create new commission
        from datetime import datetime
        commission = BrokerCommission(
            finance_id=finance_id,
            broker_id=broker_id,
            loan_id=loan_id,
            vehicle_ids=vehicle_ids,
            commission_amount=int(commission_amount),
            status=CommissionStatus.paid if commission_paid else CommissionStatus.pending,
            paid_date=datetime.now() if commission_paid else None,
            note=f"Commission added for existing loan"
        )

        db.add(commission)
        db.commit()

        print(f"✅ Commission added: ₹{commission_amount} for broker {broker.broker_name} on loan {loan_id}")

        return {
            "status": 200,
            "message": f"Commission of ₹{commission_amount} added successfully",
            "commission_id": commission.id
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Error adding commission: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to add commission: {str(e)}")


@router.delete("/delete-broker/{broker_id}")
async def delete_broker(
    broker_id: int,
    finance_id: int,
    db: Session = Depends(get_db)
):

    try:
        # Check if broker exists
        broker = db.query(Broker).filter(
            Broker.id == broker_id,
            Broker.finance_id == finance_id
        ).first()

        if not broker:
            raise HTTPException(status_code=404, detail="Broker not found")

        broker_name = broker.broker_name

        # Step 1: Delete all commissions for this broker
        commissions = db.query(BrokerCommission).filter(
            BrokerCommission.broker_id == broker_id,
            BrokerCommission.finance_id == finance_id
        ).all()

        commissions_count = len(commissions)

        # Delete all commissions
        for commission in commissions:
            db.delete(commission)

        # Step 2: Delete the broker
        db.delete(broker)

        # Commit the transaction
        db.commit()

        print(f"✅ Deleted broker '{broker_name}' (ID: {broker_id}) and {commissions_count} associated commissions")

        return {
            "status": 200,
            "message": f"Broker '{broker_name}' and {commissions_count} associated commissions deleted successfully",
            "deleted_commissions": commissions_count
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        print(f"Error deleting broker: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to delete broker: {str(e)}")
