"""
Global middleware that automatically validates finance_id access for all owner routes.
This runs BEFORE any endpoint handler, providing automatic protection.

Author: Security Audit & Implementation
Date: 2025-01-15
"""
import json
import logging
from typing import Optional
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from jose import jwt, JWTError
from sqlalchemy import select

from database import SessionLocal
from models import AuthUser
from utils.security import SECRET_KEY, ALGORITHM

# Setup logger
logger = logging.getLogger("middleware.global_finance_auth")


async def extract_finance_id(request: Request) -> Optional[int]:
    """
    Extract finance_id from request (query params or body).
    Returns None if not found.
    """

    # Try query params first
    finance_id = request.query_params.get("finance_id")
    if finance_id:
        try:
            finance_id_int = int(finance_id)
            return finance_id_int
        except (TypeError, ValueError) as e:
            logger.error(f"[MIDDLEWARE] Invalid finance_id in query params: {finance_id}, error: {e}")
            raise HTTPException(status_code=400, detail="Invalid finance_id in query params")

    # Try body for POST/PUT/PATCH
    if request.method in ["POST", "PUT", "PATCH"]:
        try:
            # Read body (need to cache it for endpoint to read again)
            body_bytes = await request.body()
            if body_bytes:
                body = json.loads(body_bytes)

                # Re-create request with cached body so endpoint can read it
                async def receive():
                    return {"type": "http.request", "body": body_bytes}
                request._receive = receive

                # Extract finance_id from body
                finance_id = body.get("finance_id")
                if finance_id:
                    try:
                        finance_id_int = int(finance_id)
                        return finance_id_int
                    except (TypeError, ValueError) as e:
                        logger.error(f"[MIDDLEWARE] Invalid finance_id in body: {finance_id}, error: {e}")
                        raise HTTPException(status_code=400, detail="Invalid finance_id in body")
        except json.JSONDecodeError as e:
            pass  # Body is not JSON, that's ok
        except HTTPException:
            raise  # Re-raise HTTP exceptions
        except Exception as e:
            logger.warning(f"[MIDDLEWARE] Error extracting finance_id from body: {e}")


    return None


async def validate_finance_access(finance_id: int, token: str, phone_no: str) -> None:
    """
    Validate that the user in the token has access to the given finance_id.
    Raises HTTPException if unauthorized.
    """


    # Query database to check access
    db = SessionLocal()
    try:
        user = db.scalar(select(AuthUser).where(AuthUser.phone_no == str(phone_no)))
        if not user:
            raise HTTPException(status_code=401, detail="User not found")

        # Collect all allowed finance_ids
        allowed_ids = set()

        if user.owner_ids:
            allowed_ids.update(int(fid) for fid in user.owner_ids if fid is not None)

        if user.partner_ids:
            allowed_ids.update(int(fid) for fid in user.partner_ids if fid is not None)

        if user.office_ids:
            allowed_ids.update(int(fid) for fid in user.office_ids if fid is not None)
        if user.customer_ids:
            allowed_ids.update(int(fid) for fid in user.customer_ids if fid is not None)



        # Validate access
        if finance_id not in allowed_ids:
            logger.error(
                f"[MIDDLEWARE] ❌ UNAUTHORIZED ACCESS ATTEMPT: "
                f"user={phone_no} tried to access finance_id={finance_id}, "
                f"but only has access to {allowed_ids}"
            )
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: You don't have permission for finance_id={finance_id}"
            )

 

    finally:
        db.close()


async def finance_auth_middleware(request: Request, call_next):
    """
    Global middleware that validates finance_id access for owner routes.
    Runs on EVERY request before reaching the endpoint.
    """
    path = request.url.path
    method = request.method


    # Define protected route prefixes (owner routes)
    PROTECTED_PREFIXES = [
        "/home", "/loan_list", "/create_loan", "/financial_data",
        "/ledger", "/expenses", "/deposits", "/investments",
        "/billing", "/bulk_billing", "/trends", "/pending_dues",
        "/admin", "/search_customers", "/loan_closure", "/update_dues",
        "/edit_profile", "/auto_consulting", "/upload_pics",
        "/overall_financials", "/vehicle_sharing", "/seizing_card_sharing",
        "/owner/location", "/owner/attendance", "/owner/support",
        "/owner/notifications", "/pin_auth", "/update_amountinhand",
        "/loan_due_card", "/loan_client_data", "/adhaar_verification"
    ]

    # Check if this is a protected route
    is_protected = any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES)

    if not is_protected:
        return await call_next(request)

    logger.info(f"[MIDDLEWARE] 🔒 Protected route detected: {path}")

    # Skip validation for health/root endpoints
    if path in ["/health", "/"]:
        return await call_next(request)

    # Extract finance_id from request
    try:
        finance_id = await extract_finance_id(request)
    except HTTPException as e:
        logger.error(f"[MIDDLEWARE] ❌ Failed to extract finance_id: {e.detail}")
        return JSONResponse(
            status_code=e.status_code,
            content={"detail": e.detail}
        )

    # If no finance_id in request, allow (some endpoints might not need it)
    if finance_id is None:
        return await call_next(request)

    logger.info(f"[MIDDLEWARE] 🔍 Validating access to finance_id={finance_id}")

    # Validate authorization
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        logger.error(f"[MIDDLEWARE] ❌ Missing Authorization header")
        return JSONResponse(
            status_code=401,
            content={"detail": "Missing Authorization header"}
        )

    try:
        # Extract Bearer token
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            logger.error(f"[MIDDLEWARE] ❌ Invalid authorization header format")
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid authorization header format"}
            )
        token = parts[1]

        # Decode token to get user info
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            phone_no = payload.get("sub")
            token_fid = payload.get("fid")
            token_role = payload.get("role")

            if not phone_no:
                logger.error(f"[MIDDLEWARE] ❌ Invalid token payload - missing phone number")
                raise HTTPException(status_code=401, detail="Invalid token payload")

        except jwt.ExpiredSignatureError:
            logger.error(f"[MIDDLEWARE] ❌ Token expired")
            return JSONResponse(
                status_code=401,
                content={"detail": "Token expired. Please login again."}
            )
        except JWTError as e:
            logger.error(f"[MIDDLEWARE] ❌ Invalid token: {e}")
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid token"}
            )

        # Validate access
        await validate_finance_access(finance_id, token, phone_no)

       
        return await call_next(request)

    except HTTPException as e:
        logger.error(f"[MIDDLEWARE] ❌ Authorization failed: {e.detail}")
        return JSONResponse(
            status_code=e.status_code,
            content={"detail": e.detail}
        )
    except Exception as e:
        logger.exception(f"[MIDDLEWARE] ❌ Unexpected middleware error: {e}")
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal authorization error"}
        )
