from sqlalchemy import Column, BigInteger, String, Boolean, DateTime, JSON, Enum
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime

Base = declarative_base()

class ExpoToken(Base):
    __tablename__ = "expo_tokens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    mobile_number = Column(String(15), nullable=False, comment="User mobile number")
    expo_token = Column(String(500), nullable=False, unique=True, comment="Expo push token from device")
    role = Column(Enum('owner', 'office'), nullable=False, comment="User role")
    finance_id = Column(BigInteger, nullable=False, comment="Finance ID user belongs to")
    device_info = Column(JSON, comment="Device information (platform, model, OS version)")
    is_logged_in = Column(Boolean, default=True, comment="Is user currently logged in on this device")
    is_active = Column(Boolean, default=True, comment="Is token still valid/active")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<ExpoToken(mobile={self.mobile_number}, role={self.role}, finance={self.finance_id})>"