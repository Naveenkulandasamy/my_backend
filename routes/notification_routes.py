from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import and_
from pydantic import BaseModel
from typing import Optional, Dict, Any
from datetime import datetime
import logging

# Import your database session and models
from database import get_db  # Adjust import path as needed
from models import ExpoToken

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])

# Pydantic models for request/response
class ExpoTokenRegister(BaseModel):
    mobile_number: str
    expo_token: str
    role: str  # 'owner' or 'office'
    finance_id: int
    device_id: str
    device_info: Optional[Dict[str, Any]] = None

class TokenStatusUpdate(BaseModel):
    mobile_number: str
    finance_id: int
    device_id: Optional[str] = None
    is_logged_in: bool

class DisableUserNotifications(BaseModel):
    mobile_number: str

class NotificationResponse(BaseModel):
    success: bool
    message: str
    data: Optional[Dict[str, Any]] = None

@router.post("/register-token", response_model=NotificationResponse)
async def register_expo_token(
    token_data: ExpoTokenRegister,
    db: Session = Depends(get_db)
):
    """
    Register or update Expo push token for a user device
    """
    try:
        logger.info(f"Registering token for user: {token_data.mobile_number}, finance: {token_data.finance_id}, device: {token_data.device_id}")

        # Check if device already has a token registered
        existing_device_token = db.query(ExpoToken).filter(
            ExpoToken.device_id == token_data.device_id,
            ExpoToken.finance_id == token_data.finance_id
        ).first()

        if existing_device_token:
            # Update existing device token
            logger.info(f"Updating existing token for device: {token_data.device_id}")
            existing_device_token.expo_token = token_data.expo_token
            existing_device_token.mobile_number = token_data.mobile_number
            existing_device_token.role = token_data.role
            existing_device_token.device_info = token_data.device_info
            existing_device_token.is_logged_in = True
            existing_device_token.is_active = True
            existing_device_token.updated_at = datetime.utcnow()
        else:
            # Remove any existing token with same expo_token (device might have changed)
            existing_token = db.query(ExpoToken).filter(ExpoToken.expo_token == token_data.expo_token).first()
            if existing_token:
                db.delete(existing_token)

            # Create new token
            logger.info(f"Creating new token for user: {token_data.mobile_number}, device: {token_data.device_id}")
            new_token = ExpoToken(
                mobile_number=token_data.mobile_number,
                expo_token=token_data.expo_token,
                role=token_data.role,
                finance_id=token_data.finance_id,
                device_id=token_data.device_id,
                device_info=token_data.device_info,
                is_logged_in=True,
                is_active=True
            )
            db.add(new_token)

        db.commit()
        logger.info(f"✅ Token registered successfully for {token_data.mobile_number}")

        return NotificationResponse(
            success=True,
            message="Token registered successfully",
            data={"token_registered": True}
        )

    except Exception as e:
        logger.error(f"❌ Error registering token: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to register token: {str(e)}"
        )

@router.put("/update-status", response_model=NotificationResponse)
async def update_token_status(
    status_data: TokenStatusUpdate,
    db: Session = Depends(get_db)
):
    """
    Update login status for user tokens (used for logout/login)
    """
    try:
        logger.info(f"Updating token status for user: {status_data.mobile_number}, device: {status_data.device_id}, logged_in: {status_data.is_logged_in}")

        # Build filter based on whether device_id is provided
        filter_conditions = [
            ExpoToken.mobile_number == status_data.mobile_number,
            ExpoToken.finance_id == status_data.finance_id
        ]

        # If device_id is provided, only update that specific device
        if status_data.device_id:
            filter_conditions.append(ExpoToken.device_id == status_data.device_id)
            logger.info(f"Updating specific device: {status_data.device_id}")
        else:
            logger.info(f"Updating all devices for user")

        # Update tokens for this user and finance (and optionally specific device)
        tokens = db.query(ExpoToken).filter(and_(*filter_conditions)).all()

        updated_count = 0
        for token in tokens:
            token.is_logged_in = status_data.is_logged_in
            token.updated_at = datetime.utcnow()
            updated_count += 1

        db.commit()
        logger.info(f"✅ Updated {updated_count} tokens for user {status_data.mobile_number}")

        return NotificationResponse(
            success=True,
            message=f"Updated {updated_count} tokens",
            data={"tokens_updated": updated_count}
        )

    except Exception as e:
        logger.error(f"❌ Error updating token status: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update token status: {str(e)}"
        )

@router.delete("/disable-for-user", response_model=NotificationResponse)
async def disable_notifications_for_user(
    disable_data: DisableUserNotifications,
    db: Session = Depends(get_db)
):
    """
    Delete all notification tokens for a user with specific role
    Used when user turns off notifications completely
    """
    try:
        logger.info(f"✅ DISABLING NOTIFICATIONS for user: {disable_data.mobile_number}")

        # Delete ALL tokens for this mobile number (all roles, all finance companies)
        deleted_count = db.query(ExpoToken).filter(
            ExpoToken.mobile_number == disable_data.mobile_number
        ).delete()

        db.commit()

        logger.info(f"✅ Deleted {deleted_count} tokens for user {disable_data.mobile_number}")

        return NotificationResponse(
            success=True,
            message=f"Disabled notifications for {disable_data.mobile_number}",
            data={"tokens_deleted": deleted_count}
        )

    except Exception as e:
        logger.error(f"❌ Error disabling notifications: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to disable notifications: {str(e)}"
        )

@router.get("/status/{mobile_number}", response_model=NotificationResponse)
async def get_notification_status(
    mobile_number: str,
    db: Session = Depends(get_db)
):
    """
    Check if notifications are enabled for a mobile number
    Returns ON if any active tokens exist, OFF if no tokens found
    """
    try:
        logger.info(f"✅ CHECKING NOTIFICATION STATUS for user: {mobile_number}")

        # Check if any active tokens exist for this mobile number
        active_tokens = db.query(ExpoToken).filter(
            ExpoToken.mobile_number == mobile_number,
            ExpoToken.is_active == True
        ).all()

        is_enabled = len(active_tokens) > 0

        logger.info(f"✅ Found {len(active_tokens)} active tokens for {mobile_number}")
        logger.info(f"✅ Notification status: {'ON' if is_enabled else 'OFF'}")

        return NotificationResponse(
            success=True,
            message=f"Notification status retrieved for {mobile_number}",
            data={
                "is_enabled": is_enabled,
                "total_tokens": len(active_tokens),
                "status": "ON" if is_enabled else "OFF"
            }
        )

    except Exception as e:
        logger.error(f"❌ Error checking notification status: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to check notification status: {str(e)}"
        )

@router.get("/test-tokens", response_model=NotificationResponse)
async def get_test_tokens(
    mobile_number: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """
    Get active tokens for testing (development only)
    """
    try:
        query = db.query(ExpoToken).filter(ExpoToken.is_active == True)

        if mobile_number:
            query = query.filter(ExpoToken.mobile_number == mobile_number)

        tokens = query.all()

        return NotificationResponse(
            success=True,
            message=f"Found {len(tokens)} active tokens",
            data={
                "tokens": [
                    {
                        "mobile_number": token.mobile_number,
                        "role": token.role,
                        "finance_id": token.finance_id,
                        "is_logged_in": token.is_logged_in,
                        "device_info": token.device_info,
                        "created_at": token.created_at.isoformat()
                    }
                    for token in tokens
                ]
            }
        )

    except Exception as e:
        logger.error(f"❌ Error getting test tokens: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get tokens: {str(e)}"
        )

# Function to send notifications when office does punch_in
async def send_punch_notification(finance_id: int, office_name: str, mobile_number: str, db: Session):
    """
    Send notification to all owners when office user punches in
    """
    try:
        logger.info(f"Sending punch notification for finance: {finance_id}, office: {office_name}")

        # Get all active owner tokens for this finance
        owner_tokens = db.query(ExpoToken).filter(
            and_(
                ExpoToken.finance_id == finance_id,
                ExpoToken.role == "owner",
                ExpoToken.is_active == True,
                ExpoToken.is_logged_in == True
            )
        ).all()

        if not owner_tokens:
            logger.info(f"No active owner tokens found for finance: {finance_id}")
            return {"success": False, "message": "No active owner tokens found"}

        # Prepare notification data
        title = f"🏢 Office Activity - {office_name}"
        body = f"{office_name} has started work for the day"

        notification_data = {
            "type": "punch_in",
            "finance_id": finance_id,
            "office_name": office_name,
            "mobile_number": mobile_number,
            "timestamp": datetime.utcnow().isoformat()
        }

        # Here you would integrate with Expo Push API
        # For now, just log the notification
        for token in owner_tokens:
            logger.info(f"📱 Would send notification to {token.mobile_number}: {title}")
            logger.info(f"   Body: {body}")
            logger.info(f"   Token: {token.expo_token[:20]}...")

        return {
            "success": True,
            "message": f"Notifications sent to {len(owner_tokens)} devices",
            "data": {
                "total_devices": len(owner_tokens),
                "title": title,
                "body": body
            }
        }

    except Exception as e:
        logger.error(f"❌ Error sending punch notification: {str(e)}")
        return {"success": False, "message": str(e)}