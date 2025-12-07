"""
Integration file for adding notification system to existing FastAPI app
Add these imports and routes to your main.py file
"""

# =====================================================
# ADD THESE IMPORTS TO YOUR main.py
# =====================================================

# Add to existing imports
from app.routes.notifications import router as notification_router
from app.models.notifications import ExpoToken, NotificationSettings, NotificationLog, NotificationReceipt

# =====================================================
# ADD THIS ROUTE INCLUSION TO YOUR APP
# =====================================================

# Add this line where you include other routers
# app.include_router(notification_router, prefix="/api/v1")

# =====================================================
# DATABASE MIGRATION SCRIPT
# =====================================================

def create_notification_tables():
    """
    Function to create notification tables
    Run this once to set up the database
    """
    from app.database import engine
    from app.models.notifications import Base

    # Create all notification tables
    Base.metadata.create_all(bind=engine)
    print("✅ Notification tables created successfully")

# =====================================================
# COMPLETE main.py EXAMPLE
# =====================================================

"""
Here's how your main.py should look after integration:

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Existing imports
from app.routes.auth import router as auth_router
from app.routes.billing import router as billing_router
# ... other existing routers

# NEW: Add notification imports
from app.routes.notifications import router as notification_router
from app.models.notifications import ExpoToken, NotificationSettings, NotificationLog, NotificationReceipt

app = FastAPI(title="Finance API", version="1.0.0")

# CORS setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include existing routers
app.include_router(auth_router, prefix="/api/v1")
app.include_router(billing_router, prefix="/api/v1")
# ... other existing routers

# NEW: Include notification router
app.include_router(notification_router, prefix="/api/v1")

@app.get("/")
def read_root():
    return {"message": "Finance API with Notifications"}

if __name__ == "__main__":
    import uvicorn

    # Create notification tables on startup
    from app.main_notification_integration import create_notification_tables
    create_notification_tables()

    uvicorn.run(app, host="0.0.0.0", port=8000)
"""