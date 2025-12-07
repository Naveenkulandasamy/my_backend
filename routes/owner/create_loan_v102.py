"""
Create Loan API v1.0.2 - With Broker Commission Support
This version adds broker_id and commission_amount fields to the loan creation payload
"""

from fastapi import APIRouter, Depends, HTTPException, Request, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import Optional
from datetime import datetime
from database import get_db
from models import BrokerCommission, CommissionStatus, Broker
import sys
sys.path.append('..')
from routes.owner.create_loan import router as create_loan_router, WizardPayload

router = APIRouter(prefix="/create_loan/v1.0.2", tags=["Loans v1.0.2"])


class WizardPayloadV102(WizardPayload):
    """Extended payload with broker information"""
    broker_id: Optional[int] = None
    broker_commission: Optional[int] = None  # Commission amount
    commission_paid: Optional[bool] = False  # Whether commission is already paid


@router.post("/create", status_code=201)
async def create_loan_with_broker(
    payload: WizardPayloadV102,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):

    try:
        # Import the original create_loan function
        from routes.owner.create_loan import create_loan

        # Create the loan using the original function (convert payload back to base type)
        base_payload = WizardPayload(**payload.dict(exclude={'broker_id', 'broker_commission', 'commission_paid'}))

        # Call original create_loan function
        loan_response = await create_loan(base_payload, request=request, background_tasks=background_tasks, db=db)

        # If broker information is provided, create commission record
        if payload.broker_id and payload.broker_commission and payload.broker_commission > 0:
            # Verify broker exists
            broker = db.query(Broker).filter(
                Broker.id == payload.broker_id,
                Broker.finance_id == payload.finance_id
            ).first()

            if not broker:
                # Don't fail the loan creation, just log warning
                print(f"⚠️ Broker ID {payload.broker_id} not found for finance {payload.finance_id}")
            else:
                # Get the created loan ID from response
                loan_id = loan_response.get("loan_id")

                if loan_id:
                    # Extract vehicle IDs from the payload and convert Decimals to int
                    from decimal import Decimal

                    def convert_decimals(obj):
                        """Convert Decimal objects to int for JSON serialization"""
                        if isinstance(obj, dict):
                            return {k: convert_decimals(v) for k, v in obj.items()}
                        elif isinstance(obj, list):
                            return [convert_decimals(item) for item in obj]
                        elif isinstance(obj, Decimal):
                            return int(obj)
                        return obj

                    vehicle_data = [v.dict() for v in payload.vehicles]
                    vehicle_ids = convert_decimals(vehicle_data)  # Convert Decimals to int

                    print("vehicle ids sre",vehicle_ids)

                    # Create broker commission record
                    commission = BrokerCommission(
                        finance_id=payload.finance_id,
                        broker_id=payload.broker_id,
                        loan_id=loan_id,
                        vehicle_ids=vehicle_ids,  # JSON array of vehicle data
                        commission_amount=int(payload.broker_commission),  # Ensure it's int
                        status=CommissionStatus.paid if payload.commission_paid else CommissionStatus.pending,
                        paid_date=datetime.now() if payload.commission_paid else None,
                        note=f"Commission for loan {payload.hp_id}"
                    )

                    db.add(commission)
                    db.commit()

                    print(f"✅ Broker commission created: {payload.broker_commission} for broker {broker.broker_name}")

                    # Add broker info to response
                    loan_response["broker_commission_created"] = True
                    loan_response["broker_name"] = broker.broker_name

        return loan_response

    except Exception as e:
        db.rollback()
        print(f"❌ Error creating loan with broker: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to create loan: {str(e)}")


@router.get("/next_hp_id")
async def get_next_hp_id_v102(finance_id: int, db: Session = Depends(get_db)):
    """
    Get next HP ID and broker list (v1.0.2)

    This endpoint extends the original next_hp_id endpoint to also return broker list.
    """
    try:
        # Import the original next_hp function
        from routes.owner.create_loan import next_hp

        # Get next HP ID using original function
        hp_response = await next_hp(finance_id=finance_id, db=db)

        # Get brokers list for this finance
        brokers = db.query(Broker).filter(
            Broker.finance_id == finance_id
        ).order_by(Broker.broker_name).all()

        # Add brokers to response
        broker_list = [
            {
                "id": broker.id,
                "broker_name": broker.broker_name,
                "mobile_number": broker.mobile_number
            }
            for broker in brokers
        ]

        hp_response["brokers"] = broker_list

        return hp_response

    except Exception as e:
        print("error is",e)
        raise HTTPException(status_code=500, detail=f"Failed to get next HP ID: {str(e)}")
