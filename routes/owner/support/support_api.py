from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session
from database import get_db
from models import SupportTicket
import random
import string

router = APIRouter()

class SupportTicketCreate(BaseModel):
    finance_id: int
    mobile: str
    email: EmailStr
    description: str
    

class SupportTicketResponse(BaseModel):
    success: bool
    message: str
    ticket_id: Optional[str] = None
    data: Optional[dict] = None

def generate_ticket_id():
    """Generate unique ticket ID in format FV-XXXXXXXXXX"""
    # Generate 10 random digits
    numbers = ''.join(random.choices(string.digits, k=10))
    return f"FV-{numbers}"

def ensure_unique_ticket_id(db: Session):
    """Ensure the generated ticket ID is unique"""
    max_attempts = 10
    for _ in range(max_attempts):
        ticket_id = generate_ticket_id()
        existing_ticket = db.query(SupportTicket).filter(
            SupportTicket.ticket_id == ticket_id
        ).first()
        if not existing_ticket:
            return ticket_id

    # If we still can't find a unique ID, add timestamp
    timestamp = str(int(datetime.now().timestamp()))[-6:]
    return f"FV-{timestamp}{random.randint(1000, 9999)}"

@router.post("/create", response_model=SupportTicketResponse)
async def create_support_ticket(
    ticket_data: SupportTicketCreate,
    db: Session = Depends(get_db)
):
    """
    Create a new support ticket
    """
    try:
        # Generate unique ticket ID
        ticket_id = ensure_unique_ticket_id(db)

        # Create new support ticket
        new_ticket = SupportTicket(
            ticket_id=ticket_id,
            finance_id=ticket_data.finance_id,
            mobile=ticket_data.mobile,
            email=ticket_data.email,
            description=ticket_data.description,
            status="open",
            created_at=datetime.now(),
            updated_at=datetime.now()
        )

        db.add(new_ticket)
        db.commit()
        db.refresh(new_ticket)

        return SupportTicketResponse(
            success=True,
            message="Support ticket created successfully",
            ticket_id=ticket_id,
            data={
                "ticket_id": ticket_id,
                "status": "open",
                "created_at": new_ticket.created_at.isoformat(),
                "finance_id": ticket_data.finance_id,
                "mobile": ticket_data.mobile,
                "email": ticket_data.email,
                "description": ticket_data.description
            }
        )

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error creating support ticket: {str(e)}")

@router.get("/tickets/{finance_id}", response_model=SupportTicketResponse)
async def get_support_tickets(
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get all support tickets for a finance ID
    """
    try:
        tickets = db.query(SupportTicket).filter(
            SupportTicket.finance_id == finance_id
        ).order_by(SupportTicket.created_at.desc()).all()

        tickets_data = []
        for ticket in tickets:
            tickets_data.append({
                "id": ticket.id,
                "ticket_id": ticket.ticket_id,
                "finance_id": ticket.finance_id,
                "mobile": ticket.mobile,
                "email": ticket.email,
                "description": ticket.description,
                "status": ticket.status,
                "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
                "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None
            })

        return SupportTicketResponse(
            success=True,
            message=f"Retrieved {len(tickets_data)} support tickets",
            data={"tickets": tickets_data}
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving support tickets: {str(e)}")

@router.get("/ticket/{ticket_id}", response_model=SupportTicketResponse)
async def get_support_ticket_by_id(
    ticket_id: str,
    db: Session = Depends(get_db)
):
    """
    Get a specific support ticket by ticket ID
    """
    try:
        ticket = db.query(SupportTicket).filter(
            SupportTicket.ticket_id == ticket_id
        ).first()

        if not ticket:
            raise HTTPException(status_code=404, detail="Support ticket not found")

        ticket_data = {
            "id": ticket.id,
            "ticket_id": ticket.ticket_id,
            "finance_id": ticket.finance_id,
            "mobile": ticket.mobile,
            "email": ticket.email,
            "description": ticket.description,
            "status": ticket.status,
            "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
            "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None
        }

        return SupportTicketResponse(
            success=True,
            message="Support ticket retrieved successfully",
            ticket_id=ticket_id,
            data=ticket_data
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving support ticket: {str(e)}")