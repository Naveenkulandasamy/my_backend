"""
Notification management routes
"""

import logging
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from services.notification_service import NotificationService

log = logging.getLogger(__name__)

router = APIRouter()

class RegisterTokenRequest(BaseModel):
    device_id: str
    expo_token: str
    platform: Optional[str] = None

class NotificationSettingsRequest(BaseModel):
    notifications_enabled: Optional[bool] = None
    bill_notifications: Optional[bool] = None
    payment_notifications: Optional[bool] = None

class NotificationSettingsResponse(BaseModel):
    notifications_enabled: bool
    bill_notifications: bool
    payment_notifications: bool

@router.post("/register-token")
async def register_expo_token(
    req: Request,
    request: RegisterTokenRequest,
    db: Session = Depends(get_db)
):
    """
    Register expo push token for the current user's device
    Only called when user grants notification permission
    """
    phone_no = getattr(req.state, "user", None)
    if not phone_no:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        service = NotificationService(db)
        service.register_device_token(
            phone_no=str(phone_no),
            device_id=request.device_id,
            expo_token=request.expo_token,
            platform=request.platform
        )

        return {"success": True, "message": "Device token registered successfully"}

    except Exception as e:
        log.error(f"Error registering expo token: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register device token"
        )

@router.post("/logout-device")
async def logout_device(
    req: Request,
    device_id: str,
    db: Session = Depends(get_db)
):
    """
    Mark device as logged out (notifications will stop for this device)
    """
    phone_no = getattr(req.state, "user", None)
    if not phone_no:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        service = NotificationService(db)
        service.logout_device(device_id)

        return {"success": True, "message": "Device logged out successfully"}

    except Exception as e:
        log.error(f"Error logging out device: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to logout device"
        )

@router.get("/settings", response_model=NotificationSettingsResponse)
async def get_notification_settings(
    req: Request,
    db: Session = Depends(get_db)
):
    """
    Get notification settings for current user
    """
    phone_no = getattr(req.state, "user", None)
    if not phone_no:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        service = NotificationService(db)
        settings = service.get_notification_settings(str(phone_no))

        return NotificationSettingsResponse(**settings)

    except Exception as e:
        log.error(f"Error fetching notification settings: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch notification settings"
        )

@router.put("/settings")
async def update_notification_settings(
    req: Request,
    request: NotificationSettingsRequest,
    db: Session = Depends(get_db)
):
    """
    Update notification settings for current user
    """
    phone_no = getattr(req.state, "user", None)
    if not phone_no:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        service = NotificationService(db)
        service.update_notification_settings(
            phone_no=str(phone_no),
            notifications_enabled=request.notifications_enabled,
            bill_notifications=request.bill_notifications,
            payment_notifications=request.payment_notifications
        )

        return {"success": True, "message": "Notification settings updated successfully"}

    except Exception as e:
        log.error(f"Error updating notification settings: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update notification settings"
        )

@router.get("/history")
async def get_notification_history(
    req: Request,
    limit: int = 50,
    db: Session = Depends(get_db)
):
    """
    Get notification history for current user
    """
    phone_no = getattr(req.state, "user", None)
    if not phone_no:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        from models import NotificationLog

        notifications = db.query(NotificationLog).filter(
            NotificationLog.phone_no == str(phone_no)
        ).order_by(NotificationLog.created_at.desc()).limit(limit).all()

        return [{
            "id": notif.id,
            "title": notif.title,
            "body": notif.body,
            "status": notif.status,
            "template_key": notif.template_key,
            "sent_at": notif.sent_at,
            "created_at": notif.created_at,
            "error_message": notif.error_message
        } for notif in notifications]

    except Exception as e:
        log.error(f"Error fetching notification history: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch notification history"
        )