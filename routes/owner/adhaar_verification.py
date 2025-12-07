from datetime import date
import re

from fastapi import FastAPI, Depends, HTTPException, APIRouter, Query
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session, sessionmaker, joinedload
from models import (
    Base, Customer, Loan, LoanStatus, LoanSchedule, ScheduleStatus,
    Finance, Address, Vehicle, Attachment
)
from database import get_db


router = APIRouter(prefix="/aadhaar", tags=["Trends"])


def _build_fraud_response(
    customers: list[Customer],
    db: Session,
    missing_customer_msg: str = "No customer found for this identifier",
    missing_loan_msg: str = "No loans for this identifier",
    vehicle_identifier: str | None = None,
) -> dict:
    if not customers:
        raise HTTPException(404, detail=missing_customer_msg)

    customer_ids = [c.customer_id for c in customers]

    loans = (
        db.query(Loan)
        .options(
            joinedload(Loan.customer)
            .joinedload(Customer.vehicles)
            .joinedload(Vehicle.photo),
            joinedload(Loan.customer)
            .joinedload(Customer.finance)
            .joinedload(Finance.address),
        )
        .filter(Loan.customer_id.in_(customer_ids))
        .all()
    )
    if not loans:
        raise HTTPException(404, detail=missing_loan_msg)

    finance_names: set[str] = set()
    active_vehicle_loans = 0

    if vehicle_identifier:
        filtered_loans: list[Loan] = []
        for loan in loans:
            cust = loan.customer
            if not cust or not cust.vehicles:
                continue
            for veh in cust.vehicles:
                reg_no = veh.registration_no or ""
                if _sanitize_vehicle_identifier(reg_no) == vehicle_identifier:
                    filtered_loans.append(loan)
                    if cust.finance and cust.finance.name:
                        finance_names.add(cust.finance.name)
                    if loan.status == LoanStatus.active:
                        active_vehicle_loans += 1
                    break

        loans = filtered_loans

    if not loans:
        raise HTTPException(404, detail=missing_loan_msg)

    closed_count = sum(l.status == LoanStatus.closed for l in loans)
    dashboard = {
        "total_loans": max(0, len(loans) - closed_count),
        "active": sum(l.status == LoanStatus.active for l in loans),
        "closed": closed_count,
        "seized": sum(l.status == LoanStatus.seized for l in loans),
        "mortgaged": sum(l.status == LoanStatus.mortgaged for l in loans),
    }

    advisories: list[str] = []
    flags: dict[str, bool] = {}

    if vehicle_identifier and active_vehicle_loans > 1:
        advisories.append(
            "Multiple active loans found for this vehicle — do not approve new financing."
        )
        flags["multiple_active_loans"] = True
    if vehicle_identifier and len(finance_names) > 1:
        advisories.append(
            "This vehicle is currently financed with multiple lenders concurrently."
        )

    loan_data: dict[str, list[dict]] = {}

    today = date.today()
    wanted_statuses = (
        LoanStatus.active,
        LoanStatus.seized,
        LoanStatus.mortgaged,
    )

    for status in wanted_statuses:
        rows = []
        for loan in (l for l in loans if l.status == status):
            next_due = (
                db.query(LoanSchedule)
                .filter(
                    LoanSchedule.loan_id == loan.loan_id,
                )
                .first()
            )
            total_due = (
                float(next_due.principal_due + next_due.interest_due)
                if next_due
                else 0.0
            )
            pending_cnt = (
                db.query(func.count(LoanSchedule.schedule_id))
                .filter(
                    LoanSchedule.loan_id == loan.loan_id,
                    LoanSchedule.status.in_([ScheduleStatus.pending]),
                    LoanSchedule.due_date <= today,
                )
                .scalar()
            )

            cust = loan.customer
            if vehicle_identifier:
                veh = None
                if cust.vehicles:
                    for cv in cust.vehicles:
                        reg_no = cv.registration_no or ""
                        if _sanitize_vehicle_identifier(reg_no) == vehicle_identifier:
                            veh = cv
                            break
                if veh is None and cust.vehicles:
                    veh = cust.vehicles[0]
            else:
                veh = cust.vehicles[0] if cust.vehicles else None
            addr = cust.finance.address if cust.finance and cust.finance.address else None

            rows.append(
                {
                    "loan_id": loan.loan_id,
                    "loan_amount": float(loan.loan_amount),
                    "total_due": total_due,
                    "pending_count": pending_cnt,
                    "customer_id": cust.customer_id,
                    "customer_name": cust.full_name,
                    "vehicle_no": veh.registration_no if veh else None,
                    "finance_loc": (
                        f"{addr.line1 or ''}, {addr.line2 or ''}, "
                        f"{addr.city or ''}".strip(", ")
                    )
                    if addr
                    else None,
                }
            )
        if rows:
            loan_data[status.value] = rows

    response_payload = {
        "dashboard": dashboard,
        "loan_data": loan_data,
    }

    if advisories:
        response_payload["advisories"] = advisories
    if flags:
        response_payload["flags"] = flags

    return {"status": 200, "data": response_payload}


def _get_customers_by_aadhaar(identifier: str, db: Session) -> list[Customer]:
    return (
        db.query(Customer)
        .options(
            joinedload(Customer.finance).joinedload(Finance.address),
            joinedload(Customer.vehicles),
            joinedload(Customer.photo),
        )
        .filter(Customer.aadhaar == identifier)
        .all()
    )


def _sanitize_vehicle_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _sanitize_vehicle_column(column):
    sanitized = func.lower(column)
    for char in [" ", "-", "_", "/", ".", ":", "+", "#", "@", "(", ")"]:
        sanitized = func.replace(sanitized, char, "")
    return sanitized


def _get_customers_by_vehicle(identifier: str, db: Session) -> list[Customer]:
    cleaned_identifier = _sanitize_vehicle_identifier(identifier)
    if not cleaned_identifier:
        return []

    base_query = (
        db.query(Vehicle)
        .options(
            joinedload(Vehicle.customer)
            .joinedload(Customer.finance)
            .joinedload(Finance.address),
            joinedload(Vehicle.customer).joinedload(Customer.vehicles),
            joinedload(Vehicle.customer).joinedload(Customer.photo),
        )
    )

    vehicles = (
        base_query.filter(
            _sanitize_vehicle_column(Vehicle.registration_no) == cleaned_identifier
        ).all()
    )

    if not vehicles:
        like_pattern = f"%{cleaned_identifier}%"
        vehicles = base_query.filter(
            _sanitize_vehicle_column(Vehicle.registration_no).like(like_pattern)
        ).all()

    customers: dict[int, Customer] = {}
    for vehicle in vehicles:
        if vehicle.customer:
            customers[vehicle.customer.customer_id] = vehicle.customer

    return list(customers.values())


@router.get("/check_frauds")
async def loan_dashboard(aadhaar: str, db: Session = Depends(get_db)):

    try:

        customers = _get_customers_by_aadhaar(aadhaar, db)

        return _build_fraud_response(
            customers,
            db,
            missing_customer_msg="No customer found for this Aadhaar",
            missing_loan_msg="No loans for this Aadhaar",
        )
    
    except HTTPException:
        raise
    
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"{e}")


@router.get("/check_frauds_v2")
async def loan_dashboard_v2(
    search_type: str = Query("aadhaar", alias="searchType"),
    identifier: str = Query(...),
    db: Session = Depends(get_db),
):

    normalized_type = search_type.lower()

    if normalized_type not in {"aadhaar", "vehicle"}:
        raise HTTPException(status_code=400, detail="Unsupported search type")

    identifier_value = (
        identifier if normalized_type == "aadhaar" else _sanitize_vehicle_identifier(identifier)
    )

    try:
        if normalized_type == "aadhaar":
            customers = _get_customers_by_aadhaar(identifier_value, db)
            response = _build_fraud_response(
                customers,
                db,
                missing_customer_msg="No customer found for this Aadhaar",
                missing_loan_msg="No loans for this Aadhaar",
            )
        else:
            customers = _get_customers_by_vehicle(identifier, db)
            response = _build_fraud_response(
                customers,
                db,
                missing_customer_msg="No customer found for this vehicle",
                missing_loan_msg="No loans for this vehicle",
                vehicle_identifier=identifier_value,
            )

        response["search"] = {
            "type": normalized_type,
            "identifier": identifier_value,
        }
        return response

    except HTTPException as exc:
        return {
            "status": exc.status_code,
            "message": exc.detail,
            "search": {
                "type": normalized_type,
                "identifier": identifier_value,
            },
        }

    except Exception as e:
        raise HTTPException(status_code=400, detail=f"{e}")


