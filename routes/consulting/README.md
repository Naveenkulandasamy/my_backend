# Consulting Business Mode APIs

This folder contains all backend APIs for the **Consulting Business Mode**.

## Overview

When an owner switches to "consulting" mode, they access a completely different set of features:

### Finance Mode (Existing)
- Loan management (HP/loans)
- Due collections
- Interest/penalty tracking
- Loan closure
- Customer ledger

### Consulting Mode (New)
- Vehicle inventory management
- Buy/sell vehicle transactions
- Adhaar verification services
- Consulting-specific ledger
- Vehicle-specific trends

## API Structure

### Created Files:

1. **`business_mode.py`** - Business mode management
   - `GET /business-mode/get` - Get current mode
   - `POST /business-mode/update` - Switch modes
   - `GET /business-mode/check-by-finance` - Check mode by finance_id

2. **`home_dashboard.py`** - Consulting home dashboard
   - `GET /consulting/home/dashboard` - Get consulting dashboard data

3. **`show_all_vehicles.py`** - Vehicle inventory listing
   - `GET /consulting/vehicles/list` - List all vehicles
   - `GET /consulting/vehicles/details/{vehicle_id}` - Get vehicle details

### TODO Files (To be created):

4. **`vehicle_transactions.py`** - Buy/sell operations
5. **`adhaar_verification.py`** - Adhaar services
6. **`consulting_ledger.py`** - Consulting-specific ledger
7. **`consulting_trends.py`** - Consulting metrics and trends
8. **`vehicle_inventory.py`** - Add/edit/delete vehicles

## Database Models Needed

The following models need to be created in `models.py`:

1. **`VehicleInventory`** - Stores vehicle details
2. **`VehicleTransaction`** - Buy/sell records
3. **`ConsultingRollup`** - Daily rollup for metrics
4. **`AdhaarVerification`** - Verification requests/results

## Integration Steps

### 1. Register Routes in `main.py`:

```python
from routes.consulting import business_mode, home_dashboard, show_all_vehicles

app.include_router(business_mode.router)
app.include_router(home_dashboard.router)
app.include_router(show_all_vehicles.router)
```

### 2. Run Migration:

```bash
alembic upgrade head
```

This creates the `owner_business_mode` table.

### 3. Frontend Integration:

- Call `/business-mode/get` on app load
- Based on response, show finance or consulting tabs
- Switch modes using `/business-mode/update`

## Mode Switching Flow

```
1. User opens app → Check mode via `/business-mode/check-by-finance`
2. If finance mode → Show: Home | Loans | Ledger | Trends
3. If consulting mode → Show: Home | Vehicles | Adhaar | Ledger | Trends
4. User toggles switch → POST to `/business-mode/update`
5. App refreshes and shows new tab structure
```

## Next Steps

1. ✅ Create `OwnerBusinessMode` model
2. ✅ Create business mode API
3. ✅ Create consulting home dashboard skeleton
4. ✅ Create vehicles list skeleton
5. ⏳ Create vehicle models
6. ⏳ Implement vehicle transactions
7. ⏳ Implement adhaar verification
8. ⏳ Register routes in main.py
9. ⏳ Frontend integration
