"""
Broker Routes - Add and View Brokers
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
from datetime import datetime

from database import get_db
from models import Broker, Attachment, Finance

router = APIRouter(prefix="/brokers", tags=["Brokers"])
logger = logging.getLogger("routes.owner.brokers")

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

class AddBrokerRequest(BaseModel):
    finance_id: int
    broker_name: str = Field(..., min_length=1, max_length=120)
    mobile_number: str = Field(..., min_length=10, max_length=15)
    photo_id: Optional[int] = None


class BrokerItem(BaseModel):
    id: int
    broker_name: str
    mobile_number: str
    photo_url: Optional[str] = None
    created_at: datetime


class ViewBrokersResponse(BaseModel):
    status: int = 200
    items: List[BrokerItem]


# ==================== Routes ====================

@router.post("/add")
async def add_broker(req: AddBrokerRequest, db: Session = Depends(get_db)):

    try:
        finance = db.query(Finance).filter(Finance.finance_id == req.finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("BROKERS: add request finance_id=%s finance_name=%s", req.finance_id, finance_name)

        # Create broker
        broker = Broker(
            finance_id=req.finance_id,
            broker_name=req.broker_name.strip(),
            mobile_number=req.mobile_number.strip(),
            photo_id=req.photo_id,
        )

        db.add(broker)
        db.commit()
        db.refresh(broker)

        return {
            "status": 200,
            "message": "Broker added successfully",
            "broker_id": broker.id,
        }

    except Exception as e:
        print("error is",e)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to add broker: {str(e)}")


@router.get("/view")
async def view_brokers(finance_id: int, db: Session = Depends(get_db)):
    """
    View all brokers for a finance
    """
    try:
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        finance_name = finance.name if finance and finance.name else "Unknown"
        logger.info("BROKERS: view request finance_id=%s finance_name=%s", finance_id, finance_name)

        # Query brokers
        brokers = (
            db.query(Broker)
            .filter(Broker.finance_id == finance_id)
            .order_by(Broker.created_at.desc())
            .all()
        )

        # Build response
        items = []
        for broker in brokers:
            photo_url = None
            if broker.photo_id and broker.photo:
                # Generate presigned URL for photo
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
                    print(f"Error generating presigned URL for broker photo: {e}")
                    photo_url = None

            items.append(
                BrokerItem(
                    id=broker.id,
                    broker_name=broker.broker_name,
                    mobile_number=broker.mobile_number,
                    photo_url=photo_url,
                    created_at=broker.created_at,
                )
            )

        response=ViewBrokersResponse(items=items)
        print("response is",response)

        return ViewBrokersResponse(items=items)

    except Exception as e:
        print("error is",e)
        raise HTTPException(status_code=500, detail=f"Failed to fetch brokers: {str(e)}")
