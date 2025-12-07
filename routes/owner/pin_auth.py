from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel, validator
from typing import Optional
import os
import json
import urllib.request
import urllib.error
from datetime import datetime, timedelta
import hashlib
import secrets
import bcrypt
import re

from database import get_db
from models import Finance, PinAuth, PinResetToken, OtpCode

router = APIRouter(prefix="/pin_auth", tags=["PIN Authentication"])


def _format_msisdn(phone: str) -> str:
    p = str(phone).strip()
    if p.startswith("+"):
        p = p[1:]
    if p.startswith("91") and len(p) == 12:
        return p
    if len(p) == 10 and p.isdigit():
        return "91" + p
    return p


def _send_pin_reset_sms(phone: str, otp: str) -> None:
    """Send PIN reset OTP using provider, aligned with authentication flow."""

    api_url = "https://2factor.in/API/R1/"
    api_key = "4dc04eb2-75f4-11f0-a562-0200cd936042"
    sender  = "FINVRF"

    template = (
        "Your OTP for the pin reset is #VAR1#.\n"
        "Please do not share this with anyone.\n"
        "-FINVERIFY"
    )

    payload_format = (os.getenv("SMS_PAYLOAD_FORMAT") or "form").lower()

    if not api_url or not api_key or not sender:
        raise RuntimeError("SMS provider not configured: set SMS_API_URL, SMS_API_KEY, SMS_SENDER_ID")

    to_msisdn = _format_msisdn(str(phone))
    msg = template.replace("#VAR1#", str(otp))

    payload = {
        "module": "TRANS_SMS",
        "apikey": api_key,
        "to": to_msisdn,
        "from": sender,
        "msg": msg,
    }
    payload.setdefault("sender", sender)

    headers = {"Accept": "application/json"}
    if payload_format == "form":
        from urllib.parse import urlencode
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data_bytes = urlencode(payload).encode("utf-8")
    else:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload).encode("utf-8")

    from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl
    try:
        parsed = urlparse(api_url)
        q = dict(parse_qsl(parsed.query))
        q.setdefault("module", "TRANS_SMS")
        api_url_with_module = urlunparse(parsed._replace(query=urlencode(q)))
    except Exception:
        api_url_with_module = api_url

    req = urllib.request.Request(api_url_with_module, data=data_bytes, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.status
            body = resp.read().decode("utf-8", errors="replace")
            if 200 <= status < 300 or status == "success":
                print(f"[SMS] PIN reset OTP sent to {to_msisdn}; status={status}; resp={body[:200]}")
                return
            raise RuntimeError(f"Provider HTTP {status}: {body}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else str(e)
        if e.code == 400 and "Missing module" in detail:
            raise RuntimeError("Provider rejected payload: module parameter missing. Try SMS_PAYLOAD_FORMAT=form and ensure module field is present.")
        raise RuntimeError(f"SMS send failed: HTTPError {e.code}: {detail}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"SMS send failed: URLError {getattr(e, 'reason', e)}")
    except Exception as e:
        raise RuntimeError(f"SMS send failed: {e}")


@router.get("/test")
async def test_endpoint():
    return {"status": 200, "message": "Test endpoint working"}

# Security constants
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 30
RESET_TOKEN_VALIDITY_MINUTES = 15

# Pydantic Models
class SetPinRequest(BaseModel):
    finance_id: int
    device_id: str
    pin: str
    confirm_pin: str
    
    @validator('pin')
    def validate_pin(cls, v):
        if not re.match(r'^\d{4,6}$', v):
            raise ValueError('PIN must be 4-6 digits')
        return v
    
    @validator('confirm_pin')
    def validate_confirm_pin(cls, v, values):
        if 'pin' in values and v != values['pin']:
            raise ValueError('PIN and confirm PIN do not match')
        return v

class TogglePinAuthRequest(BaseModel):
    finance_id: int
    device_id: str
    enabled: bool

class ForgotPinRequest(BaseModel):
    finance_id: int
    device_id: str
    phone_number: str

class VerifyResetOtpRequest(BaseModel):
    finance_id: int
    device_id: str
    phone_number: str
    otp: str

class ResetPinRequest(BaseModel):
    finance_id: int
    device_id: str
    reset_token: str
    new_pin: str
    confirm_pin: str
    
    @validator('new_pin')
    def validate_pin(cls, v):
        if not re.match(r'^\d{4,6}$', v):
            raise ValueError('PIN must be 4-6 digits')
        return v
    
    @validator('confirm_pin')
    def validate_confirm_pin(cls, v, values):
        if 'new_pin' in values and v != values['new_pin']:
            raise ValueError('PIN and confirm PIN do not match')
        return v

class RegisterBiometricRequest(BaseModel):
    finance_id: int
    biometric_type: str
    device_id: str

class VerifyBiometricRequest(BaseModel):
    finance_id: int
    device_id: str
    biometric_hash: str

class UpdatePinSettingsRequest(BaseModel):
    finance_id: int
    device_id: str
    pin_auth_enabled: bool
    biometric_enabled: bool
    require_pin_on_app_launch: Optional[bool] = True
    auto_lock_timeout: Optional[int] = 5

class PinVerifyRequest(BaseModel):
    finance_id: int
    device_id: str
    pin: str

# Response Models
class PinStatusResponse(BaseModel):
    pin_auth: bool

class PinVerifyResponse(BaseModel):
    is_valid: bool
    locked_until: Optional[datetime] = None
    remaining_attempts: Optional[int] = None

class PinSettingsResponse(BaseModel):
    pin_auth: bool
    biometric_enabled: bool
    biometric_type: Optional[str]
    has_pin_set: bool
    last_pin_change: Optional[datetime]
    failed_attempts: int
    locked_until: Optional[datetime]

class StandardResponse(BaseModel):
    success: bool
    message: str
    data: Optional[dict] = None

# Utility Functions
def hash_pin(pin: str, salt: str = None) -> tuple[str, str]:
    """Hash a PIN with salt using bcrypt"""
    if salt is None:
        salt = bcrypt.gensalt().decode('utf-8')
    pin_hash = bcrypt.hashpw(pin.encode('utf-8'), salt.encode('utf-8')).decode('utf-8')
    return pin_hash, salt

def verify_pin_hash(pin: str, pin_hash: str) -> bool:
    """Verify a PIN against its hash"""
    return bcrypt.checkpw(pin.encode('utf-8'), pin_hash.encode('utf-8'))

def generate_reset_token() -> str:
    """Generate a secure reset token"""
    return secrets.token_urlsafe(32)

def get_or_create_pin_auth(db: Session, finance_id: int, device_id: str) -> PinAuth:
    """Get or create PinAuth record for a finance_id + device_id combination"""

    pin_auth = db.query(PinAuth).filter(
        PinAuth.finance_id == finance_id,
        PinAuth.device_id == device_id
    ).first()

    if not pin_auth:
        try:
            pin_auth = PinAuth(finance_id=finance_id, device_id=device_id)
            db.add(pin_auth)
            db.commit()
            db.refresh(pin_auth)
        except Exception as e:
            import traceback
            traceback.print_exc()
            raise

    return pin_auth

def is_account_locked(pin_auth: PinAuth) -> bool:
    """Check if account is currently locked"""
    if pin_auth.locked_until and pin_auth.locked_until > datetime.now():
        return True
    return False

def handle_failed_attempt(db: Session, pin_auth: PinAuth) -> None:
    """Handle a failed PIN attempt"""
    pin_auth.failed_attempts += 1
    if pin_auth.failed_attempts >= MAX_FAILED_ATTEMPTS:
        pin_auth.locked_until = datetime.now() + timedelta(minutes=LOCKOUT_DURATION_MINUTES)
    db.commit()

def reset_failed_attempts(db: Session, pin_auth: PinAuth) -> None:
    """Reset failed attempts after successful verification"""
    pin_auth.failed_attempts = 0
    pin_auth.locked_until = None
    db.commit()

# PIN Setup & Management Endpoints
@router.post("/set_pin")
async def set_pin(request: SetPinRequest, db: Session = Depends(get_db)):
    """
    Set or update PIN for a finance_id
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")
        
        # Get or create pin_auth record
        pin_auth = get_or_create_pin_auth(db, request.finance_id, request.device_id)
        
        # Hash the PIN
        pin_hash, salt = hash_pin(request.pin)
        
        # Update pin_auth record
        pin_auth.pin_hash = pin_hash
        pin_auth.pin_salt = salt
        pin_auth.auth_pin = True
        pin_auth.last_pin_change = datetime.now()
        pin_auth.failed_attempts = 0
        pin_auth.locked_until = None
        
        db.commit()
        
        return StandardResponse(
            success=True,
            message="PIN set successfully",
            data={"finance_id": request.finance_id}
        )
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.post("/toggle_pin_auth")
async def toggle_pin_auth(request: TogglePinAuthRequest, db: Session = Depends(get_db)):
    """
    Enable or disable PIN authentication for a finance_id
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")
        
        # Get or create pin_auth record
        pin_auth = get_or_create_pin_auth(db, request.finance_id, request.device_id)
        
        if request.enabled and not pin_auth.pin_hash:
            raise HTTPException(status_code=400, detail="Cannot enable PIN auth without setting a PIN first")
        
        pin_auth.auth_pin = request.enabled
        db.commit()
        
        action = "enabled" if request.enabled else "disabled"
        return StandardResponse(
            success=True,
            message=f"PIN authentication {action} successfully",
            data={"finance_id": request.finance_id, "enabled": request.enabled}
        )
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

# Forgot PIN & Reset Endpoints
@router.post("/forgot_pin")
async def forgot_pin(request: ForgotPinRequest, db: Session = Depends(get_db)):

    try:

        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")

        pin_auth = get_or_create_pin_auth(db, request.finance_id, request.device_id)

        if not pin_auth.pin_hash:
            raise HTTPException(status_code=400, detail="No PIN set for this account")

        # Generate OTP
        otp = str(secrets.randbelow(900000) + 100000)  # 6-digit OTP

        # Store OTP in PinAuth record
        pin_auth.reset_otp = otp
        pin_auth.reset_otp_expiry = datetime.now() + timedelta(minutes=5)

        db.commit()

        # Send OTP via the same SMS provider flow as authentication
        try:
            _send_pin_reset_sms(request.phone_number, otp)
        except Exception as send_err:
            # Roll back OTP to avoid dangling valid OTP when SMS fails
            try:
                pin_auth.reset_otp = None
                pin_auth.reset_otp_expiry = None
                db.commit()
            except Exception:
                db.rollback()
            raise HTTPException(status_code=502, detail=f"Failed to send reset OTP: {send_err}")

        return {"status": 200, "success": True, "message": "OTP sent successfully"}

    except HTTPException:
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.post("/verify_reset_otp")
async def verify_reset_otp(request: VerifyResetOtpRequest, db: Session = Depends(get_db)):
    """
    Verify OTP for PIN reset
    """
    try:
        # Get PinAuth record
        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == request.finance_id, PinAuth.device_id == request.device_id
        ).first()

        if not pin_auth:
            raise HTTPException(status_code=400, detail="No PIN auth record found for this account")

        if not pin_auth.reset_otp:

            raise HTTPException(status_code=400, detail="No OTP found for this account")

        if datetime.now() > pin_auth.reset_otp_expiry:

            raise HTTPException(status_code=400, detail="OTP has expired")

        if pin_auth.reset_otp != request.otp:

            raise HTTPException(status_code=400, detail="Invalid OTP")

        # Generate reset token
        reset_token = generate_reset_token()
        token_expiry = datetime.now() + timedelta(minutes=10)

        # Store reset token and clear OTP
        pin_auth.reset_token = reset_token
        pin_auth.reset_token_expiry = token_expiry
        pin_auth.reset_otp = None
        pin_auth.reset_otp_expiry = None
        db.commit()

        return {"status": 200, "data": {"reset_token": reset_token}, "message": "OTP verified successfully"}
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.post("/reset_pin")
async def reset_pin(request: ResetPinRequest, db: Session = Depends(get_db)):
    """
    Reset PIN using verified reset token
    """
    try:
        # Validate PIN confirmation
        if request.new_pin != request.confirm_pin:
            raise HTTPException(status_code=400, detail="PIN confirmation does not match")

        # Get PinAuth record
        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == request.finance_id, PinAuth.device_id == request.device_id
        ).first()

        if not pin_auth:
            raise HTTPException(status_code=404, detail="PIN auth not found")

        if not pin_auth.reset_token:
            raise HTTPException(status_code=400, detail="No reset token found")

        if datetime.now() > pin_auth.reset_token_expiry:
            raise HTTPException(status_code=400, detail="Reset token has expired")

        if pin_auth.reset_token != request.reset_token:
            raise HTTPException(status_code=400, detail="Invalid reset token")
        
        # Hash the new PIN
        pin_hash, salt = hash_pin(request.new_pin)

        # Update pin_auth record
        pin_auth.pin_hash = pin_hash
        pin_auth.pin_salt = salt
        pin_auth.auth_pin = True
        pin_auth.last_pin_change = datetime.now()
        pin_auth.failed_attempts = 0
        pin_auth.locked_until = None
        pin_auth.reset_token = None
        pin_auth.reset_token_expiry = None

        db.commit()

        return {"status": 200, "message": "PIN reset successfully"}
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

# Biometric Authentication Endpoints
@router.post("/register_biometric")
async def register_biometric(request: RegisterBiometricRequest, db: Session = Depends(get_db)):
    """
    Enable biometric authentication for a finance_id
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")

        # Get or create pin_auth record
        pin_auth = get_or_create_pin_auth(db, request.finance_id, request.device_id)

        # IMPORTANT: Check if PIN is set up first (dual auth requirement)
        if not pin_auth.pin_hash:
            raise HTTPException(
                status_code=400,
                detail="PIN must be set up before enabling biometric authentication"
            )

        pin_auth.biometric_enabled = True
        pin_auth.biometric_type = request.biometric_type
        pin_auth.device_id = request.device_id

        db.commit()

        return StandardResponse(
            success=True,
            message="Biometric authentication registered successfully",
            data={
                "finance_id": request.finance_id,
                "biometric_type": request.biometric_type,
                "device_id": request.device_id
            }
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.delete("/remove_authentication/{finance_id}")
async def remove_authentication(finance_id: int, device_id: str, db: Session = Depends(get_db)):
    """
    Remove all authentication (PIN and biometric) for a finance_id and device_id
    """
    try:
        # Find the pin_auth record
        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == finance_id,
            PinAuth.device_id == device_id
        ).first()

        if not pin_auth:
            raise HTTPException(status_code=404, detail="Authentication record not found")


        # Delete the pin_auth record
        db.delete(pin_auth)
        db.commit()


        return {"status": 200, "message": "Authentication removed successfully"}

    except HTTPException:
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.post("/verify_biometric")
async def verify_biometric(request: VerifyBiometricRequest, db: Session = Depends(get_db)):
    """
    Verify biometric authentication
    """
    try:
        # Get pin_auth record
        pin_auth = db.query(PinAuth).filter(PinAuth.finance_id == request.finance_id).first()
        
        if not pin_auth:
            raise HTTPException(status_code=404, detail="PIN auth not configured")
        
        if not pin_auth.biometric_enabled:
            raise HTTPException(status_code=400, detail="Biometric authentication not enabled")
        
        if pin_auth.device_id != request.device_id:
            raise HTTPException(status_code=400, detail="Device not registered for biometric authentication")
        
        # In a real implementation, you would verify the biometric_hash
        # against stored biometric data. For now, we'll assume it's valid
        # if the device_id matches and biometric is enabled.
        
        is_valid = len(request.biometric_hash) > 0  # Simple validation
        
        return {
            "status": 200,
            "data": PinVerifyResponse(is_valid=is_valid)
        }
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

# PIN Settings & Preferences Endpoints
@router.get("/settings/{finance_id}/{device_id}")
async def get_pin_settings(finance_id: int, device_id: str, db: Session = Depends(get_db)):
    """
    Get current PIN and biometric settings
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")
        
        # Get pin_auth record
        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == finance_id,
            PinAuth.device_id == device_id
        ).first()
        
        if not pin_auth:
            # Return default settings if no pin_auth record exists
            settings = PinSettingsResponse(
                pin_auth=False,
                biometric_enabled=False,
                biometric_type=None,
                has_pin_set=False,
                last_pin_change=None,
                failed_attempts=0,
                locked_until=None
            )
        else:
            settings = PinSettingsResponse(
                pin_auth=pin_auth.auth_pin,
                biometric_enabled=pin_auth.biometric_enabled,
                biometric_type=pin_auth.biometric_type,
                has_pin_set=bool(pin_auth.pin_hash),
                last_pin_change=pin_auth.last_pin_change,
                failed_attempts=pin_auth.failed_attempts,
                locked_until=pin_auth.locked_until
            )
        
        return {
            "status": 200,
            "data": settings
        }
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.put("/settings")
async def update_pin_settings(request: UpdatePinSettingsRequest, db: Session = Depends(get_db)):
    """
    Update PIN authentication settings
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == request.finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")
        
        # Get or create pin_auth record
        pin_auth = get_or_create_pin_auth(db, request.finance_id, request.device_id)
        
        if request.pin_auth_enabled and not pin_auth.pin_hash:
            raise HTTPException(status_code=400, detail="Cannot enable PIN auth without setting a PIN first")
        
        pin_auth.auth_pin = request.pin_auth_enabled
        pin_auth.biometric_enabled = request.biometric_enabled
        
        db.commit()
        
        return StandardResponse(
            success=True,
            message="PIN settings updated successfully",
            data={
                "finance_id": request.finance_id,
                "pin_auth_enabled": request.pin_auth_enabled,
                "biometric_enabled": request.biometric_enabled
            }
        )
    
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

# Legacy endpoints for backward compatibility
@router.get("/check_pin_status/{finance_id}/{device_id}")
async def check_pin_status(finance_id: int, device_id: str, db: Session = Depends(get_db)):
    """
    Check PIN status for the frontend dual auth system
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")


        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == finance_id,
            PinAuth.device_id == device_id
        ).first()


        # Return PIN status required by frontend
        return {
            "status": 200,
            "data": {
                "pin_required": True,  # Always true for security
                "pin_enabled": bool(pin_auth.auth_pin) if pin_auth else False,
                "has_pin": bool(pin_auth.pin_hash) if pin_auth else False
            }
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.post("/verify_pin")
async def verify_pin(request: PinVerifyRequest, db: Session = Depends(get_db)):
    """
    Verify PIN for a finance_id with security features
    """
    try:
        # Get pin_auth record
        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == request.finance_id,
            PinAuth.device_id == request.device_id
        ).first()
        
        if not pin_auth or not pin_auth.pin_hash:
            raise HTTPException(status_code=404, detail="PIN not set for this account")
        
        # Check if account is locked
        if is_account_locked(pin_auth):
            remaining_time = pin_auth.locked_until - datetime.now()
            return {
                "status": 200,
                "data": PinVerifyResponse(
                    is_valid=False,
                    locked_until=pin_auth.locked_until,
                    remaining_attempts=0
                )
            }
        
        # Verify PIN
        is_valid = verify_pin_hash(request.pin, pin_auth.pin_hash)
        
        if is_valid:
            # Reset failed attempts on successful verification
            reset_failed_attempts(db, pin_auth)
            return {
                "status": 200,
                "data": PinVerifyResponse(
                    is_valid=True,
                    remaining_attempts=MAX_FAILED_ATTEMPTS
                )
            }
        else:
            # Handle failed attempt
            handle_failed_attempt(db, pin_auth)
            remaining_attempts = max(0, MAX_FAILED_ATTEMPTS - pin_auth.failed_attempts)
            
            return {
                "status": 200,
                "data": PinVerifyResponse(
                    is_valid=False,
                    locked_until=pin_auth.locked_until,
                    remaining_attempts=remaining_attempts
                )
            }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.get("/biometric_status/{finance_id}/{device_id}")
async def get_biometric_status(finance_id: int, device_id: str, db: Session = Depends(get_db)):
    """
    Get biometric authentication status from pin_auth table
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")

        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == finance_id,
            PinAuth.device_id == device_id
        ).first()

        return {
            "status": 200,
            "data": {
                "enabled": pin_auth.biometric_enabled if pin_auth else False,
                "biometric_type": pin_auth.biometric_type if pin_auth else None,
                "device_id": pin_auth.device_id if pin_auth else None,
                "has_pin": pin_auth.pin_hash is not None if pin_auth else False
            }
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")

@router.get("/check_biometric_status/{finance_id}/{device_id}")
async def check_biometric_status(finance_id: int, device_id: str, db: Session = Depends(get_db)):
    """
    Check if biometric authentication is enabled for a finance_id
    """
    try:
        # Verify finance exists
        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            raise HTTPException(status_code=404, detail="Finance ID not found")

        pin_auth = db.query(PinAuth).filter(
            PinAuth.finance_id == finance_id,
            PinAuth.device_id == device_id
        ).first()

        biometric_enabled = False
        if pin_auth:
            biometric_enabled = pin_auth.biometric_enabled or False

        return {
            "status": 200,
            "data": {
                "biometric_enabled": biometric_enabled
            }
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Internal server error: {exc}")
