"""
Notification Service for Push Notifications
Handles Expo push notifications with proper token management
"""

import logging
from datetime import datetime, date
from typing import Dict, List, Optional
from sqlalchemy.orm import Session
from dataclasses import dataclass

from database import get_db
from models import (
    DevicePush, NotificationSettings, NotificationTemplate,
    NotificationLog, AuthUser, Finance
)
from utils.push import send_expo_push

log = logging.getLogger(__name__)

@dataclass
class PushMessage:
    to: str
    title: str
    body: str
    sound: str = "default"
    priority: str = "high"
    channel_id: str = "default"
    data: Dict = None
    display_in_foreground: bool = True

class NotificationService:
    def __init__(self, db: Session):
        self.db = db

    def get_owner_devices_for_finance(self, finance_id: int) -> List[Dict]:
        """Get all active logged-in devices for owners of a specific finance"""
        # First get all owner phone numbers for this finance
        auth_users = self.db.query(AuthUser).filter(
            AuthUser.owner_ids.contains([finance_id])
        ).all()

        owner_phones = [user.phone_no for user in auth_users]

        if not owner_phones:
            return []

        # Get active devices for these phone numbers
        devices = self.db.query(DevicePush).filter(
            DevicePush.phone_no.in_(owner_phones),
            DevicePush.active == True,
            DevicePush.logged_in == True,
            DevicePush.expo_token.isnot(None)
        ).all()

        result = []
        for device in devices:
            # Check if notifications are enabled for this phone number
            settings = self.db.query(NotificationSettings).filter(
                NotificationSettings.phone_no == device.phone_no
            ).first()

            if settings and not settings.notifications_enabled:
                continue

            if settings and not settings.bill_notifications:
                continue

            result.append({
                "token": device.expo_token,
                "phone_no": device.phone_no,
                "device_id": device.device_id
            })

        return result

    def get_notification_template(self, template_key: str) -> Optional[NotificationTemplate]:
        """Get notification template by key"""
        return self.db.query(NotificationTemplate).filter(
            NotificationTemplate.template_key == template_key,
            NotificationTemplate.is_active == True
        ).first()

    def send_owner_bill_notification(self, finance_id: int, office_name: str, bill_amount: float, bill_date: date):
        """Send notification to all owners when office adds a bill for today"""

        # Only send if bill_date is today
        if bill_date != date.today():
            log.info(f"Skipping notification - bill date {bill_date} is not today")
            return

        template = self.get_notification_template("office_bill_added")
        if not template:
            log.warning("No template found for office_bill_added")
            return

        devices = self.get_owner_devices_for_finance(finance_id)
        if not devices:
            log.info(f"No active owner devices found for finance {finance_id}")
            return

        # Prepare batch data
        batch = []
        for device in devices:
            batch.append({
                "token": device["token"],
                "phone_no": device["phone_no"],
                "office_name": office_name,
                "amount": bill_amount
            })

        # Send batch
        self._send_batch("office_bill_added", template, batch, finance_id)

    def _send_batch(self, tpl_key: str, tpl: NotificationTemplate, batch: List[Dict], finance_id: int):
        """Internal method to send batch notifications"""
        messages = []

        for r in batch:
            token = r.get("token")
            phone_no = r.get("phone_no")
            office_name = r.get("office_name", "Office")
            amount = r.get("amount", 0)

            if not token or not phone_no:
                continue

            title = tpl.title.format(office_name=office_name)
            body = tpl.body.format(office_name=office_name, amount=amount)

            messages.append(PushMessage(
                to=token,
                title=title,
                body=body,
                sound="default",
                priority=tpl.priority,
                channel_id=tpl.channel_id,
                data={"template": tpl_key},
                display_in_foreground=True,
            ))

            # Log the notification
            log_entry = NotificationLog(
                phone_no=phone_no,
                finance_id=finance_id,
                expo_token=token,
                template_key=tpl_key,
                title=title,
                body=body,
                status="pending"
            )
            self.db.add(log_entry)

        if not messages:
            log.warning(f"Skipping empty batch for '{tpl_key}'")
            return

        # Send notifications using Expo push service
        try:
            # Convert PushMessage objects to dict format for Expo API
            expo_messages = []
            for message in messages:
                expo_message = {
                    "to": message.to,
                    "title": message.title,
                    "body": message.body,
                    "sound": message.sound,
                    "priority": message.priority,
                    "channelId": message.channel_id,
                    "data": message.data or {}
                }
                expo_messages.append(expo_message)

            # Send notifications through Expo service
            ok_count, bad_tokens = send_expo_push(expo_messages)

            log.info(f"Expo push results: {ok_count} sent successfully, {len(bad_tokens)} failed")

            # Update notification logs based on results
            sent_tokens = set()
            failed_token_map = {token: error for token, error in bad_tokens}

            for message in messages:
                token = message.to
                log_entry = self.db.query(NotificationLog).filter(
                    NotificationLog.expo_token == token,
                    NotificationLog.status == "pending"
                ).order_by(NotificationLog.created_at.desc()).first()

                if log_entry:
                    if token in failed_token_map:
                        log_entry.status = "failed"
                        log_entry.error_message = failed_token_map[token]
                        log.warning(f"Failed to send notification to {token}: {failed_token_map[token]}")

                        # Deactivate device if token is invalid
                        if "DeviceNotRegistered" in failed_token_map[token] or "InvalidCredentials" in failed_token_map[token]:
                            device = self.db.query(DevicePush).filter(
                                DevicePush.expo_token == token
                            ).first()
                            if device:
                                device.active = False
                                device.expo_token = None
                                log.info(f"Deactivated invalid device token: {token}")
                    else:
                        log_entry.status = "sent"
                        log_entry.sent_at = datetime.now()
                        sent_tokens.add(token)

            self.db.commit()
            log.info(f"Successfully processed {len(messages)} notifications: {len(sent_tokens)} sent, {len(failed_token_map)} failed")

        except Exception as e:
            log.error(f"Failed to send batch notifications: {e}")
            # Mark all as failed
            for message in messages:
                log_entry = self.db.query(NotificationLog).filter(
                    NotificationLog.expo_token == message.to,
                    NotificationLog.status == "pending"
                ).order_by(NotificationLog.created_at.desc()).first()

                if log_entry:
                    log_entry.status = "failed"
                    log_entry.error_message = str(e)

            self.db.commit()

    def register_device_token(self, phone_no: str, device_id: str, expo_token: str, platform: str = None):
        """Register or update device expo token"""
        device = self.db.query(DevicePush).filter(
            DevicePush.device_id == device_id
        ).first()

        if device:
            device.expo_token = expo_token
            device.phone_no = phone_no
            device.platform = platform
            device.active = True
            device.logged_in = True
            device.last_seen_at = datetime.now()
        else:
            device = DevicePush(
                phone_no=phone_no,
                device_id=device_id,
                expo_token=expo_token,
                platform=platform,
                active=True,
                logged_in=True,
                last_seen_at=datetime.now()
            )
            self.db.add(device)

        self.db.commit()
        log.info(f"Registered device token for {phone_no}")

    def logout_device(self, device_id: str):
        """Mark device as logged out (don't delete, just set logged_in=False)"""
        device = self.db.query(DevicePush).filter(
            DevicePush.device_id == device_id
        ).first()

        if device:
            device.logged_in = False
            device.last_seen_at = datetime.now()
            self.db.commit()
            log.info(f"Marked device {device_id} as logged out")

    def update_notification_settings(self, phone_no: str, notifications_enabled: bool = None,
                                   bill_notifications: bool = None, payment_notifications: bool = None):
        """Update notification settings for a user"""
        settings = self.db.query(NotificationSettings).filter(
            NotificationSettings.phone_no == phone_no
        ).first()

        if not settings:
            settings = NotificationSettings(
                phone_no=phone_no,
                notifications_enabled=notifications_enabled if notifications_enabled is not None else True,
                bill_notifications=bill_notifications if bill_notifications is not None else True,
                payment_notifications=payment_notifications if payment_notifications is not None else True
            )
            self.db.add(settings)
        else:
            if notifications_enabled is not None:
                settings.notifications_enabled = notifications_enabled
            if bill_notifications is not None:
                settings.bill_notifications = bill_notifications
            if payment_notifications is not None:
                settings.payment_notifications = payment_notifications
            settings.updated_at = datetime.now()

        self.db.commit()
        log.info(f"Updated notification settings for {phone_no}")

    def get_notification_settings(self, phone_no: str) -> Dict:
        """Get notification settings for a user"""
        settings = self.db.query(NotificationSettings).filter(
            NotificationSettings.phone_no == phone_no
        ).first()

        if not settings:
            # Create default settings
            settings = NotificationSettings(
                phone_no=phone_no,
                notifications_enabled=True,
                bill_notifications=True,
                payment_notifications=True
            )
            self.db.add(settings)
            self.db.commit()

        return {
            "notifications_enabled": settings.notifications_enabled,
            "bill_notifications": settings.bill_notifications,
            "payment_notifications": settings.payment_notifications
        }

def get_notification_service() -> NotificationService:
    """Get notification service instance"""
    db = next(get_db())
    return NotificationService(db)