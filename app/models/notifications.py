"""
Notification System Models
SQLAlchemy models for notification tables
"""

from sqlalchemy import Column, BigInteger, String, Boolean, DateTime, Text, JSON, Enum, ForeignKey
from sqlalchemy.orm import relationship
from datetime import datetime

from app.database import Base

class ExpoToken(Base):
    """
    Store Expo Push Tokens for each user device
    Supports multiple devices per user and multiple finances per user
    """
    __tablename__ = "expo_tokens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    mobile_number = Column(String(15), nullable=False, comment="User mobile number")
    expo_token = Column(String(500), nullable=False, unique=True, comment="Expo push token from device")
    role = Column(Enum('owner', 'office', 'partner'), nullable=False, comment="User role")
    finance_id = Column(BigInteger, nullable=False, comment="Finance ID user belongs to")
    device_info = Column(JSON, comment="Device information (platform, model, OS version)")
    is_logged_in = Column(Boolean, default=True, comment="Is user currently logged in on this device")
    is_active = Column(Boolean, default=True, comment="Is token still valid/active")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<ExpoToken(mobile={self.mobile_number}, role={self.role}, finance={self.finance_id})>"

class NotificationSettings(Base):
    """
    Notification preferences per finance
    Controls what types of notifications are enabled
    """
    __tablename__ = "notification_settings"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    finance_id = Column(BigInteger, nullable=False, unique=True, comment="Finance ID")
    notifications_enabled = Column(Boolean, default=True, comment="Master notification toggle")
    bill_notifications = Column(Boolean, default=True, comment="Bill payment notifications")
    payment_notifications = Column(Boolean, default=True, comment="Payment reminder notifications")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<NotificationSettings(finance={self.finance_id}, enabled={self.notifications_enabled})>"

class NotificationLog(Base):
    """
    Log all sent notifications for audit and debugging
    Tracks delivery status and response from Expo
    """
    __tablename__ = "notification_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    mobile_number = Column(String(15), nullable=False, comment="Recipient mobile number")
    finance_id = Column(BigInteger, nullable=False, comment="Related finance ID")
    finance_name = Column(String(255), comment="Finance business name")
    expo_token = Column(String(500), nullable=False, comment="Token used to send notification")
    notification_type = Column(Enum('bill_payment', 'payment_reminder', 'system'), nullable=False)
    title = Column(String(255), nullable=False, comment="Notification title")
    body = Column(Text, nullable=False, comment="Notification body/message")
    data = Column(JSON, comment="Additional notification data (customer info, amounts, etc)")
    sent_at = Column(DateTime, default=datetime.utcnow)
    status = Column(Enum('sent', 'failed', 'delivered'), default='sent')
    error_message = Column(Text, comment="Error details if sending failed")
    expo_response = Column(JSON, comment="Response from Expo push service")

    def __repr__(self):
        return f"<NotificationLog(type={self.notification_type}, finance={self.finance_id}, status={self.status})>"

class NotificationReceipt(Base):
    """
    Track notification delivery receipts from Expo
    Used to confirm actual delivery to devices
    """
    __tablename__ = "notification_receipts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    notification_log_id = Column(BigInteger, ForeignKey('notification_logs.id'), nullable=False)
    expo_receipt_id = Column(String(255), comment="Receipt ID from Expo")
    status = Column(Enum('ok', 'error'), nullable=False)
    message = Column(Text, comment="Delivery status message")
    details = Column(JSON, comment="Additional delivery details")
    received_at = Column(DateTime, default=datetime.utcnow)

    # Relationship
    notification_log = relationship("NotificationLog", back_populates="receipts")

    def __repr__(self):
        return f"<NotificationReceipt(log_id={self.notification_log_id}, status={self.status})>"

# Add back reference to NotificationLog
NotificationLog.receipts = relationship("NotificationReceipt", back_populates="notification_log")