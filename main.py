from dotenv import load_dotenv
load_dotenv()  # Load environment variables from .env file

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
import redis.asyncio as redis_async
from fastapi_limiter import FastAPILimiter
from middleware.enhanced_finance_auth import enhanced_finance_auth_middleware  # ← UPDATED: Enhanced with indirect ID support
from routes.clients import get_loans
from routes.owner import pin_auth,investments,deposits,seizing_card_sharing,vehicle_sharing,overall_financials,upload_pics,auto_consulting,edit_profile,update_amountinhand,update_dues,expense,loan_closure,search_customers,admin,show_all_loans,loan_client_data,loan_due_card,ledger, loan_financial_data,trends,create_loan,billing,bulk_billing,adhaar_verification,home,pending_dues,brokers,create_loan_v102,broker_commissions
from routes import authentication,register_finance
from routes.consulting import business_mode, home_dashboard, show_all_vehicles, consulting_investments, consulting_ledger, consulting_expense, consulting_deposit, consulting_entities, consulting_trends
from routes.consulting import consulting_overall_financials
from routes.owner.location import location_api
from routes.owner.attendance import attendance_api
from routes.owner.support import support_api
from routes.notifications import router as notifications_router
from routes.owner.notifications import router as owner_notifications_router
from routes.notification_routes import router as new_notifications_router
from routes.app_version import router as app_version_router
import logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logging.getLogger('botocore').setLevel(logging.WARNING)
logging.getLogger('boto3').setLevel(logging.WARNING)
logging.getLogger('middleware.enhanced_finance_auth').setLevel(logging.DEBUG)  # ← Enable DEBUG for middleware

app = FastAPI()

# ============================================================================
# ENHANCED FINANCE AUTHORIZATION MIDDLEWARE (v2)
# Automatically validates that users can only access their own finance data
# NOW SUPPORTS: Direct finance_id + Derived from loan_id/customer_id/schedule_id
# This protects ALL owner endpoints without needing individual changes
# ============================================================================
app.middleware("http")(enhanced_finance_auth_middleware)
logging.info("🔒 Enhanced finance authorization middleware enabled (v2 - with indirect ID support)")
# ============================================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(ledger.router)
app.include_router(investments.router)
app.include_router(deposits.router)
app.include_router(trends.router)
app.include_router(create_loan.router)
app.include_router(billing.router)
app.include_router(bulk_billing.router)
app.include_router(adhaar_verification.router)
app.include_router(home.router)
app.include_router(pending_dues.router)
app.include_router(loan_financial_data.router)
app.include_router(loan_due_card.router)
app.include_router(loan_client_data.router)
app.include_router(show_all_loans.router)
app.include_router(authentication.router)
app.include_router(register_finance.router)
app.include_router(admin.router)
app.include_router(search_customers.router)
app.include_router(loan_closure.router)
app.include_router(expense.router)
app.include_router(update_dues.router)
app.include_router(update_amountinhand.router)
app.include_router(edit_profile.router)
app.include_router(auto_consulting.router)
app.include_router(get_loans.router)
app.include_router(upload_pics.router)
app.include_router(overall_financials.router)
app.include_router(vehicle_sharing.share_router)
app.include_router(seizing_card_sharing.seize_router)
app.include_router(brokers.router)
app.include_router(create_loan_v102.router)
app.include_router(broker_commissions.router)

app.include_router(pin_auth.router)
app.include_router(location_api.router, prefix="/owner/location", tags=["location"])
app.include_router(attendance_api.router, prefix="/owner/attendance", tags=["attendance"])
app.include_router(support_api.router, prefix="/owner/support", tags=["support"])
app.include_router(notifications_router, prefix="/notifications", tags=["notifications"])
app.include_router(owner_notifications_router, prefix="/owner/notifications", tags=["owner-notifications"])
app.include_router(new_notifications_router)
app.include_router(app_version_router)

# Consulting Mode Routes
app.include_router(business_mode.router)
app.include_router(home_dashboard.router)
app.include_router(show_all_vehicles.router)
app.include_router(consulting_investments.router)
app.include_router(consulting_ledger.router)
app.include_router(consulting_expense.router)
app.include_router(consulting_deposit.router)
app.include_router(consulting_entities.router)
app.include_router(consulting_trends.router)
app.include_router(consulting_overall_financials.router)


@app.get("/health")
def health_check():
    return {"status": "ok"}

@app.get("/")
def root():
    return {"status": "ok"}







