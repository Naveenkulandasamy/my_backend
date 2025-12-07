"""
Notification System Schemas
Pydantic models for request/response validation
"""

from pydantic import BaseModel, Field
from typing import Optional, Dict, Any, List
from datetime import datetime
from enum import Enum

class UserRole(str, Enum):
    """User role enumeration"""
    owner = "owner"
    office = "office"
    partner = "partner"

class NotificationType(str, Enum):
    """Notification type enumeration"""
    bill_payment = "bill_payment"
    payment_reminder = "payment_reminder"
    system = "system"

class NotificationStatus(str, Enum):
    """Notification status enumeration"""
    sent = "sent"
    failed = "failed"
    delivered = "delivered"

# =====================================================
# REQUEST SCHEMAS
# =====================================================

class ExpoTokenCreate(BaseModel):
    """Schema for registering new Expo token"""
    expo_token: str = Field(..., description="Expo push token from device")
    mobile_number: str = Field(..., min_length=10, max_length=15, description="User mobile number")
    role: UserRole = Field(..., description="User role")
    finance_id: int = Field(..., gt=0, description="Finance ID")
    device_info: Optional[Dict[str, Any]] = Field(
        default={},
        description="Device information (platform, model, OS version)"
    )

    class Config:
        schema_extra = {
            "example": {
                "expo_token": "ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]",
                "mobile_number": "9876543210",
                "role": "owner",
                "finance_id": 123,
                "device_info": {
                    "platform": "ios",
                    "model": "iPhone 14",
                    "os_version": "16.0"
                }
            }
        }

class ExpoTokenStatusUpdate(BaseModel):
    """Schema for updating token login status"""
    mobile_number: str = Field(..., min_length=10, max_length=15)
    finance_id: int = Field(..., gt=0)
    is_logged_in: bool = Field(..., description="Login status")

    class Config:
        schema_extra = {
            "example": {
                "mobile_number": "9876543210",
                "finance_id": 123,
                "is_logged_in": False
            }
        }

class NotificationSettingsUpdate(BaseModel):
    """Schema for updating notification settings"""
    finance_id: int = Field(..., gt=0)
    notifications_enabled: Optional[bool] = None
    bill_notifications: Optional[bool] = None
    payment_notifications: Optional[bool] = None

    class Config:
        schema_extra = {
            "example": {
                "finance_id": 123,
                "notifications_enabled": True,
                "bill_notifications": True,
                "payment_notifications": False
            }
        }

class BillNotificationData(BaseModel):
    """Schema for bill notification data"""
    finance_id: int = Field(..., gt=0)
    customer_id: int = Field(..., gt=0)
    customer_name: str = Field(..., min_length=1)
    hp_id: Optional[str] = None
    bill_amount: float = Field(..., ge=0)
    penalty_amount: float = Field(default=0, ge=0)
    collected_by: str = Field(..., min_length=1)
    current_user_role: UserRole

    class Config:
        schema_extra = {
            "example": {
                "finance_id": 123,
                "customer_id": 456,
                "customer_name": "John Doe",
                "hp_id": "HP001",
                "bill_amount": 5000.00,
                "penalty_amount": 100.00,
                "collected_by": "Office Staff",
                "current_user_role": "office"
            }
        }

# =====================================================
# RESPONSE SCHEMAS
# =====================================================

class NotificationResponse(BaseModel):
    """Generic notification API response"""
    status_code: int = Field(..., description="HTTP status code")
    message: str = Field(..., description="Response message")
    data: Optional[Dict[str, Any]] = Field(default=None, description="Response data")

    class Config:
        schema_extra = {
            "example": {
                "status_code": 200,
                "message": "Operation successful",
                "data": {"token_registered": True}
            }
        }

class ExpoTokenResponse(BaseModel):
    """Response schema for token information"""
    id: int
    mobile_number: str
    role: UserRole
    finance_id: int
    is_logged_in: bool
    is_active: bool
    device_info: Optional[Dict[str, Any]]
    created_at: datetime
    updated_at: datetime

class NotificationSettingsResponse(BaseModel):
    """Response schema for notification settings"""
    finance_id: int
    notifications_enabled: bool
    bill_notifications: bool
    payment_notifications: bool
    created_at: datetime
    updated_at: datetime

class NotificationLogResponse(BaseModel):
    """Response schema for notification logs"""
    id: int
    mobile_number: str
    finance_id: int
    finance_name: Optional[str]
    notification_type: NotificationType
    title: str
    body: str
    data: Optional[Dict[str, Any]]
    sent_at: datetime
    status: NotificationStatus
    error_message: Optional[str]

class BillNotificationResponse(BaseModel):
    """Response schema for bill notification sending"""
    status: str = Field(..., description="Notification sending status")
    message: str = Field(..., description="Status message")
    details: Optional[Dict[str, Any]] = Field(default=None, description="Additional details")

    class Config:
        schema_extra = {
            "example": {
                "status": "sent",
                "message": "Notifications sent to 3 devices",
                "details": {
                    "total_devices": 3,
                    "successful_sends": 3,
                    "finance_name": "ABC Finance",
                    "customer_name": "John Doe",
                    "total_amount": 5100.00
                }
            }
        }

# =====================================================
# EXPO API SCHEMAS
# =====================================================

class ExpoMessage(BaseModel):
    """Schema for Expo push notification message"""
    to: str = Field(..., description="Expo push token")
    title: str = Field(..., max_length=255)
    body: str = Field(..., max_length=2048)
    sound: str = Field(default="default")
    priority: str = Field(default="high")
    badge: Optional[int] = Field(default=1)
    data: Optional[Dict[str, Any]] = None

class ExpoResponse(BaseModel):
    """Schema for Expo API response"""
    status: str
    id: Optional[str] = None
    message: Optional[str] = None
    details: Optional[Dict[str, Any]] = None