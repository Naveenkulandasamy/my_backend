"""
Complete Notification System Routes
Handles Expo token registration, notification settings, and push notifications
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_
from datetime import datetime, date
from typing import List, Dict, Any, Optional
import json
import httpx
import logging

from database import get_db
from models import AuthUser, ExpoToken, NotificationSettings  # Import your existing models
from pydantic import BaseModel
from typing import Optional

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])

# Expo Push API Configuration
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"

# =====================================================
# SCHEMAS (since you don't have separate schema files)
# =====================================================

class ExpoTokenCreate(BaseModel):
    expo_token: str
    mobile_number: str
    role: str
    finance_id: int
    device_id: str
    device_info: Optional[Dict[str, Any]] = {}

class ExpoTokenStatusUpdate(BaseModel):
    mobile_number: str
    finance_id: int
    device_id: Optional[str] = None
    is_logged_in: bool

class NotificationSettingsUpdate(BaseModel):
    finance_id: int
    notifications_enabled: Optional[bool] = None
    bill_notifications: Optional[bool] = None
    payment_notifications: Optional[bool] = None

class NotificationResponse(BaseModel):
    status_code: int
    message: str
    data: Optional[Dict[str, Any]] = None

# =====================================================
# TEMPORARY STORAGE (until you run the SQL script)
# =====================================================

# For now, store tokens in memory (replace with DB after running SQL)
token_storage = []
settings_storage = {}

# =====================================================
# TOKEN MANAGEMENT ENDPOINTS
# =====================================================

@router.post("/register-token")
async def register_expo_token(token_data: ExpoTokenCreate, db: Session = Depends(get_db)):
    """Register or update Expo push token for a user device"""
    try:
        logger.info(f"✅ REGISTERING TOKEN for user: {token_data.mobile_number}")
        logger.info(f"   Finance ID: {token_data.finance_id}")
        logger.info(f"   Role: {token_data.role}")
        logger.info(f"   Device ID: {token_data.device_id}")
        logger.info(f"   Token: {token_data.expo_token[:20]}...")

        # Check if device already has a token registered
        existing_device_token = db.query(ExpoToken).filter(
            ExpoToken.device_id == token_data.device_id,
            ExpoToken.finance_id == token_data.finance_id
        ).first()

        if existing_device_token:
            # Update existing device token
            existing_device_token.expo_token = token_data.expo_token
            existing_device_token.mobile_number = token_data.mobile_number
            existing_device_token.role = token_data.role
            existing_device_token.device_info = token_data.device_info
            existing_device_token.is_logged_in = True
            existing_device_token.is_active = True
            logger.info(f"✅ Updated existing token for device: {token_data.device_id}")
        else:
            # Remove any existing token with same expo_token (device might have changed)
            existing_token = db.query(ExpoToken).filter(ExpoToken.expo_token == token_data.expo_token).first()
            if existing_token:
                db.delete(existing_token)

            # Create new token in database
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
            logger.info(f"✅ Created new token for device: {token_data.device_id}")

        db.commit()

        logger.info(f"✅ Token registered successfully in database!")

        return {
            "status_code": 200,
            "message": "Token registered successfully",
            "data": {"token_registered": True}
        }

    except Exception as e:
        logger.error(f"❌ Error registering token: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to register token: {str(e)}")

@router.put("/update-token-status")
async def update_token_status(status_data: ExpoTokenStatusUpdate, db: Session = Depends(get_db)):
    """Update login status for user tokens (used for logout)"""
    try:
        logger.info(f"✅ UPDATING TOKEN STATUS for user: {status_data.mobile_number}")
        logger.info(f"   Finance ID: {status_data.finance_id}")
        logger.info(f"   Device ID: {status_data.device_id}")
        logger.info(f"   Logged In: {status_data.is_logged_in}")

        # Build filter based on whether device_id is provided
        filter_conditions = [
            ExpoToken.mobile_number == status_data.mobile_number,
            ExpoToken.finance_id == status_data.finance_id
        ]

        # If device_id is provided, only update that specific device
        if status_data.device_id:
            filter_conditions.append(ExpoToken.device_id == status_data.device_id)
            logger.info(f"   Updating specific device: {status_data.device_id}")
        else:
            logger.info(f"   Updating all devices for user")

        # Update tokens in database
        updated_count = db.query(ExpoToken).filter(
            *filter_conditions
        ).update({"is_logged_in": status_data.is_logged_in})

        db.commit()

        logger.info(f"✅ Updated {updated_count} tokens in database")

        return {
            "status_code": 200,
            "message": f"Updated {updated_count} tokens",
            "data": {"tokens_updated": updated_count}
        }

    except Exception as e:
        logger.error(f"❌ Error updating token status: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update token status: {str(e)}")

# =====================================================
# NOTIFICATION SETTINGS ENDPOINTS
# =====================================================

@router.get("/settings")
async def get_notification_settings(finance_id: int, db: Session = Depends(get_db)):
    """Get notification settings for a finance"""
    try:
        logger.info(f"✅ GETTING SETTINGS for finance: {finance_id}")

        # Get from database
        settings_record = db.query(NotificationSettings).filter(
            NotificationSettings.finance_id == finance_id
        ).first()

        if settings_record:
            settings = {
                "notifications_enabled": settings_record.notifications_enabled,
                "bill_notifications": settings_record.bill_notifications,
                "payment_notifications": settings_record.payment_notifications
            }
        else:
            # Create default settings if not found
            settings = {
                "notifications_enabled": True,
                "bill_notifications": True,
                "payment_notifications": True
            }

        logger.info(f"✅ Settings: {settings}")

        return {
            "status_code": 200,
            "message": "Settings retrieved successfully",
            "data": settings
        }

    except Exception as e:
        logger.error(f"❌ Error getting settings: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get settings: {str(e)}")

@router.put("/settings")
async def update_notification_settings(settings_data: NotificationSettingsUpdate, db: Session = Depends(get_db)):
    """Update notification settings for a finance"""
    try:
        logger.info(f"✅ UPDATING SETTINGS for finance: {settings_data.finance_id}")

        # Get existing settings from database
        settings_record = db.query(NotificationSettings).filter(
            NotificationSettings.finance_id == settings_data.finance_id
        ).first()

        if settings_record:
            # Update existing record
            if settings_data.notifications_enabled is not None:
                settings_record.notifications_enabled = settings_data.notifications_enabled
            if settings_data.bill_notifications is not None:
                settings_record.bill_notifications = settings_data.bill_notifications
            if settings_data.payment_notifications is not None:
                settings_record.payment_notifications = settings_data.payment_notifications
        else:
            # Create new record
            settings_record = NotificationSettings(
                finance_id=settings_data.finance_id,
                notifications_enabled=settings_data.notifications_enabled if settings_data.notifications_enabled is not None else True,
                bill_notifications=settings_data.bill_notifications if settings_data.bill_notifications is not None else True,
                payment_notifications=settings_data.payment_notifications if settings_data.payment_notifications is not None else True
            )
            db.add(settings_record)

        db.commit()

        logger.info(f"✅ Settings updated in database")

        return {
            "status_code": 200,
            "message": "Settings updated successfully",
            "data": {"settings_updated": True}
        }

    except Exception as e:
        logger.error(f"❌ Error updating settings: {str(e)}")
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update settings: {str(e)}")

# =====================================================
# NOTIFICATION SENDING FUNCTION
# =====================================================

async def send_expo_notifications(messages: List[Dict[str, Any]]) -> List[Dict]:
    """Send notifications via Expo Push API"""
    if not messages:
        return []

    try:
        logger.info(f"📱 SENDING {len(messages)} notifications via Expo API")

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(EXPO_PUSH_URL, json=messages)

            if response.status_code == 200:
                results = response.json()
                logger.info(f"✅ Expo API Response: {response.status_code}")
                return results.get("data", [])
            else:
                logger.error(f"❌ Expo API Error: {response.status_code}, {response.text}")
                return [{"status": "error", "message": response.text} for _ in messages]

    except Exception as e:
        logger.error(f"❌ Error sending notifications: {str(e)}")
        return [{"status": "error", "message": str(e)} for _ in messages]

async def send_bill_notification(
    finance_id: int,
    customer_name: str,
    hp_id: str,
    bill_amount: float,
    penalty_amount: float,
    
) -> Dict[str, Any]:
    """
    Send bill payment notification to all owners of a finance
    """
    try:


        # Only send notifications if bill collector is office role
        # if current_user_role != "office":
        #     logger.info(f"❌ SKIPPING: Only office role triggers notifications")
        #     return {"status": "skipped", "reason": "Only office role triggers notifications"}

        # # Get all active owner tokens for this finance
        # owner_tokens = [
        #     token for token in token_storage
        #     if (token["finance_id"] == finance_id and
        #         token["role"] == "owner" and
        #         token["is_active"] and
        #         token["is_logged_in"])
        # ]

        # logger.info(f"📱 Found {len(owner_tokens)} active owner tokens")
        # for i, token in enumerate(owner_tokens, 1):
        #     logger.info(f"   Token {i}: {token['mobile_number']} - {token['device_info'].get('platform', 'Unknown')}")

        # if not owner_tokens:
        #     logger.info(f"❌ STOPPING: No active owner tokens found")
        #     return {"status": "no_tokens", "message": "No active owner tokens found"}

        # # Check if notifications are enabled for this finance
        # settings = settings_storage.get(finance_id, {"notifications_enabled": True, "bill_notifications": True})

        # logger.info(f"📋 Notification Settings:")
        # logger.info(f"   Notifications Enabled: {settings.get('notifications_enabled', True)}")
        # logger.info(f"   Bill Notifications: {settings.get('bill_notifications', True)}")

        # if not settings.get("notifications_enabled", True) or not settings.get("bill_notifications", True):
        #     logger.info(f"❌ STOPPING: Notifications are disabled")
        #     return {"status": "disabled", "message": "Notifications are disabled"}

        # Prepare notification content
        total_amount = bill_amount + penalty_amount
        title = f"💰{total_amount}-Due Paid"

        body_parts = [
            f"▪️ Customer: {customer_name}",
            f"▪️ HP ID: {hp_id or 'N/A'}",
            f"▪️ Amount: ₹{bill_amount:,.2f}"
        ]

        if penalty_amount > 0:
            body_parts.append(f"▪️ Penalty: ₹{penalty_amount:,.2f}")

            body_parts.extend([
                "━━━━━━━━━━━━━━━━",
                f"💰 Total: ₹{total_amount:,.2f}"
               ])

        body = "\n".join(body_parts)

        expo_messages = []

        #for token in owner_tokens:
        # for token in ["ExponentPushToken[LMFq71GbmrZHO0ck_W-Ya5]"]:
        #     message = {
        #         "to": token["expo_token"],
        #         "title": title,
        #         "body": body,
        #         "sound": "default",
        #         "priority": "high",
        #         "badge": 1,
        #         "data": {
        #             "type": "bill_payment",
        #             "finance_id": finance_id,
        #             "customer_name": customer_name,
        #             "hp_id": hp_id,
        #             "bill_amount": bill_amount,
        #             "penalty_amount": penalty_amount,
        #             "total_amount": total_amount,
        #             "collected_by": collected_by,
        #             "date": date.today().isoformat()
        #         }
        #     }
        #     expo_messages.append(message)

        expo_messages = []
        
        message = {
                "to": "ExponentPushToken[Poo2wkAAg180MyQdq4Yrt1]",
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": {
                    "type": "bill_payment",
                    "finance_id": finance_id,
                    "customer_name": customer_name,
                    "hp_id": hp_id,
                    "bill_amount": bill_amount,
                    "penalty_amount": penalty_amount,
                    "total_amount": total_amount,
                    "date": date.today().isoformat()
                }
            }
        expo_messages.append(message)
        expo_results = await send_expo_notifications(expo_messages)

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")



        return {
            "status": "sent",
            "message": f"Notifications sent to ",
            "details": {
               
                "successful_sends": success_count,
                "customer_name": customer_name,
                "total_amount": total_amount
            }
        }

    except Exception as e:
        logger.error(f"❌ Error in send_bill_notification: {str(e)}")
        return {"status": "error", "message": str(e)}

def notify_bill_added_task(
    finance_id: int,
    customer_name: str,
    hp_id: str,
    bill_amount: float,
    penalty_amount: float,
    collected_by: str,
    db: Session
) -> Dict[str, Any]:
    """
    Simple notification function that sends to all active owner expo tokens
    """
    try:
        logger.info(f"🔔 Sending bill notification for finance {finance_id}")

        # Get all active owner tokens for this finance from database
        active_tokens = db.query(ExpoToken).filter(
            ExpoToken.finance_id == finance_id,
            ExpoToken.role == "owner",
            ExpoToken.is_active == True,
            ExpoToken.is_logged_in == True
        ).all()

        logger.info(f"📱 Found {len(active_tokens)} active owner tokens")

        if not active_tokens:
            logger.info("❌ No active owner tokens found")
            return {"status": "no_tokens", "message": "No active owner tokens found"}

        # Prepare notification content
        total_amount = bill_amount + penalty_amount
        title = f"💰 Payment Collected - Finance {finance_id}"

        body_parts = [
            f"▪️ Customer: {customer_name}",
            f"▪️ HP ID: {hp_id or 'N/A'}",
            f"▪️ Amount: ₹{bill_amount:,.2f}"
        ]

        if penalty_amount > 0:
            body_parts.append(f"▪️ Penalty: ₹{penalty_amount:,.2f}")
            
            body_parts.extend([
            "━━━━━━━━━━━━━━━━",
            f"💰 Total: ₹{total_amount:,.2f}"])
            
        
        
        body = "\n".join(body_parts)

        # Prepare Expo messages
        expo_messages = []
        for token in active_tokens:
            message = {
                "to": token.expo_token,
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": {
                    "type": "bill_payment",
                    "finance_id": finance_id,
                    "customer_name": customer_name,
                    "hp_id": hp_id,
                    "bill_amount": bill_amount,
                    "penalty_amount": penalty_amount,
                    "total_amount": total_amount,
                    "collected_by": collected_by,
                    "date": date.today().isoformat()
                }
            }
            expo_messages.append(message)

        logger.info(f"📱 Sending notifications to {len(expo_messages)} devices")

        # Send notifications using existing function
        import asyncio
        expo_results = asyncio.run(send_expo_notifications(expo_messages))

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")

        logger.info(f"✅ Notifications sent: {success_count}/{len(active_tokens)} successful")

        return {
            "status": "sent",
            "message": f"Notifications sent to {len(active_tokens)} devices",
            "details": {
                "total_devices": len(active_tokens),
                "successful_sends": success_count,
                "customer_name": customer_name,
                "total_amount": total_amount
            }
        }

    except Exception as e:
        logger.error(f"❌ Error in notify_bill_added_task: {str(e)}")
        return {"status": "error", "message": str(e)}

# =====================================================
# UTILITY ENDPOINTS
# =====================================================

@router.get("/test-tokens")
async def get_test_tokens(mobile_number: Optional[str] = None):
    """Get active tokens for testing"""
    try:
        tokens = token_storage
        if mobile_number:
            tokens = [t for t in tokens if t["mobile_number"] == mobile_number]

        return {
            "status_code": 200,
            "message": f"Found {len(tokens)} tokens",
            "data": {
                "tokens": [
                    {
                        "mobile_number": token["mobile_number"],
                        "role": token["role"],
                        "finance_id": token["finance_id"],
                        "is_logged_in": token["is_logged_in"],
                        "device_info": token["device_info"]
                    }
                    for token in tokens
                ]
            }
        }

    except Exception as e:
        logger.error(f"❌ Error getting test tokens: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get tokens: {str(e)}")

@router.get("/test-settings")
async def get_test_settings():
    """Get all settings for testing"""
    try:
        return {
            "status_code": 200,
            "message": f"Found {len(settings_storage)} finance settings",
            "data": {"settings": settings_storage}
        }

    except Exception as e:
        logger.error(f"❌ Error getting test settings: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to get settings: {str(e)}")