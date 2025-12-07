"""
Consulting Mode Ledger Service
Handles real-time balance calculation with O(1) performance for consulting mode transactions
"""

from datetime import datetime, date
from typing import Tuple, Optional
from sqlalchemy.orm import Session
from sqlalchemy import func
from models import (
    ConsultingAggregate, ConsultingLedgerTxn, ConsultingInvestment,
    Direction, PayMode
)


class ConsultingLedgerService:
    """
    Service for managing consulting mode ledger transactions.

    Transaction flow:
    - Investment added: amount_in_hand += amount (Direction.IN)
    - Withdrawal: amount_in_hand -= amount (Direction.OUT)
    - Vehicle bought: amount_in_hand -= buy_price (Direction.OUT)
    - Vehicle sold: amount_in_hand += sold_price (Direction.IN)
    - Expense added: amount_in_hand -= expense_amount (Direction.OUT)
    """

    @staticmethod
    def get_current_balance(finance_id: int, db: Session) -> Tuple[int, int, int, int, int, int]:
        """
        Get current balance for consulting mode.
        Returns: (amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses)
        """
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).first()

        if not aggregate:
            # Initialize if doesn't exist
            aggregate = ConsultingLedgerService._initialize_aggregate(finance_id, db)
            db.commit()
            return (
                aggregate.amount_in_hand,
                aggregate.total_invested,
                aggregate.total_withdrawn,
                aggregate.total_bought,
                aggregate.total_sold,
                aggregate.total_expenses
            )

        return (
            aggregate.amount_in_hand,
            aggregate.total_invested,
            aggregate.total_withdrawn,
            aggregate.total_bought,
            aggregate.total_sold,
            aggregate.total_expenses
        )

    @staticmethod
    def get_amount_in_hand(finance_id: int, db: Session) -> int:
        """Simple helper to just get amount_in_hand"""
        balance = ConsultingLedgerService.get_current_balance(finance_id, db)
        return balance[0]

    @staticmethod
    def _initialize_aggregate(finance_id: int, db: Session) -> ConsultingAggregate:
        """Initialize aggregate for a finance_id that doesn't have one yet"""
        aggregate = ConsultingAggregate(
            finance_id=finance_id,
            amount_in_hand=0,
            total_invested=0,
            total_withdrawn=0,
            total_bought=0,
            total_sold=0,
            total_expenses=0,
            version=1
        )
        db.add(aggregate)
        db.flush()
        return aggregate

    @staticmethod
    def apply_delta(
        finance_id: int,
        delta_amount: int,
        delta_type: str,
        db: Session,
        source_description: str = "transaction"
    ) -> None:
        """
        Apply a delta to the aggregate.

        delta_type: 'invested' | 'withdrawn' | 'bought' | 'sold' | 'expense'
        delta_amount: positive or negative integer
        """
        if delta_amount == 0:
            return

        # Lock and update single aggregate row
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()

        if not aggregate:
            aggregate = ConsultingLedgerService._initialize_aggregate(finance_id, db)

        # Update amount_in_hand
        aggregate.amount_in_hand += delta_amount
        aggregate.version += 1

        # Update specific totals based on type
        if delta_type == 'invested':
            aggregate.total_invested += abs(delta_amount)
        elif delta_type == 'withdrawn':
            aggregate.total_withdrawn += abs(delta_amount)
        elif delta_type == 'bought':
            aggregate.total_bought += abs(delta_amount)
        elif delta_type == 'sold':
            aggregate.total_sold += abs(delta_amount)
        elif delta_type == 'expense':
            aggregate.total_expenses += abs(delta_amount)

        print(f"Applied consulting delta for finance_id {finance_id}: {delta_type}={delta_amount} ({source_description})")

    @staticmethod
    def record_investment(
        finance_id: int,
        investment_id: int,
        amount: int,
        txn_date: date,
        inv_type: str,  # "invest" or "withdraw"
        note: Optional[str] = None,
        pay_mode: PayMode = PayMode.cash,
        db: Session = None
    ) -> int:
        """
        Record an investment transaction in the ledger.
        Returns: txn_id
        """
        is_withdraw = (inv_type == "withdraw")
        direction = Direction.OUT if is_withdraw else Direction.IN
        source = "withdrawal" if is_withdraw else "investment"
        delta = -amount if is_withdraw else amount

        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=direction,
            amount=amount,
            source=source,
            ref_id=investment_id,
            ref_type="investment",
            note=note,
            pay_mode=pay_mode,
        )
        db.add(txn)
        db.flush()

        # Update aggregate
        delta_type = 'withdrawn' if is_withdraw else 'invested'
        ConsultingLedgerService.apply_delta(finance_id, delta, delta_type, db, f"{source}: {amount}")

        return txn.txn_id

    @staticmethod
    def record_vehicle_bought(
        finance_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a vehicle purchase in the ledger (money OUT).
        Returns: txn_id
        """
        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.OUT,
            amount=amount,
            source="vehicle_bought",
            ref_id=vehicle_id,
            ref_type="vehicle",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (negative delta since money goes OUT)
        ConsultingLedgerService.apply_delta(finance_id, -amount, 'bought', db, f"vehicle_bought: {amount}")

        return txn.txn_id

    @staticmethod
    def record_vehicle_sold(
        finance_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a vehicle sale in the ledger (money IN).
        Returns: txn_id
        """
        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.IN,
            amount=amount,
            source="vehicle_sold",
            ref_id=vehicle_id,
            ref_type="vehicle",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (positive delta since money comes IN)
        ConsultingLedgerService.apply_delta(finance_id, amount, 'sold', db, f"vehicle_sold: {amount}")

        return txn.txn_id

    @staticmethod
    def record_expense(
        finance_id: int,
        expense_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a vehicle expense in the ledger (money OUT).
        Returns: txn_id
        """
        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.OUT,
            amount=amount,
            source="expense",
            ref_id=expense_id,
            ref_type="expense",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (negative delta since money goes OUT)
        ConsultingLedgerService.apply_delta(finance_id, -amount, 'expense', db, f"expense: {amount}")

        return txn.txn_id

    @staticmethod
    def record_workshop_payment(
        finance_id: int,
        expense_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        expense_type: str,
        vehicle_name: str,
        vehicle_num: str,
        vehicle_model: str,
        workshop_name: Optional[str] = None,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a workshop expense payment in the ledger (money OUT).
        This is called when user pays the workshop for vehicle expenses.
        Shows vehicle and expense details in the ledger entry.
        Returns: txn_id
        """
        # Build descriptive note with vehicle and workshop details
        if not note:
            note = f"Expense: {expense_type} | {vehicle_name} ({vehicle_num}) - {vehicle_model}"
            if workshop_name:
                note += f" | Workshop: {workshop_name}"
            else:
                note += " | No workshop"

        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.OUT,
            amount=amount,
            source="workshop_payment",
            ref_id=expense_id,
            ref_type="expense",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (negative delta since money goes OUT to workshop)
        ConsultingLedgerService.apply_delta(finance_id, -amount, 'expense', db, f"workshop_payment: {amount}")

        return txn.txn_id

    @staticmethod
    def record_dealer_payment(
        finance_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        vehicle_name: str,
        vehicle_num: str,
        vehicle_model: str,
        dealer_name: Optional[str] = None,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a dealer payment in the ledger (money OUT).
        This is called when user pays the dealer for a vehicle purchase.
        Shows vehicle details in the ledger entry.
        Returns: txn_id
        """
        # Build descriptive note with vehicle details
        if not note:
            note = f"Vehicle payment: {vehicle_name} ({vehicle_num}) - {vehicle_model}"
            if dealer_name:
                note += f" | Dealer: {dealer_name}"
            else:
                note += " | No dealer"

        # Create ledger entry - USE SAME SOURCE "vehicle_bought" as vehicle creation
        # This ensures all dealer payments (creation or settlement) are in ONE place
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.OUT,
            amount=amount,
            source="vehicle_bought",  # SAME source as vehicle creation payment
            ref_id=vehicle_id,
            ref_type="vehicle",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (negative delta since money goes OUT to dealer)
        ConsultingLedgerService.apply_delta(finance_id, -amount, 'bought', db, f"vehicle_bought (dealer): {amount}")

        return txn.txn_id

    @staticmethod
    def revert_dealer_payment(
        finance_id: int,
        vehicle_id: int,
        amount: int,  # This parameter is kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert dealer payment entries for a vehicle (for undo operations).
        When dealer was paid: money went OUT, so reversal adds money back IN.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == vehicle_id,
            ConsultingLedgerTxn.ref_type == "vehicle",
            ConsultingLedgerTxn.source == "dealer_payment"
        ).all()

        if not entries:
            print(f"No dealer_payment ledger entries found for vehicle_id={vehicle_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand += actual_amount  # Money comes back
            aggregate.total_bought -= actual_amount    # Reduce total bought
            aggregate.version += 1
            print(f"Reverted dealer_payment: +{actual_amount} to amount_in_hand, -{actual_amount} from total_bought (deleted {len(entries)} entries)")

    @staticmethod
    def revert_vehicle_bought(
        finance_id: int,
        vehicle_id: int,
        amount: int,  # This parameter is kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert a vehicle purchase (for edit/delete operations).
        When vehicle was bought: money went OUT, so reversal adds money back IN.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == vehicle_id,
            ConsultingLedgerTxn.ref_type == "vehicle",
            ConsultingLedgerTxn.source == "vehicle_bought"
        ).all()

        if not entries:
            print(f"No vehicle_bought ledger entries found for vehicle_id={vehicle_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand += actual_amount  # Money comes back
            aggregate.total_bought -= actual_amount    # Reduce total bought
            aggregate.version += 1
            print(f"Reverted vehicle_bought: +{actual_amount} to amount_in_hand, -{actual_amount} from total_bought (deleted {len(entries)} entries)")

    @staticmethod
    def revert_vehicle_sold(
        finance_id: int,
        vehicle_id: int,
        amount: int,  # Kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert a vehicle sale (for edit/delete operations).
        When vehicle was sold: money came IN, so reversal takes money back OUT.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == vehicle_id,
            ConsultingLedgerTxn.ref_type == "vehicle",
            ConsultingLedgerTxn.source == "vehicle_sold"
        ).all()

        if not entries:
            print(f"No vehicle_sold ledger entries found for vehicle_id={vehicle_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand -= actual_amount  # Money goes out
            aggregate.total_sold -= actual_amount      # Reduce total sold
            aggregate.version += 1
            print(f"Reverted vehicle_sold: -{actual_amount} from amount_in_hand, -{actual_amount} from total_sold (deleted {len(entries)} entries)")

    @staticmethod
    def revert_expense(
        finance_id: int,
        expense_id: int,
        amount: int,  # Kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert an expense (for edit/delete operations).
        When expense was paid: money went OUT, so reversal adds money back IN.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == expense_id,
            ConsultingLedgerTxn.ref_type == "expense",
            ConsultingLedgerTxn.source == "expense"
        ).all()

        if not entries:
            print(f"No expense ledger entries found for expense_id={expense_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand += actual_amount  # Money comes back
            aggregate.total_expenses -= actual_amount  # Reduce total expenses
            aggregate.version += 1
            print(f"Reverted expense: +{actual_amount} to amount_in_hand, -{actual_amount} from total_expenses (deleted {len(entries)} entries)")

    @staticmethod
    def record_broker_commission_payment(
        finance_id: int,
        commission_id: int,
        vehicle_id: int,
        amount: int,
        txn_date: date,
        vehicle_name: str,
        vehicle_num: str,
        vehicle_model: str,
        broker_name: Optional[str] = None,
        note: Optional[str] = None,
        db: Session = None
    ) -> int:
        """
        Record a broker commission payment in the ledger (money OUT).
        This is called when user pays the broker for commission.
        Shows vehicle and broker details in the ledger entry.
        Returns: txn_id
        """
        # Build descriptive note with vehicle and broker details
        if not note:
            note = f"Broker Commission: {vehicle_name} ({vehicle_num}) - {vehicle_model}"
            if broker_name:
                note += f" | Broker: {broker_name}"

        # Create ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=txn_date,
            direction=Direction.OUT,
            amount=amount,
            source="broker_commission",
            ref_id=commission_id,
            ref_type="commission",
            note=note,
        )
        db.add(txn)
        db.flush()

        # Update aggregate (negative delta since money goes OUT to broker)
        ConsultingLedgerService.apply_delta(finance_id, -amount, 'expense', db, f"broker_commission: {amount}")

        return txn.txn_id

    @staticmethod
    def revert_broker_commission_payment(
        finance_id: int,
        commission_id: int,
        amount: int,  # Kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert broker commission payment entries (for undo operations).
        When broker was paid: money went OUT, so reversal adds money back IN.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == commission_id,
            ConsultingLedgerTxn.ref_type == "commission",
            ConsultingLedgerTxn.source == "broker_commission"
        ).all()

        if not entries:
            print(f"No broker_commission ledger entries found for commission_id={commission_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand += actual_amount  # Money comes back
            aggregate.total_expenses -= actual_amount  # Reduce total expenses
            aggregate.version += 1
            print(f"Reverted broker_commission: +{actual_amount} to amount_in_hand, -{actual_amount} from total_expenses (deleted {len(entries)} entries)")

    @staticmethod
    def revert_workshop_payment(
        finance_id: int,
        expense_id: int,
        amount: int,  # Kept for backwards compatibility but ignored
        db: Session
    ) -> None:
        """
        Revert workshop payment entries for an expense (for undo operations).
        When workshop was paid: money went OUT, so reversal adds money back IN.
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == expense_id,
            ConsultingLedgerTxn.ref_type == "expense",
            ConsultingLedgerTxn.source == "workshop_payment"
        ).all()

        if not entries:
            print(f"No workshop_payment ledger entries found for expense_id={expense_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()
        if aggregate:
            aggregate.amount_in_hand += actual_amount  # Money comes back
            aggregate.total_expenses -= actual_amount  # Reduce total expenses
            aggregate.version += 1
            print(f"Reverted workshop_payment: +{actual_amount} to amount_in_hand, -{actual_amount} from total_expenses (deleted {len(entries)} entries)")

    @staticmethod
    def revert_investment(
        finance_id: int,
        investment_id: int,
        amount: int,  # Kept for backwards compatibility but ignored
        inv_type: str,
        db: Session
    ) -> None:
        """
        Revert an investment (for edit/delete operations).
        Withdrawal: money went OUT, reversal adds back IN
        Investment: money came IN, reversal takes back OUT
        Uses the ACTUAL amounts from ledger entries, not the passed-in amount.
        """
        # First, get the actual amounts from the entries we're about to delete
        entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id,
            ConsultingLedgerTxn.ref_id == investment_id,
            ConsultingLedgerTxn.ref_type == "investment"
        ).all()

        if not entries:
            print(f"No investment ledger entries found for investment_id={investment_id}, skipping aggregate update")
            return

        # Calculate actual total from entries
        actual_amount = sum(int(entry.amount or 0) for entry in entries)

        # Delete the entries
        for entry in entries:
            db.delete(entry)

        is_withdraw = (inv_type == "withdraw")

        # Update aggregate with the actual amount
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()

        if aggregate:
            if is_withdraw:
                # Withdrawal was OUT, so revert by adding back
                aggregate.amount_in_hand += actual_amount   # Money comes back
                aggregate.total_withdrawn -= actual_amount  # Reduce total withdrawn
                print(f"Reverted withdrawal: +{actual_amount} to amount_in_hand, -{actual_amount} from total_withdrawn (deleted {len(entries)} entries)")
            else:
                # Investment was IN, so revert by subtracting
                aggregate.amount_in_hand -= actual_amount   # Money goes out
                aggregate.total_invested -= actual_amount   # Reduce total invested
                print(f"Reverted investment: -{actual_amount} from amount_in_hand, -{actual_amount} from total_invested (deleted {len(entries)} entries)")
            aggregate.version += 1

    @staticmethod
    def recalculate_from_ledger(finance_id: int, db: Session) -> Tuple[int, int, int, int, int, int]:
        """
        Recalculate aggregate from scratch using ledger transactions.
        Use for health checks and fixing discrepancies.
        """
        ledger_entries = db.query(ConsultingLedgerTxn).filter(
            ConsultingLedgerTxn.finance_id == finance_id
        ).all()

        amount_in_hand = 0
        total_invested = 0
        total_withdrawn = 0
        total_bought = 0
        total_sold = 0
        total_expenses = 0

        for entry in ledger_entries:
            amt = int(entry.amount or 0)

            if entry.direction == Direction.IN:
                amount_in_hand += amt
            else:
                amount_in_hand -= amt

            if entry.source == "investment":
                total_invested += amt
            elif entry.source == "withdrawal":
                total_withdrawn += amt
            elif entry.source == "vehicle_bought":
                total_bought += amt
            elif entry.source == "dealer_payment":
                total_bought += amt  # Dealer payments count towards total_bought
            elif entry.source == "vehicle_sold":
                total_sold += amt
            elif entry.source == "expense":
                total_expenses += amt
            elif entry.source == "workshop_payment":
                total_expenses += amt  # Workshop payments count towards total_expenses
            elif entry.source == "broker_commission":
                total_expenses += amt  # Broker commissions count towards total_expenses

        # Update or create aggregate
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()

        if not aggregate:
            aggregate = ConsultingAggregate(
                finance_id=finance_id,
                amount_in_hand=amount_in_hand,
                total_invested=total_invested,
                total_withdrawn=total_withdrawn,
                total_bought=total_bought,
                total_sold=total_sold,
                total_expenses=total_expenses,
                version=1
            )
            db.add(aggregate)
        else:
            aggregate.amount_in_hand = amount_in_hand
            aggregate.total_invested = total_invested
            aggregate.total_withdrawn = total_withdrawn
            aggregate.total_bought = total_bought
            aggregate.total_sold = total_sold
            aggregate.total_expenses = total_expenses
            aggregate.version += 1

        print(f"Recalculated consulting aggregate for finance_id {finance_id}")
        print(f"  amount_in_hand: {amount_in_hand}")
        print(f"  total_invested: {total_invested}, total_withdrawn: {total_withdrawn}")
        print(f"  total_bought: {total_bought}, total_sold: {total_sold}")
        print(f"  total_expenses: {total_expenses}")

        return (amount_in_hand, total_invested, total_withdrawn, total_bought, total_sold, total_expenses)

    @staticmethod
    def set_manual_balance(
        finance_id: int,
        new_amount: int,
        reason: str,
        db: Session
    ) -> dict:
        """
        Set a manual balance for consulting mode amount_in_hand.
        Creates a ledger transaction for audit trail.

        Args:
            finance_id: The finance ID
            new_amount: The new amount_in_hand value
            reason: Description of why this adjustment was made
            db: Database session

        Returns:
            dict with status and details
        """
        # Get current balance
        current_amount = ConsultingLedgerService.get_amount_in_hand(finance_id, db)

        # Calculate delta
        delta_amount = new_amount - current_amount

        if delta_amount == 0:
            return {"status": "no_change", "message": "No adjustment needed"}

        # Create ledger entry for audit trail
        direction = Direction.IN if delta_amount >= 0 else Direction.OUT
        amount_abs = abs(delta_amount)

        # Create adjustment ledger entry
        txn = ConsultingLedgerTxn(
            finance_id=finance_id,
            txn_date=date.today(),
            direction=direction,
            amount=amount_abs,
            source="adjustment",
            ref_id=None,
            ref_type="adjustment",
            note=reason,
        )
        db.add(txn)
        db.flush()

        # Update aggregate directly
        aggregate = db.query(ConsultingAggregate).filter(
            ConsultingAggregate.finance_id == finance_id
        ).with_for_update().first()

        if not aggregate:
            aggregate = ConsultingLedgerService._initialize_aggregate(finance_id, db)

        old_amount = aggregate.amount_in_hand
        aggregate.amount_in_hand = new_amount
        aggregate.version += 1

        print(f"Manual balance adjustment for finance_id {finance_id}: {old_amount} -> {new_amount} (delta: {delta_amount})")

        return {
            "status": "adjusted",
            "message": f"Balance adjusted from ₹{old_amount:,} to ₹{new_amount:,}",
            "adjustment": {
                "txn_id": txn.txn_id,
                "old_amount": old_amount,
                "new_amount": new_amount,
                "delta": delta_amount,
                "direction": direction.value,
                "reason": reason
            }
        }


# Convenience functions
def get_consulting_balance(finance_id: int, db: Session) -> Tuple[int, int, int, int, int, int]:
    """Convenience wrapper"""
    return ConsultingLedgerService.get_current_balance(finance_id, db)

def get_consulting_amount_in_hand(finance_id: int, db: Session) -> int:
    """Convenience wrapper for just amount_in_hand"""
    return ConsultingLedgerService.get_amount_in_hand(finance_id, db)
