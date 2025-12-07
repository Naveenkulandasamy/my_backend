from datetime import datetime, date
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, conint
from sqlalchemy.orm import Session
from database import get_db
from services.amount_in_hand_service import AmountInHandService

router = APIRouter(prefix="/amount_in_hand", tags=["amount_in_hand"])


# --------- Schema ---------
class UpsertLastAIHPayload(BaseModel):
    finance_id: int
    amount_in_hand: int  # set exactly as given
    office: int
    owner: int

class UpsertLastAIHResponse(BaseModel):
    status: int
    data: Dict[str, Any]


# --------- Endpoint ---------
@router.post("/edit", response_model=UpsertLastAIHResponse)
def upsert_last_amount_in_hand(payload: UpsertLastAIHPayload, db: Session = Depends(get_db)):
    """
    Update amount in hand using the new AmountInHandService.set_manual_balance method
    """
    try:
        # Use the enterprise-grade amount in hand service
        result = AmountInHandService.set_manual_balance(
            finance_id=payload.finance_id,
            new_amount=payload.amount_in_hand,
            new_office=payload.office,
            new_owner=payload.owner,
            reason="Manual balance update via /amount_in_hand/edit endpoint",
            db=db
        )

        db.commit()

        return UpsertLastAIHResponse(
            status=200,
            data={
                "finance_id": payload.finance_id,
                "amount_in_hand": payload.amount_in_hand,
                "office": payload.office,
                "owner": payload.owner,
                "adjustment_status": result["status"],
                "message": result["message"],
                "adjustment_details": result.get("adjustment", {})
            },
        )

    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Internal processing error: {exc}")
