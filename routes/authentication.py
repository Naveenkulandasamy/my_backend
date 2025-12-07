import os, random, secrets
import json
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from typing import List, Optional
from starlette.requests import Request
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, constr, validator
from sqlalchemy import select, delete
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload, Session
from models import Finance, AuthUser, OtpCode, Customer, Address, RefreshSession, PinAuth, PinResetToken, hash_token
from database import get_db     
from jose import jwt, JWTError, ExpiredSignatureError
from starlette.responses import JSONResponse
 
from utils.security import (
    verify_password, create_access_token, create_refresh_token,
    refresh_tokens_store, get_password_hash, SECRET_KEY, ALGORITHM
) 

router = APIRouter(prefix="/auth", tags=["auth"])

OTP_EXP_MIN = 5





def _generate_otp(length: int = 6) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))


def _format_msisdn(phone: str) -> str:
    p = str(phone).strip()
    if p.startswith("+"):
        p = p[1:]
    if p.startswith("91") and len(p) == 12:
        return p
    if len(p) == 10 and p.isdigit():
        return "91" + p
    return p


def _send_otp_sms(phone: str, otp: str, method: str) -> None:

    api_url = "https://2factor.in/API/R1/"
    api_key = "4dc04eb2-75f4-11f0-a562-0200cd936042"
    sender  = "FINVRF"

    print("method is",method)

    if method == "login":
        template = "Your OTP for the Login is #VAR1#.\nPlease do not share this code with anyone.\n-FINVERIFY"
    elif method =="registration":
        template = "Your OTP for the registration is #VAR1#.\nPlease do not share this with anyone.\n-FINVERIFY"
    else:
        template = "Your OTP for the Login is #VAR1#.\nPlease do not share this code with anyone.\n-FINVERIFY"
    
    template_id = os.getenv("SMS_TEMPLATE_ID")
    # Many Indian SMS providers expect x-www-form-urlencoded; default to 'form'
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
    # Add common aliases some providers accept
    payload.setdefault("sender", sender)
    # if template_id:
    #     payload.setdefault("template_id", template_id)
    #     payload.setdefault("dlt_template_id", template_id)

    headers = {"Accept": "application/json"}
    if payload_format == "form":
        from urllib.parse import urlencode
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data_bytes = urlencode(payload).encode("utf-8")
    else:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload).encode("utf-8")

    # Some gateways require the module in query; add it defensively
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
            if 200 <= status < 300 or status=="success":
                print(f"[SMS] OTP sent to {to_msisdn}; status={status}; resp={body[:200]}")
                return
            raise RuntimeError(f"Provider HTTP {status}: {body}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else str(e)
        # Friendlier hint for common provider error
        if e.code == 400 and "Missing module" in detail:
            raise RuntimeError("Provider rejected payload: module parameter missing. Try SMS_PAYLOAD_FORMAT=form and ensure module field is present.")
        raise RuntimeError(f"SMS send failed: HTTPError {e.code}: {detail}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"SMS send failed: URLError {getattr(e, 'reason', e)}")
    except Exception as e:
        raise RuntimeError(f"SMS send failed: {e}")


class ReqOtp(BaseModel):
    phone_no: int
    method: str


class VerifyOtp(BaseModel):
    phone_no: str
    otp: str

    # accept int in JSON, always store as trimmed str
    @validator("phone_no", "otp", pre=True)
    def _to_str(cls, v):
        return str(v).strip()



class RoleItem(BaseModel):
    finance_id: int
    finance_name: str
    location: Optional[str] = None 
    role: str                


class VerifyResponse(BaseModel):
    roles: List[RoleItem]
    token: Optional[str] = None   


@router.post("/request_otp", status_code=200)
async def request_otp(req: ReqOtp, db: Session = Depends(get_db)):

    try:

        print("Requesting OTP for phone:", req.phone_no)


        user= db.query(AuthUser).filter(AuthUser.phone_no == req.phone_no).first()
        if not user:
            print("No user")
            raise HTTPException(
                status_code=404, 
                detail={
                    "message": "User not registered. Please create your account.",
                    "type": "USER_NOT_REGISTERED"
                }
            )

        # create / replace OTP record: delete any existing entries for this phone
        phone_str = str(req.phone_no)
        otp_plain = _generate_otp()
        
        otp_hash = OtpCode.hash_otp(otp_plain)
        expires_at = datetime.utcnow() + timedelta(minutes=OTP_EXP_MIN)

        db.execute(delete(OtpCode).where(OtpCode.phone_no == phone_str))
        db.add(
            OtpCode(
                phone_no=phone_str,
                otp_hash=otp_hash,
                expires_at=expires_at,
                attempts=0,
            )
        )
        db.commit()

        try:
            _send_otp_sms(req.phone_no, otp_plain, req.method)
        except Exception as send_err:
            print(f"Error sending OTP SMS to {req.phone_no}: {send_err}")
            # attempt to clean up OTP row to avoid dangling OTP when SMS fails
            try:
                otp_row = db.scalar(select(OtpCode).where(OtpCode.phone_no == str(req.phone_no)))
                if otp_row:
                    db.delete(otp_row)
                    db.commit()
            except Exception:
                db.rollback()
            raise HTTPException(status_code=502, detail=f"Failed to send OTP: {send_err}")

        return {"status": 200, "message": "OTP sent"}
    
    except HTTPException:
        raise
    
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Internal processing error,{e}")




class ResendOtp(BaseModel):
    phone_no: int
    method: str


@router.post("/resend_otp", status_code=200)
async def resend_otp(req: ResendOtp, db: Session = Depends(get_db)):
    try:
        print("Resending OTP for phone:", req.phone_no)

        user = db.query(AuthUser).filter(AuthUser.phone_no == req.phone_no).first()
        if not user:
            raise HTTPException(
                status_code=404,
                detail={
                    "message": "User not registered. Please create your account.",
                    "type": "USER_NOT_REGISTERED",
                },
            )

        phone_str = str(req.phone_no)
        otp_plain = _generate_otp()
        otp_hash = OtpCode.hash_otp(otp_plain)
        expires_at = datetime.utcnow() + timedelta(minutes=OTP_EXP_MIN)

        # Replace any existing OTP rows for this number
        db.execute(delete(OtpCode).where(OtpCode.phone_no == phone_str))
        db.add(
            OtpCode(
                phone_no=phone_str,
                otp_hash=otp_hash,
                expires_at=expires_at,
                attempts=0,
            )
        )
        db.commit()

        try:
            _send_otp_sms(req.phone_no, otp_plain, req.method)
        except Exception as send_err:
            print(f"Error resending OTP SMS to {req.phone_no}: {send_err}")
            try:
                otp_row = db.scalar(select(OtpCode).where(OtpCode.phone_no == phone_str))
                if otp_row:
                    db.delete(otp_row)
                    db.commit()
            except Exception:
                db.rollback()
            raise HTTPException(status_code=502, detail=f"Failed to send OTP: {send_err}")

        return {"status": 200, "message": "OTP resent"}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Internal processing error,{e}")




REFRESH_TTL_DAYS = 30

def upsert_refresh_session(
    db: Session,
    *,
    phone_no: int,
    finance_id: int,
    role: str,
    raw_refresh_token: str,
) -> None:

    db.execute(
        delete(RefreshSession).where(
            RefreshSession.phone_no == phone_no,
            RefreshSession.finance_id == finance_id,
            RefreshSession.role == role,
         
        )
    )

    sess = RefreshSession(
        phone_no=phone_no,
        finance_id=finance_id,
        role=role,
        token_hash=hash_token(raw_refresh_token),
        created_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(days=REFRESH_TTL_DAYS),
    )
    db.add(sess)



@router.post("/verify_otp")
async def verify_otp(body: VerifyOtp, db: Session = Depends(get_db)):

    try:
  
        print("otppp",body.otp)
        print("phone",body.phone_no)
        otp_row: OtpCode | None = db.scalar(
            select(OtpCode)
            .where(OtpCode.phone_no == body.phone_no)
            .order_by(OtpCode.created_at.desc())
            .limit(1)
        )
        if not otp_row:
            raise HTTPException(400, "No active OTP.")

        if otp_row.expires_at < datetime.utcnow():
            db.delete(otp_row)
            db.commit()
            raise HTTPException(400, "OTP expired.")

        if otp_row.attempts >= 5:
            raise HTTPException(400, "Too many attempts.")

        if otp_row.otp_hash != OtpCode.hash_otp(body.otp):
            otp_row.attempts += 1
            db.commit()
            raise HTTPException(400, "Incorrect OTP.")

        db.delete(otp_row)
        db.commit()

        user: AuthUser | None = db.scalar(
            select(AuthUser).where(AuthUser.phone_no == body.phone_no)
        )
        if not user:
            raise HTTPException(404, "Auth user not found.")

        roles: list[RoleItem] = []

        def _addr_string(a: Address) -> str:
            return ", ".join(filter(None, [a.line1, a.line2, a.city, a.state]))

        def _add_role(fin: Finance, role_name: str):
            roles.append(
                RoleItem(
                    finance_id=fin.finance_id,
                    finance_name=fin.name or "Unnamed finance",
                    location=_addr_string(fin.address),
                    role=role_name,
                )
            )

        def _get_fin(fid: int) -> Finance | None:
            return db.scalar(
                select(Finance)
                .options(joinedload(Finance.address))
                .where(Finance.finance_id == fid)
            )

        for fid in (user.customer_ids or []):
            fin = _get_fin(fid)
            if fin and fin.address:
                _add_role(fin, "customer")

        for fid in (user.owner_ids or []):
            fin = _get_fin(fid)
            if fin and fin.address:
                _add_role(fin, "owner")

        for fid in (user.partner_ids or []):
            fin = _get_fin(fid)
            if fin and fin.address:
                _add_role(fin, "partner")

        for fid in (user.office_ids or []):
            fin = _get_fin(fid)
            if fin and fin.address:
                _add_role(fin, "office")


        seen = set()
        roles = [r for r in roles if not ((r.finance_id, r.role) in seen or seen.add((r.finance_id, r.role)))]

        if not roles:
            raise HTTPException(403, "No roles assigned. Contact admin.")

        if len(roles) == 1:
            r = roles[0]
            access_token = create_access_token({
                    "sub": str(body.phone_no),
                    "fid": r.finance_id,
                    "role": r.role,
                })
            refresh_token = create_refresh_token({
                "sub": str(body.phone_no),
                "fid": r.finance_id,
                "role": r.role,
            })
            # store hashed refresh
            upsert_refresh_session(
                db,
                phone_no=body.phone_no,
                finance_id=r.finance_id,
                role=r.role,
                raw_refresh_token=refresh_token,
            )
            db.commit()
           

            return {
                "status": 200,
                "multi_role": False,
                "roles": roles,       # still helpful to return
                "access_token": access_token,
                "refresh_token": refresh_token,
            }

        return {
            "status": 200,
            "multi_role": True,
            "roles": roles,
            "access_token": None,
            "refresh_token": None,
        }

    except HTTPException:
        raise  # propagate intended 4xx errors
    except Exception as exc:
        db.rollback()
        print(f"Error verifying OTP: {exc}")
        raise HTTPException(500, f"Internal error: {exc}") from exc
    

class RoleSelectIn(BaseModel):
    phone_no: int
    finance_id: int
    role: str


@router.post("/select_role")
async def select_role(body: RoleSelectIn, db: Session = Depends(get_db)):
    try:
        user: AuthUser | None = db.scalar(
            select(AuthUser).where(AuthUser.phone_no == str(body.phone_no))
        )
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        valid_roles = {"owner", "partner", "customer", "office"}
        role = body.role.lower()
        if role not in valid_roles:
            raise HTTPException(status_code=400, detail="Invalid role selection")

        allowed: set[tuple[int, str]] = set()

        def _add(ids: list[int] | None, r: str) -> None:
            if not ids:
                return
            for fid in ids:
                try:
                    allowed.add((int(fid), r))
                except (TypeError, ValueError):
                    continue

        _add(user.owner_ids, "owner")
        _add(user.partner_ids, "partner")
        _add(user.customer_ids, "customer")
        _add(user.office_ids, "office")

        if (body.finance_id, role) not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Role/finance not permitted for this user",
            )

        access_token = create_access_token({
                    "sub": str(body.phone_no),
                    "fid": body.finance_id,
                    "role": role,
                })
        refresh_token = create_refresh_token({
            "sub": str(body.phone_no),
            "fid": body.finance_id,
            "role": role,
        })


        upsert_refresh_session(
            db,
            phone_no=body.phone_no,
            finance_id=body.finance_id,
            role=role,
            raw_refresh_token=refresh_token,
        )


        db.commit()
        return {
            "status": 200,
            "access_token": access_token
        }

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(500, f"Internal error: {exc}") from exc

    
class ReferenceRequest(BaseModel):
    phone_number: int
    role: str
    finance_id: int

@router.post("/refresh")
async def refresh_token(body: ReferenceRequest, db: Session = Depends(get_db)):
    
    phone_no= body.phone_number
    role = body.role
    finance_id = body.finance_id
    sess = db.query(RefreshSession).filter_by(phone_no=phone_no,role=role,finance_id=finance_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Check if PIN authentication is enabled for this finance_id
    finance_record = db.scalar(
        select(Finance).where(Finance.finance_id == finance_id)
    )
    
    # If PIN auth is enabled and PIN is set, require PIN verification for refresh
    if finance_record and finance_record.auth_pin and finance_record.pin_hash:
        return {
            "status": 200,
            "pin_required": True,
            "message": "PIN authentication required for token refresh",
            "finance_id": finance_id
        }
    
    # Generate a new refresh token for this session
    new_refresh = create_refresh_token({
        "sub": str(sess.phone_no), "fid": sess.finance_id, "role": sess.role
    })
    
    try:
            payload = jwt.decode(new_refresh, SECRET_KEY, algorithms=[ALGORITHM])
 
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Refresh token expired")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    
    # Update the session with the new hashed refresh token
    sess.token_hash = hash_token(new_refresh)
    db.commit()

    new_access = create_access_token({
                    "sub": str(sess.phone_no),
                    "fid": sess.finance_id,
                    "role": sess.role,
                })
    return {"status":200,"access_token": new_access, "refresh_token": new_refresh}

class RefreshWithPinRequest(BaseModel):
    phone_number: int
    role: str
    finance_id: int
    pin: Optional[str] = None

@router.post("/refresh_with_pin")
async def refresh_token_with_pin(body: RefreshWithPinRequest, db: Session = Depends(get_db)):
    """Enhanced refresh endpoint that supports PIN authentication"""
    import hashlib
    import hmac
    
    phone_no = body.phone_number
    role = body.role
    finance_id = body.finance_id
    
    sess = db.query(RefreshSession).filter_by(phone_no=phone_no,role=role,finance_id=finance_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Get PIN settings from Finance table
    finance_record = db.scalar(
        select(Finance).where(Finance.finance_id == finance_id)
    )
    
    if not finance_record:
        raise HTTPException(status_code=404, detail="Finance account not found")
    
    # Check if account is locked
    if finance_record.locked_until and datetime.utcnow() < finance_record.locked_until:
        raise HTTPException(
            status_code=423, 
            detail=f"Account is locked until {finance_record.locked_until.strftime('%H:%M:%S')}"
        )
    
    # If PIN authentication is enabled, verify PIN
    if finance_record.auth_pin and finance_record.pin_hash:
        if not body.pin:
            return {
                "status": 200,
                "pin_required": True,
                "message": "PIN authentication required for token refresh",
                "finance_id": finance_id
            }
        
        # Verify PIN
        def verify_pin_hash(pin: str, salt: str, stored_hash: str) -> bool:
            """Verify a PIN against its hash"""
            pin_hash = hashlib.pbkdf2_hmac('sha256', pin.encode('utf-8'), salt.encode('utf-8'), 100000, 64).hex()
            return hmac.compare_digest(pin_hash, stored_hash)
        
        is_valid = verify_pin_hash(body.pin, finance_record.pin_salt, finance_record.pin_hash)
        
        if not is_valid:
            # Increment failed attempts
            failed_attempts = (finance_record.failed_attempts or 0) + 1
            
            if failed_attempts >= 3:
                # Lock account for 5 minutes
                locked_until = datetime.utcnow() + timedelta(minutes=5)
                finance_record.failed_attempts = failed_attempts
                finance_record.locked_until = locked_until
                db.commit()
                raise HTTPException(status_code=423, detail="Too many failed attempts. Account locked for 5 minutes.")
            else:
                finance_record.failed_attempts = failed_attempts
                db.commit()
                raise HTTPException(
                    status_code=400, 
                    detail=f"Invalid PIN. {3 - failed_attempts} attempts remaining"
                )
        
        # Reset failed attempts on successful PIN verification
        finance_record.failed_attempts = 0
        finance_record.locked_until = None
    
    # Generate new tokens
    new_refresh = create_refresh_token({
        "sub": str(sess.phone_no), "fid": sess.finance_id, "role": sess.role
    })
    
    try:
        payload = jwt.decode(new_refresh, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Refresh token expired")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    
    # Update the session with the new hashed refresh token
    sess.token_hash = hash_token(new_refresh)
    db.commit()

    new_access = create_access_token({
        "sub": str(sess.phone_no),
        "fid": sess.finance_id,
        "role": sess.role,
    })
    
    return {
        "status": 200,
        "access_token": new_access, 
        "refresh_token": new_refresh,
        "message": "Tokens refreshed successfully"
    }

@router.get("/verify")
async def verify_token(request: Request, db: Session = Depends(get_db)):
    # ---- Parse Bearer token ----
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid authorization header format")
    token = parts[1]

    try:
        # ---- Decode & basic claims ----
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        phone = payload.get("sub")
        fid   = payload.get("fid")
        role  = payload.get("role")

        if not phone or fid is None or not role:
            raise HTTPException(status_code=401, detail="Invalid token payload")


        user: AuthUser | None = db.scalar(select(AuthUser).where(AuthUser.phone_no == phone))
        if not user:
            raise HTTPException(status_code=401, detail="User not found")

        allowed: set[tuple[int, str]] = set()
        def _add_all(ids, r): 
            for x in (ids or []): allowed.add((x, r))

        _add_all(user.owner_ids,    "owner")
        _add_all(user.partner_ids,  "partner")
        _add_all(user.customer_ids, "customer")
        _add_all(user.office_ids,   "office")

        if (fid, role) not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Role/finance not permitted for this user",
            )

        fin = db.scalar(select(Finance).where(Finance.finance_id == fid))

        return {
            "status": 200,
            "phone_no": phone,
            "finance_id": fid,
            "role": role,
            "finance_name": getattr(fin, "name", None) if fin else None,
        }

    except ExpiredSignatureError:
        return JSONResponse(status_code=401, content={"detail": "Session expired, please login again"})
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    
