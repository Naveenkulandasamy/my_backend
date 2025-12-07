"""
Consulting Business Routes
==========================

This module contains all API routes for the consulting business mode.
When an owner selects "consulting" mode, they manage:
- Vehicle inventory (buy/sell)
- Adhaar verification
- Consulting-specific ledger
- Consulting-specific trends
- Investments and withdrawals

These routes are completely separate from the finance (loan/HP) business routes.
"""

from .consulting_investments import router as investments_router
from .consulting_ledger import router as ledger_router
