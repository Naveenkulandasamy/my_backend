"""
ENHANCED Global Finance Authorization Middleware
Validates finance_id access even when derived from loan_id, customer_id, schedule_id, etc.

This addresses the blind spot where endpoints take indirect IDs but don't explicitly
require finance_id in the request.

Author: Security Audit & Enhanced Implementation
Date: 2025-01-15 (v2)
"""
import json
import logging
from typing import Optional, Tuple
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from jose import jwt, JWTError
from sqlalchemy import select

from database import SessionLocal
from models import AuthUser, Loan, Customer, LoanSchedule, Deposit, Investment, DueReminder
from utils.security import SECRET_KEY, ALGORITHM

# Setup logger
logger = logging.getLogger("middleware.enhanced_finance_auth")


async def extract_direct_finance_id(request: Request) -> Optional[int]:
    """Extract finance_id directly from query params, body, or path params"""
    path = request.url.path
    method = request.method

    logger.info(f"[DEBUG-EXTRACT] ========== EXTRACTING FINANCE_ID ==========")
    logger.info(f"[DEBUG-EXTRACT] Path: {path}, Method: {method}")

    # Try query params
    finance_id = request.query_params.get("finance_id")
    logger.info(f"[DEBUG-EXTRACT] Query params finance_id: {finance_id}")
    if finance_id:
        try:
            result = int(finance_id)
            logger.info(f"[DEBUG-EXTRACT] ✅ Found finance_id={result} in QUERY PARAMS")
            return result
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid finance_id in query params")

    # Try path parameters (e.g., /settings/{finance_id}/{device_id})
    import re

    # EXCLUSION LIST: Paths that use other ID types (not finance_id) in path params
    # These should NOT extract finance_id from path
    path_exclusions = [
        r'/deposits/details/\d+',           # /deposits/details/{deposit_id}
        r'/deposits/edit/\d+',              # /deposits/edit/{deposit_id}
        r'/deposits/delete',                # /deposits/delete (uses deposit_id in query)
        r'/deposits/\d+/interest/',         # /deposits/{deposit_id}/interest/*
        r'/deposits/\d+/close',             # /deposits/{deposit_id}/close
        r'/investments/edit/\d+',           # /investments/edit/{investment_id}
        r'/investments/delete',             # /investments/delete (uses investment_id in query)
        r'/pending_dues/edit_reminder/\d+', # /pending_dues/edit_reminder/{reminder_id}
        r'/pending_dues/delete_reminder/\d+', # /pending_dues/delete_reminder/{reminder_id}
        r'/ledger/group_summary',           # /ledger/group_summary (uses txn_group, not finance_id in path)
        # Add other endpoints here that use non-finance_id path params
    ]

    # Check if path should be excluded from path-based finance_id extraction
    path_excluded = False
    for exclusion in path_exclusions:
        if re.search(exclusion, path):
            logger.info(f"[DEBUG-EXTRACT] Path excluded by pattern: {exclusion}")
            path_excluded = True
            break

    if not path_excluded:
        # Not excluded, try path-based extraction
        # Look for numeric path segments that represent finance_id
        # Strategy: Match endpoints with /{digits} patterns
        path_patterns = [
            # Specific known patterns
            r'/get/(\d+)',  # /location/get/{finance_id}
            r'/tickets/(\d+)',  # /support/tickets/{finance_id}
            r'/remove_authentication/(\d+)',  # /pin_auth/remove_authentication/{finance_id}
            r'/settings/(\d+)/([^/]+)',  # /pin_auth/settings/{finance_id}/{device_id}
            r'/check_pin_status/(\d+)/([^/]+)',  # /pin_auth/check_pin_status/{finance_id}/{device_id}
            r'/biometric_status/(\d+)/([^/]+)',  # /pin_auth/biometric_status/{finance_id}/{device_id}
            r'/check_biometric_status/(\d+)/([^/]+)',  # /pin_auth/check_biometric_status/{finance_id}/{device_id}

            # Generic patterns (applied last to avoid false positives)
            r'/([^/]+)/(\d+)/?$',  # /endpoint/{finance_id}
            r'/([^/]+)/(\d+)/([^/]+)',  # /endpoint/{finance_id}/something
        ]

        for pattern in path_patterns:
            match = re.search(pattern, path)
            if match:
                logger.info(f"[DEBUG-EXTRACT] ⚠️ PATH PATTERN MATCHED: {pattern}")
                logger.info(f"[DEBUG-EXTRACT] ⚠️ Match groups: {match.groups()}")
                # The finance_id is typically in the first or second capture group that's a digit
                for group in match.groups():
                    if group and group.isdigit():
                        finance_id = int(group)
                        logger.info(f"[DEBUG-EXTRACT] ✅ Found finance_id={finance_id} in PATH via pattern: {pattern}")
                        return finance_id
                break  # Stop after first pattern match to avoid duplicate processing

    # Try body for POST/PUT/PATCH
    if method in ["POST", "PUT", "PATCH", "DELETE"]:
        logger.info(f"[DEBUG-EXTRACT] Checking request body for finance_id...")
        try:
            body_bytes = await request.body()
            if body_bytes:
                body = json.loads(body_bytes)
                logger.info(f"[DEBUG-EXTRACT] Body keys: {list(body.keys())}")

                # Re-create request with cached body
                async def receive():
                    return {"type": "http.request", "body": body_bytes}
                request._receive = receive

                finance_id = body.get("finance_id")
                logger.info(f"[DEBUG-EXTRACT] Body finance_id value: {finance_id}, type: {type(finance_id)}")
                if finance_id:
                    try:
                        result = int(finance_id)
                        logger.info(f"[DEBUG-EXTRACT] ✅ Found finance_id={result} in BODY")
                        return result
                    except (TypeError, ValueError):
                        raise HTTPException(status_code=400, detail="Invalid finance_id in body")
            else:
                logger.info(f"[DEBUG-EXTRACT] Body is empty")
        except json.JSONDecodeError:
            logger.info(f"[DEBUG-EXTRACT] Body is not JSON")
            pass
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"[ENHANCED-MIDDLEWARE] Error extracting finance_id from body: {e}")

    logger.info(f"[DEBUG-EXTRACT] No finance_id found anywhere")
    return None


async def extract_indirect_finance_id(request: Request) -> Optional[Tuple[int, str]]:
    """
    Extract finance_id by deriving it from other IDs (loan_id, customer_id, schedule_id)
    Returns: (finance_id, id_type) or (None, None)
    """
    db = SessionLocal()
    try:
        # Check for loan_id
        loan_id = request.query_params.get("loan_id")
        if loan_id:
            try:
                loan_id_int = int(loan_id)

                loan = db.scalar(select(Loan).where(Loan.loan_id == loan_id_int))
                if loan and loan.customer:
                    finance_id = loan.customer.finance_id
                    return (finance_id, f"loan_id:{loan_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid loan_id: {loan_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from loan_id: {e}")

        # Check for customer_id
        customer_id = request.query_params.get("customer_id")
        if customer_id:
            try:
                customer_id_int = int(customer_id)

                customer = db.scalar(select(Customer).where(Customer.customer_id == customer_id_int))
                if customer:
                    finance_id = customer.finance_id
                    return (finance_id, f"customer_id:{customer_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid customer_id: {customer_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from customer_id: {e}")

        # Check for schedule_id
        schedule_id = request.query_params.get("schedule_id")
        if schedule_id:
            try:
                schedule_id_int = int(schedule_id)

                schedule = db.scalar(
                    select(LoanSchedule)
                    .join(Loan)
                    .join(Customer)
                    .where(LoanSchedule.schedule_id == schedule_id_int)
                )
                if schedule and schedule.loan and schedule.loan.customer:
                    finance_id = schedule.loan.customer.finance_id
                    return (finance_id, f"schedule_id:{schedule_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid schedule_id: {schedule_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from schedule_id: {e}")

        # Check for deposit_id in path or query params
        import re
        path = request.url.path
        deposit_id = None

        # Try to extract from path (e.g., /deposits/details/{deposit_id})
        deposit_path_match = re.search(r'/deposits/(?:details|edit|delete|close|(\d+))/(\d+)', path)
        if deposit_path_match:
            # Get the last group which should be deposit_id
            groups = [g for g in deposit_path_match.groups() if g and g.isdigit()]
            if groups:
                deposit_id = groups[-1]

        # Also try query params
        if not deposit_id:
            deposit_id = request.query_params.get("deposit_id")

        if deposit_id:
            try:
                deposit_id_int = int(deposit_id)

                deposit = db.scalar(select(Deposit).where(Deposit.id == deposit_id_int))
                if deposit:
                    finance_id = deposit.finance_id
                    return (finance_id, f"deposit_id:{deposit_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid deposit_id: {deposit_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from deposit_id: {e}")

        # Check for investment_id in path or query params
        investment_id = None

        # Try to extract from path (e.g., /investments/edit/{investment_id})
        investment_path_match = re.search(r'/investments/(?:edit|delete)/(\d+)', path)
        if investment_path_match:
            investment_id = investment_path_match.group(1)

        # Also try query params
        if not investment_id:
            investment_id = request.query_params.get("investment_id")

        if investment_id:
            try:
                investment_id_int = int(investment_id)

                investment = db.scalar(select(Investment).where(Investment.id == investment_id_int))
                if investment:
                    finance_id = investment.finance_id
                    return (finance_id, f"investment_id:{investment_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid investment_id: {investment_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from investment_id: {e}")

        # Check for reminder_id in path or query params
        reminder_id = None

        # Try to extract from path (e.g., /pending_dues/edit_reminder/{reminder_id})
        reminder_path_match = re.search(r'/pending_dues/(?:edit_reminder|delete_reminder)/(\d+)', path)
        if reminder_path_match:
            reminder_id = reminder_path_match.group(1)

        # Also try query params
        if not reminder_id:
            reminder_id = request.query_params.get("reminder_id")

        if reminder_id:
            try:
                reminder_id_int = int(reminder_id)

                reminder = db.scalar(select(DueReminder).where(DueReminder.reminder_id == reminder_id_int))
                if reminder:
                    finance_id = reminder.finance_id
                    return (finance_id, f"reminder_id:{reminder_id_int}")
            except (TypeError, ValueError) as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Invalid reminder_id: {reminder_id}, error: {e}")
            except Exception as e:
                logger.error(f"[ENHANCED-MIDDLEWARE] Error deriving finance_id from reminder_id: {e}")

        return (None, None)

    finally:
        db.close()


async def validate_finance_access(finance_id: int, token: str, phone_no: str, id_source: str = "direct") -> None:
    """Validate that the user has access to the given finance_id"""
    db = SessionLocal()
    try:
        user = db.scalar(select(AuthUser).where(AuthUser.phone_no == str(phone_no)))
        if not user:
            logger.error(f"[ENHANCED-MIDDLEWARE] ❌ User not found: phone={phone_no}")
            raise HTTPException(status_code=401, detail="User not found")

        # Collect allowed finance_ids
        allowed_ids = set()
        if user.owner_ids:
            allowed_ids.update(int(fid) for fid in user.owner_ids if fid is not None)
        if user.partner_ids:
            allowed_ids.update(int(fid) for fid in user.partner_ids if fid is not None)
        if user.office_ids:
            allowed_ids.update(int(fid) for fid in user.office_ids if fid is not None)
        if user.customer_ids:
            allowed_ids.update(int(fid) for fid in user.customer_ids if fid is not None)

        # Validate
        if finance_id not in allowed_ids:
            logger.error(
                f"[ENHANCED-MIDDLEWARE] ❌ UNAUTHORIZED ACCESS ATTEMPT via {id_source}: "
                f"user={phone_no} tried to access finance_id={finance_id}, "
                f"but only has access to {allowed_ids}"
            )
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: You don't have permission for finance_id={finance_id}"
            )

    finally:
        db.close()


async def enhanced_finance_auth_middleware(request: Request, call_next):
    """
    Enhanced middleware that validates finance_id access for owner routes.
    Handles both direct finance_id and derived finance_id (from loan_id, etc.)
    """
    path = request.url.path
    method = request.method

    # DEBUG: Log every request for troubleshooting
    logger.info(f"[DEBUG-MIDDLEWARE] ========== REQUEST ==========")
    logger.info(f"[DEBUG-MIDDLEWARE] Method: {method}, Path: {path}")
    logger.info(f"[DEBUG-MIDDLEWARE] Query params: {dict(request.query_params)}")
    logger.info(f"[DEBUG-MIDDLEWARE] Full URL: {request.url}")



    # Protected route prefixes - COMPREHENSIVE LIST
    PROTECTED_PREFIXES = [
        # Core owner routes
        "/home", "/loan_list", "/create_loan", "/financial_data",
        "/ledger", "/expenses", "/deposits", "/investments",

        # Consulting mode (same finance scoping required)
        "/consulting", "/business-mode",

        # Billing and dues
        "/billing", "/add_billing", "/bulk_billing", "/pending_dues", "/update_dues",

        # Customer and loans
        "/customer", "/loans", "/loan_schedule", "/loan_due_card", "/loan_client_data",

        # Search and admin
        "/admin", "/search", "/search_customers", "/loan_closure",

        # Profile and settings
        "/edit_profile", "/myprofile", "/pin_auth",

        # Financial tools
        "/trends", "/financials", "/overall_financials",
        "/amount_in_hand", "/amount_in_hand_v2", "/update_amountinhand",

        # Assets and documents
        "/auto_consulting", "/upload_pics", "/pics",
        "/vehicles", "/vehicle_sharing", "/seizing", "/seizing_card_sharing",

        # Verification
        "/aadhaar", "/adhaar_verification",

        # Owner subpaths
        "/owner/location", "/owner/attendance", "/owner/support",
        "/owner/notifications",
    ]

    # NOTE: /finance/register and /finance/add-finance are NOT protected by middleware
    # They handle auth internally and generate new tokens after successful operations

    # Check if protected
    is_protected = any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES)

    if not is_protected:
        return await call_next(request)


    # Skip health/root
    if path in ["/health", "/"]:
        return await call_next(request)

    # Extract finance_id (direct or indirect)
    finance_id = None
    id_source = "none"

    try:
        # Try direct finance_id first
        logger.info(f"[DEBUG-MIDDLEWARE] Attempting to extract direct finance_id...")
        finance_id = await extract_direct_finance_id(request)
        if finance_id:
            id_source = "direct:finance_id"
            logger.info(f"[DEBUG-MIDDLEWARE] ✅ Extracted finance_id={finance_id} via {id_source}")
        else:
            # Try to derive from other IDs
            logger.info(f"[DEBUG-MIDDLEWARE] No direct finance_id, trying indirect extraction...")
            finance_id, id_source = await extract_indirect_finance_id(request)

            if not finance_id:
                logger.info(f"[DEBUG-MIDDLEWARE] No finance_id found, skipping validation")
                return await call_next(request)
            else:
                logger.info(f"[DEBUG-MIDDLEWARE] ✅ Extracted finance_id={finance_id} via {id_source}")

    except HTTPException as e:
        logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Failed to extract finance_id: {e.detail}")
        return JSONResponse(status_code=e.status_code, content={"detail": e.detail})

    # Validate authorization
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Missing Authorization header")
        return JSONResponse(status_code=401, content={"detail": "Missing Authorization header"})

    try:
        # Extract token
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Invalid authorization header format")
            return JSONResponse(status_code=401, content={"detail": "Invalid authorization header format"})

        token = parts[1]

        # Decode token
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            phone_no = payload.get("sub")

            if not phone_no:
                logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Invalid token payload")
                raise HTTPException(status_code=401, detail="Invalid token payload")


        except jwt.ExpiredSignatureError:
            logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Token expired")
            return JSONResponse(status_code=401, content={"detail": "Token expired"})
        except JWTError as e:
            logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Invalid token: {e}")
            return JSONResponse(status_code=401, content={"detail": "Invalid token"})

        # Validate access
        await validate_finance_access(finance_id, token, phone_no, id_source)


        return await call_next(request)

    except HTTPException as e:
        logger.error(f"[ENHANCED-MIDDLEWARE] ❌ Authorization failed: {e.detail}")
       
        return JSONResponse(status_code=e.status_code, content={"detail": e.detail})
    except Exception as e:
        logger.exception(f"[ENHANCED-MIDDLEWARE] ❌ Unexpected error: {e}")
        return JSONResponse(status_code=500, content={"detail": "Internal authorization error"})
