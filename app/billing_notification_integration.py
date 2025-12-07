"""
Integration code for adding notification logic to billing API
Add this code to your existing billing route
"""

# =====================================================
# ADD THESE IMPORTS TO YOUR BILLING ROUTE FILE
# =====================================================

from datetime import date
from app.routes.notifications import send_bill_notification
import logging

# Setup logging
logger = logging.getLogger(__name__)

# =====================================================
# EXAMPLE: INTEGRATE WITH ADD_BILLING ENDPOINT
# =====================================================

"""
Here's how to integrate notification sending with your add_billing endpoint:

@router.post("/add_billing")
async def add_billing(
    billing_data: BillingCreate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    try:
        # ===== EXISTING BILLING LOGIC =====
        # Your existing code for creating billing record

        # Example billing creation (adapt to your existing code)
        new_billing = Billing(
            finance_id=billing_data.finance_id,
            customer_id=billing_data.customer_id,
            bill_amount=billing_data.bill_amount,
            penalty_amount=billing_data.penalty_amount or 0,
            collection_date=billing_data.collection_date or date.today(),
            collected_by=current_user.get("name", "Unknown"),
            created_by_user_id=current_user.get("user_id"),
            # ... other fields
        )

        db.add(new_billing)
        db.commit()
        db.refresh(new_billing)

        logger.info(f"✅ Billing record created: {new_billing.id}")

        # ===== NEW: NOTIFICATION LOGIC =====

        # Check if billing is for today's date and user is office role
        is_today = billing_data.collection_date == date.today() if billing_data.collection_date else True
        user_role = current_user.get("role", "").lower()

        print(f"🔔 NOTIFICATION CHECK:")
        print(f"   Collection Date: {billing_data.collection_date}")
        print(f"   Is Today: {is_today}")
        print(f"   User Role: {user_role}")
        print(f"   Finance ID: {billing_data.finance_id}")
        print(f"   Customer ID: {billing_data.customer_id}")
        print(f"   Bill Amount: ₹{billing_data.bill_amount}")
        print(f"   Penalty Amount: ₹{billing_data.penalty_amount or 0}")

        if is_today and user_role == "office":
            print(f"✅ Conditions met - Sending notification...")

            # Send notification asynchronously
            notification_result = await send_bill_notification(
                finance_id=billing_data.finance_id,
                customer_id=billing_data.customer_id,
                bill_amount=billing_data.bill_amount,
                penalty_amount=billing_data.penalty_amount or 0,
                collected_by=current_user.get("name", "Office Staff"),
                current_user_role=user_role,
                db=db
            )

            print(f"📱 NOTIFICATION RESULT:")
            print(f"   Status: {notification_result.get('status')}")
            print(f"   Message: {notification_result.get('message')}")
            if notification_result.get('details'):
                details = notification_result['details']
                print(f"   Finance: {details.get('finance_name')}")
                print(f"   Customer: {details.get('customer_name')}")
                print(f"   Total Amount: ₹{details.get('total_amount')}")
                print(f"   Devices Notified: {details.get('total_devices')}")
                print(f"   Successful Sends: {details.get('successful_sends')}")
        else:
            print(f"❌ Skipping notification:")
            if not is_today:
                print(f"   Reason: Collection date is not today")
            if user_role != "office":
                print(f"   Reason: User role '{user_role}' is not 'office'")

        return {
            "status_code": 200,
            "message": "Billing record created successfully",
            "data": {
                "billing_id": new_billing.id,
                "notification_sent": is_today and user_role == "office"
            }
        }

    except Exception as e:
        logger.error(f"❌ Error in add_billing: {str(e)}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create billing record: {str(e)}"
        )
"""

# =====================================================
# STEP-BY-STEP NOTIFICATION PROCESS
# =====================================================

async def detailed_billing_notification_process(
    finance_id: int,
    customer_id: int,
    bill_amount: float,
    penalty_amount: float,
    collected_by: str,
    current_user_role: str,
    db
):
    """
    Detailed step-by-step notification process with extensive logging
    Use this function if you want to see every step of the notification process
    """

    print(f"\\n" + "="*60)
    print(f"🔔 STARTING NOTIFICATION PROCESS")
    print(f"="*60)

    # Step 1: Validate inputs
    print(f"📋 STEP 1: VALIDATING INPUTS")
    print(f"   Finance ID: {finance_id}")
    print(f"   Customer ID: {customer_id}")
    print(f"   Bill Amount: ₹{bill_amount:,.2f}")
    print(f"   Penalty Amount: ₹{penalty_amount:,.2f}")
    print(f"   Collected By: {collected_by}")
    print(f"   User Role: {current_user_role}")

    if current_user_role != "office":
        print(f"❌ STOPPING: Only office role can trigger notifications")
        return {"status": "skipped", "reason": "User role is not office"}

    # Step 2: Get finance details
    print(f"\\n📋 STEP 2: FETCHING FINANCE DETAILS")
    from app.models.finance import Finance
    finance = db.query(Finance).filter(Finance.id == finance_id).first()
    if not finance:
        print(f"❌ STOPPING: Finance not found")
        return {"status": "error", "message": "Finance not found"}
    print(f"   Finance Name: {finance.name}")

    # Step 3: Get customer details
    print(f"\\n📋 STEP 3: FETCHING CUSTOMER DETAILS")
    from app.models.customer import Customer
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        print(f"❌ STOPPING: Customer not found")
        return {"status": "error", "message": "Customer not found"}
    print(f"   Customer Name: {customer.name}")
    print(f"   HP ID: {customer.hp_id or 'N/A'}")

    # Step 4: Find owner tokens
    print(f"\\n📋 STEP 4: FINDING OWNER TOKENS")
    from app.models.notifications import ExpoToken
    tokens = db.query(ExpoToken).filter(
        ExpoToken.finance_id == finance_id,
        ExpoToken.role == "owner",
        ExpoToken.is_active == True,
        ExpoToken.is_logged_in == True
    ).all()

    print(f"   Total Active Owner Tokens: {len(tokens)}")
    for i, token in enumerate(tokens, 1):
        print(f"   Token {i}: {token.mobile_number} ({token.device_info.get('platform', 'Unknown')})")

    if not tokens:
        print(f"❌ STOPPING: No active owner tokens found")
        return {"status": "no_tokens", "message": "No active owner tokens found"}

    # Step 5: Check notification settings
    print(f"\\n📋 STEP 5: CHECKING NOTIFICATION SETTINGS")
    from app.models.notifications import NotificationSettings
    settings = db.query(NotificationSettings).filter(
        NotificationSettings.finance_id == finance_id
    ).first()

    if settings:
        print(f"   Notifications Enabled: {settings.notifications_enabled}")
        print(f"   Bill Notifications: {settings.bill_notifications}")

        if not settings.notifications_enabled or not settings.bill_notifications:
            print(f"❌ STOPPING: Notifications are disabled")
            return {"status": "disabled", "message": "Notifications are disabled"}
    else:
        print(f"   No settings found - using defaults (enabled)")

    # Step 6: Prepare notification content
    print(f"\\n📋 STEP 6: PREPARING NOTIFICATION CONTENT")
    total_amount = bill_amount + penalty_amount
    title = f"💰 Payment Collected - {finance.name}"

    body_parts = [
        f"▪️ Customer: {customer.name}",
        f"▪️ HP ID: {customer.hp_id or 'N/A'}",
        f"▪️ Amount: ₹{bill_amount:,.2f}"
    ]

    if penalty_amount > 0:
        body_parts.append(f"▪️ Penalty: ₹{penalty_amount:,.2f}")

    body_parts.extend([
        "━━━━━━━━━━━━━━━━",
        f"💰 Total: ₹{total_amount:,.2f}",
        f"📅 {date.today().strftime('%d/%m/%Y')} | {collected_by}"
    ])

    body = "\n".join(body_parts)

    print(f"   Title: {title}")
    print(f"   Body: {body}")

    # Step 7: Send notifications
    print(f"\\n📋 STEP 7: SENDING NOTIFICATIONS")
    print(f"   Sending to {len(tokens)} devices...")

    # Use the actual notification function
    result = await send_bill_notification(
        finance_id=finance_id,
        customer_id=customer_id,
        bill_amount=bill_amount,
        penalty_amount=penalty_amount,
        collected_by=collected_by,
        current_user_role=current_user_role,
        db=db
    )

    print(f"\\n📋 STEP 8: NOTIFICATION COMPLETE")
    print(f"   Final Status: {result.get('status')}")
    print(f"   Message: {result.get('message')}")
    print(f"="*60)

    return result

# =====================================================
# USAGE EXAMPLE FOR YOUR BILLING ENDPOINT
# =====================================================

"""
To use in your billing endpoint, simply add this after creating the billing record:

# After successfully creating billing record
if billing_data.collection_date == date.today() and current_user.get("role") == "office":
    notification_result = await detailed_billing_notification_process(
        finance_id=billing_data.finance_id,
        customer_id=billing_data.customer_id,
        bill_amount=billing_data.bill_amount,
        penalty_amount=billing_data.penalty_amount or 0,
        collected_by=current_user.get("name", "Office Staff"),
        current_user_role=current_user.get("role"),
        db=db
    )
"""