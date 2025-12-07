"""
Finance Authorization Middleware Utilities

Provides reusable dependencies and helpers to ensure that authenticated
users can access data only for finance accounts they are associated with.
"""
from typing import Optional, Callable, Awaitable, Any

from fastapi import Depends, HTTPException, Query, Request
from jose import JWTError, ExpiredSignatureError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import get_db
from models import AuthUser
from utils.security import SECRET_KEY, ALGORITHM


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization header",
        )

    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization header format",
        )
    return parts[1]


def _decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except ExpiredSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Token has expired. Please login again.",
        )
    except JWTError as exc:
        raise HTTPException(
            status_code=401,
            detail=f"Invalid token: {exc}",
        )


def _allowed_finance_ids(user: AuthUser) -> set[int]:
    allowed: set[int] = set()
    for bucket in (user.owner_ids, user.partner_ids, user.office_ids, user.customer_ids):
        if not bucket:
            continue
        allowed.update(int(fid) for fid in bucket if fid is not None)
    return allowed


async def verify_finance_access(
    finance_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> int:
    """
    Verify that the authenticated caller has access to the supplied finance id.
    """
    token = _extract_token(request)
    payload = _decode_token(token)

    phone_no = payload.get("sub")
    if not phone_no:
        raise HTTPException(
            status_code=401,
            detail="Invalid token payload: missing user identifier",
        )

    user: Optional[AuthUser] = db.scalar(
        select(AuthUser).where(AuthUser.phone_no == str(phone_no))
    )
    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    allowed_ids = _allowed_finance_ids(user)
    if finance_id not in allowed_ids:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied for finance_id={finance_id}",
        )

    # Optional: extra safeguard to ensure caller is using token minted for same finance.
    token_finance_id = payload.get("fid")
    if token_finance_id is not None and int(token_finance_id) != int(finance_id):
        raise HTTPException(
            status_code=403,
            detail="Token is not valid for the requested finance account",
        )

    return finance_id


async def verify_finance_access_query(
    request: Request,
    finance_id: int = Query(..., description="Finance / tenant ID"),
    db: Session = Depends(get_db),
) -> int:
    """
    FastAPI dependency for endpoints receiving finance_id as query parameter.
    """
    return await verify_finance_access(finance_id, request, db)


def finance_body_validator(
    extractor: Callable[[Any], Optional[int]],
) -> Callable[..., Awaitable[int]]:
    """
    Factory that produces a dependency validating finance access for body payloads.
    The extractor receives the already-parsed body object and returns the finance id.
    """

    async def _validator(
        request: Request,
        payload: Any,
        db: Session = Depends(get_db),
    ) -> int:
        finance_id = extractor(payload)
        if finance_id is None:
            raise HTTPException(
                status_code=400,
                detail="Missing finance identifier in request body",
            )
        return await verify_finance_access(finance_id, request, db)

    return _validator
