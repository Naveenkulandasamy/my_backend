"""
Notification System Routes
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

from app.database import get_db
from app.models.notifications import ExpoToken, NotificationSettings, NotificationLog, NotificationReceipt
from app.models.finance import Finance
from app.models.customer import Customer
from app.schemas.notifications import (
    ExpoTokenCreate, ExpoTokenStatusUpdate, NotificationSettingsUpdate,
    NotificationResponse, BillNotificationData
)
from app.core.security import get_current_user

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])

# Expo Push API Configuration
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
EXPO_RECEIPT_URL = "https://exp.host/--/api/v2/push/getReceipts"

# =====================================================
# TOKEN MANAGEMENT ENDPOINTS
# =====================================================

@router.post("/register-token", response_model=NotificationResponse)
async def register_expo_token(
    token_data: ExpoTokenCreate,
    db: Session = Depends(get_db)
):
    """
    Register or update Expo push token for a user device
    """
    try:
        logger.info(f"Registering token for user: {token_data.mobile_number}, finance: {token_data.finance_id}")

        # Check if token already exists
        existing_token = db.query(ExpoToken).filter(
            ExpoToken.expo_token == token_data.expo_token
        ).first()

        if existing_token:
            # Update existing token
            logger.info(f"Updating existing token: {token_data.expo_token[:20]}...")
            existing_token.mobile_number = token_data.mobile_number
            existing_token.finance_id = token_data.finance_id
            existing_token.role = token_data.role
            existing_token.device_info = token_data.device_info
            existing_token.is_logged_in = True
            existing_token.is_active = True
            existing_token.updated_at = datetime.utcnow()
        else:
            # Create new token
            logger.info(f"Creating new token for user: {token_data.mobile_number}")
            new_token = ExpoToken(
                mobile_number=token_data.mobile_number,
                expo_token=token_data.expo_token,
                role=token_data.role,
                finance_id=token_data.finance_id,
                device_info=token_data.device_info,
                is_logged_in=True,
                is_active=True
            )
            db.add(new_token)

        db.commit()
        logger.info(f"✅ Token registered successfully for {token_data.mobile_number}")
        return NotificationResponse(
            status_code=200,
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

@router.put("/update-token-status", response_model=NotificationResponse)
async def update_token_status(
    status_data: ExpoTokenStatusUpdate,
    db: Session = Depends(get_db)
):
    """
    Update login status for user tokens (used for logout)
    """
    try:
        logger.info(f"Updating token status for user: {status_data.mobile_number}, logged_in: {status_data.is_logged_in}")

        # Update all tokens for this user and finance
        tokens = db.query(ExpoToken).filter(
            and_(
                ExpoToken.mobile_number == status_data.mobile_number,
                ExpoToken.finance_id == status_data.finance_id
            )
        ).all()

        updated_count = 0
        for token in tokens:
            token.is_logged_in = status_data.is_logged_in
            token.updated_at = datetime.utcnow()
            updated_count += 1

        db.commit()
        logger.info(f"✅ Updated {updated_count} tokens for user {status_data.mobile_number}")
        return NotificationResponse(
            status_code=200,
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

# =====================================================
# NOTIFICATION SETTINGS ENDPOINTS
# =====================================================

@router.get("/settings", response_model=NotificationResponse)
async def get_notification_settings(
    finance_id: int,
    db: Session = Depends(get_db)
):
    """
    Get notification settings for a finance
    """
    try:
        settings = db.query(NotificationSettings).filter(
            NotificationSettings.finance_id == finance_id
        ).first()

        if not settings:
            # Create default settings
            logger.info(f"Creating default notification settings for finance: {finance_id}")
            settings = NotificationSettings(
                finance_id=finance_id,
                notifications_enabled=True,
                bill_notifications=True,
                payment_notifications=True
            )
            db.add(settings)
            db.commit()

        return NotificationResponse(
            status_code=200,
            message="Settings retrieved successfully",
            data={
                "notifications_enabled": settings.notifications_enabled,
                "bill_notifications": settings.bill_notifications,
                "payment_notifications": settings.payment_notifications
            }
        )

    except Exception as e:
        logger.error(f"❌ Error getting notification settings: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get settings: {str(e)}"
        )

@router.put("/settings", response_model=NotificationResponse)
async def update_notification_settings(
    settings_data: NotificationSettingsUpdate,
    db: Session = Depends(get_db)
):
    """
    Update notification settings for a finance
    """
    try:
        logger.info(f"Updating notification settings for finance: {settings_data.finance_id}")

        settings = db.query(NotificationSettings).filter(
            NotificationSettings.finance_id == settings_data.finance_id
        ).first()

        if not settings:
            settings = NotificationSettings(finance_id=settings_data.finance_id)
            db.add(settings)

        # Update settings
        if settings_data.notifications_enabled is not None:
            settings.notifications_enabled = settings_data.notifications_enabled
        if settings_data.bill_notifications is not None:
            settings.bill_notifications = settings_data.bill_notifications
        if settings_data.payment_notifications is not None:
            settings.payment_notifications = settings_data.payment_notifications

        settings.updated_at = datetime.utcnow()
        db.commit()

        logger.info(f"✅ Settings updated for finance: {settings_data.finance_id}")
        return NotificationResponse(
            status_code=200,
            message="Settings updated successfully",
            data={"settings_updated": True}
        )

    except Exception as e:
        logger.error(f"❌ Error updating settings: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update settings: {str(e)}"
        )

# =====================================================
# NOTIFICATION SENDING FUNCTIONS
# =====================================================

async def send_expo_notifications(messages: List[Dict[str, Any]]) -> List[Dict]:
    """
    Send notifications via Expo Push API
    """
    if not messages:
        return []

    try:
        logger.info(f"📱 Sending {len(messages)} notifications via Expo API")

        # Split into chunks of 100 (Expo API limit)
        chunk_size = 100
        results = []

        for i in range(0, len(messages), chunk_size):
            chunk = messages[i:i + chunk_size]

            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(EXPO_PUSH_URL, json=chunk)

                if response.status_code == 200:
                    chunk_results = response.json()
                    results.extend(chunk_results.get("data", []))
                    logger.info(f"✅ Sent chunk {i//chunk_size + 1}, status: {response.status_code}")
                else:
                    logger.error(f"❌ Expo API error: {response.status_code}, {response.text}")
                    # Add error results for this chunk
                    for _ in chunk:
                        results.append({"status": "error", "message": response.text})

        return results

    except Exception as e:
        logger.error(f"❌ Error sending notifications: {str(e)}")
        return [{"status": "error", "message": str(e)} for _ in messages]

async def send_bill_notification(
    finance_id: int,
    customer_id: int,
    bill_amount: float,
    penalty_amount: float,
    collected_by: str,
    current_user_role: str,
    db: Session
) -> Dict[str, Any]:
    """
    Send bill payment notification to all owners of a finance
    Only sends if:
    1. Bill is for today's date
    2. Collected by office role
    3. Owner has notifications enabled
    4. Owner is logged in
    """
    try:
        logger.info(f"🔔 Preparing bill notification for finance: {finance_id}")

        # Only send notifications if bill collector is office role
        if current_user_role != "office":
            logger.info(f"❌ Skipping notification - collector role is {current_user_role}, not office")
            return {"status": "skipped", "reason": "Only office role triggers notifications"}

        # Get finance details
        finance = db.query(Finance).filter(Finance.id == finance_id).first()
        if not finance:
            logger.error(f"❌ Finance not found: {finance_id}")
            return {"status": "error", "message": "Finance not found"}

        # Get customer details
        customer = db.query(Customer).filter(Customer.id == customer_id).first()
        if not customer:
            logger.error(f"❌ Customer not found: {customer_id}")
            return {"status": "error", "message": "Customer not found"}

        # Get all active owner tokens for this finance
        tokens = db.query(ExpoToken).filter(
            and_(
                ExpoToken.finance_id == finance_id,
                ExpoToken.role == "owner",
                ExpoToken.is_active == True,
                ExpoToken.is_logged_in == True
            )
        ).all()

        if not tokens:
            logger.info(f"❌ No active owner tokens found for finance: {finance_id}")
            return {"status": "no_tokens", "message": "No active owner tokens found"}

        # Check if notifications are enabled for this finance
        settings = db.query(NotificationSettings).filter(
            NotificationSettings.finance_id == finance_id
        ).first()

        if not settings or not settings.notifications_enabled or not settings.bill_notifications:
            logger.info(f"❌ Bill notifications disabled for finance: {finance_id}")
            return {"status": "disabled", "message": "Bill notifications are disabled"}

        # Prepare notification content
        total_amount = bill_amount + penalty_amount
        title = f"💰 Payment Collected - {finance.name}"

        # Create detailed message with attractive formatting
        body_parts = [
            f"▪️ Customer: {customer.name}",
            f"▪️ HP ID: {customer.hp_id or 'N/A'}",
            f"▪️ Amount: ₹{bill_amount:,.2f}"
        ]

        if penalty_amount > 0:
            body_parts.append(f"▪️ Penalty: ₹{penalty_amount:,.2f}")

        body_parts.extend([
            "━━━━━━━━━━━━━━━━",
            f"💰 Total: ₹{total_amount:,.2f}",
            f"📅 {date.today().strftime('%d/%m/%Y')} | {collected_by}"
        ])

        body = "\n".join(body_parts)

        # Prepare notification data
        notification_data = {
            "type": "bill_payment",
            "finance_id": finance_id,
            "finance_name": finance.name,
            "customer_id": customer_id,
            "customer_name": customer.name,
            "hp_id": customer.hp_id,
            "bill_amount": bill_amount,
            "penalty_amount": penalty_amount,
            "total_amount": total_amount,
            "collected_by": collected_by,
            "date": date.today().isoformat(),
            "timestamp": datetime.utcnow().isoformat()
        }

        # Prepare Expo messages
        expo_messages = []
        for token in tokens:
            message = {
                "to": token.expo_token,
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": notification_data
            }
            expo_messages.append(message)

        logger.info(f"📱 Sending notifications to {len(expo_messages)} devices")
        logger.info(f"📝 Notification content:")
        logger.info(f"   Title: {title}")
        logger.info(f"   Body: {body}")
        logger.info(f"   Recipients: {[token.mobile_number for token in tokens]}")

        # Send notifications
        expo_results = await send_expo_notifications(expo_messages)

        # Log all notifications
        logs_created = 0
        for i, token in enumerate(tokens):
            expo_result = expo_results[i] if i < len(expo_results) else {"status": "unknown"}

            log = NotificationLog(
                mobile_number=token.mobile_number,
                finance_id=finance_id,
                finance_name=finance.name,
                expo_token=token.expo_token,
                notification_type="bill_payment",
                title=title,
                body=body,
                data=notification_data,
                status="sent" if expo_result.get("status") == "ok" else "failed",
                error_message=expo_result.get("message") if expo_result.get("status") != "ok" else None,
                expo_response=expo_result
            )
            db.add(log)
            logs_created += 1

        db.commit()

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")
        logger.info(f"✅ Notifications sent successfully to {success_count}/{len(tokens)} devices")

        return {
            "status": "sent",
            "message": f"Notifications sent to {len(tokens)} devices",
            "details": {
                "total_devices": len(tokens),
                "successful_sends": success_count,
                "finance_name": finance.name,
                "customer_name": customer.name,
                "total_amount": total_amount
            }
        }

    except Exception as e:
        logger.error(f"❌ Error in send_bill_notification: {str(e)}")
        return {"status": "error", "message": str(e)}

# =====================================================
# UTILITY ENDPOINTS
# =====================================================

@router.get("/logs", response_model=NotificationResponse)
async def get_notification_logs(
    finance_id: Optional[int] = None,
    limit: int = 50,
    db: Session = Depends(get_db)
):
    """
    Get recent notification logs for debugging
    """
    try:
        query = db.query(NotificationLog)

        if finance_id:
            query = query.filter(NotificationLog.finance_id == finance_id)

        logs = query.order_by(NotificationLog.sent_at.desc()).limit(limit).all()

        return NotificationResponse(
            status_code=200,
            message=f"Retrieved {len(logs)} notification logs",
            data={
                "logs": [
                    {
                        "id": log.id,
                        "mobile_number": log.mobile_number,
                        "finance_name": log.finance_name,
                        "type": log.notification_type,
                        "title": log.title,
                        "status": log.status,
                        "sent_at": log.sent_at.isoformat(),
                        "error_message": log.error_message
                    }
                    for log in logs
                ]
            }
        )

    except Exception as e:
        logger.error(f"❌ Error getting logs: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get logs: {str(e)}"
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
            status_code=200,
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