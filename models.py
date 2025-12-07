"""
models_bootstrap.py  –  run once to create the schema
$ pip install "sqlalchemy>=2.0" pymysql
$ python models_bootstrap.py
"""
from datetime import date,datetime
from sqlalchemy.ext.mutable import MutableList 
from sqlalchemy import (
    create_engine, String, Integer, BigInteger, Boolean, Date,JSON,Text,
    DECIMAL, Enum, ForeignKey, Index, DateTime, func, text, Date ,Numeric  # ← text imported
)
from sqlalchemy.orm import (
    DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
)
import hashlib
import enum
from typing import Optional,List
from hashlib import sha256
# ─────────────────── helpers
class Base(DeclarativeBase):
    pass


def PK() -> Mapped[int]:
    return mapped_column(BigInteger, primary_key=True, autoincrement=True)


def Str(length: int, **kw):
    return mapped_column(String(length), **kw)

# ─────────────────── models
class Address(Base):
    __tablename__ = "addresses"
    address_id: Mapped[int] = PK()
    relationship_type = mapped_column(String(10), default="S/O")  # S/O, D/O, W/O, H/O
    relationship_name = Str(100, nullable=True)  # Father's/Mother's name
    line1 = Str(120, nullable=True)        
    line2 = Str(120)
    landmark = Str(120, nullable=True)  # Landmark field
    city  = Str(60)
    state = Str(60)
    pincode   = mapped_column(String(6))
    latitude  = mapped_column(DECIMAL(10, 7))
    longitude = mapped_column(DECIMAL(10, 7))


class Finance(Base):
    __tablename__ = "finances"
    finance_id: Mapped[int] = PK()
    name       = Str(120, nullable=True)
    gst_number = Str(20)
    address_id = mapped_column(BigInteger, ForeignKey("addresses.address_id"))
    address    = relationship(Address, lazy="joined")
    owner_name = mapped_column(MutableList.as_mutable(JSON), nullable=True)
    partner_name=mapped_column(MutableList.as_mutable(JSON), nullable=True)
    office_name=mapped_column(MutableList.as_mutable(JSON), nullable=True)
    owner_dp=mapped_column(JSON)
    pin=mapped_column(Boolean)
    auth_pin=mapped_column(Boolean, default=False)
    pin_hash = mapped_column(String(255), nullable=True)
    pin_salt = mapped_column(String(255), nullable=True)
    biometric_enabled = mapped_column(Boolean, default=False)
    biometric_type = mapped_column(String(50), nullable=True)
    device_id = mapped_column(String(255), nullable=True)
    last_pin_change = mapped_column(DateTime, nullable=True)
    failed_attempts = mapped_column(Integer, default=0)
    locked_until = mapped_column(DateTime, nullable=True)
    reset_otp = mapped_column(String(10), nullable=True)
    reset_otp_expiry = mapped_column(DateTime, nullable=True)
    reset_token = mapped_column(String(255), nullable=True)
    reset_token_expiry = mapped_column(DateTime, nullable=True)


class OwnerType(enum.Enum):
    customer  = "customer"
    guarantor = "guarantor"
    vehicle   = "vehicle"
    loan      = "loan"


class Attachment(Base):
    __tablename__ = "attachments"
    file_id: Mapped[int] = PK()
    owner_type  = mapped_column(Enum(OwnerType), nullable=False)
    owner_id    = mapped_column(BigInteger, nullable=False)
    file_url    = Str(255, nullable=False)
    note        = Str(120)
    uploaded_at = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (Index("idx_attach_owner", "owner_type", "owner_id"),)


class Guarantor(Base):
    __tablename__ = "guarantors"
    guarantor_id: Mapped[int] = PK()
    full_name = Str(100)
    job       = Str(100, nullable=True)  # Job/Occupation field
    phone_no  = Str(15)
    address_id = mapped_column(BigInteger, ForeignKey("addresses.address_id"))  # Keep for backward compatibility
    address_list=mapped_column(JSON, nullable=True)  # New field for multiple addresses
    photo_id   = mapped_column(BigInteger, ForeignKey("attachments.file_id"))
    address = relationship(Address)  # Keep for backward compatibility
    photo   = relationship(Attachment)


class Customer(Base):
    __tablename__ = "customers"
    customer_id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"))
    hp_id      = mapped_column(String(50))
    full_name  = Str(100)
    job        = Str(100, nullable=True)  # Job/Occupation field
    aadhaar    = mapped_column(String(12))
    address_id   = mapped_column(BigInteger, ForeignKey("addresses.address_id"))
    guarantor_id = mapped_column(BigInteger, ForeignKey("guarantors.guarantor_id"))
    photo_id     = mapped_column(BigInteger, ForeignKey("attachments.file_id"))
    vehicle_id=mapped_column(JSON)
    address_list=mapped_column(JSON)

    finance   = relationship(Finance, lazy="joined")
    address   = relationship(Address)
    guarantor = relationship(Guarantor)
    photo     = relationship(Attachment)

    phones   = relationship("CustomerPhone", back_populates="customer")
    vehicles = relationship("Vehicle", back_populates="customer")
    loans    = relationship("Loan", back_populates="customer")

    __table_args__ = (Index("uq_fin_hp", "finance_id", "hp_id", unique=True),)


class CustomerPhone(Base):
    __tablename__ = "customer_phones"
    phone_id: Mapped[int] = PK()
    customer_id = mapped_column(BigInteger, ForeignKey("customers.customer_id"))
    phone_no    = Str(15)
    phone_label = mapped_column(String(20), default="Personal")  # Personal, Wife, Father, etc.
    is_primary  = mapped_column(Boolean, default=False)
    customer    = relationship(Customer, back_populates="phones")


class Vehicle(Base):
    __tablename__ = "vehicles"
    vehicle_id: Mapped[int] = PK()
    customer_id = mapped_column(BigInteger, ForeignKey("customers.customer_id"))
    vehicle_name  = Str(60)
    vehicle_model = Str(60)
    registration_no = Str(30)
    est_value = mapped_column(DECIMAL(12, 2))
    photo_id  = mapped_column(BigInteger, ForeignKey("attachments.file_id"))

    customer = relationship(Customer, back_populates="vehicles")
    photo    = relationship(Attachment)
    vehicle_type=mapped_column(String(100))
    owner=mapped_column(Integer)
    colour=mapped_column(String(45))
    veh_photo_id=mapped_column(String(255))
    rc_photo_id=mapped_column(String(255))

    __table_args__ = (Index("idx_veh_model", "vehicle_model"),)


class LoanStatus(enum.Enum):
    
    active  = "active"
    closed  = "closed"
    seized = "seized"
    mortgaged="mortgaged"
    risky="risky"
    pending="pending"


class Loan(Base):
    __tablename__ = "loans"
    loan_id: Mapped[int] = PK()
    customer_id   = mapped_column(BigInteger, ForeignKey("customers.customer_id"))
    loan_amount   = mapped_column(DECIMAL(12, 2))
    term_months   = mapped_column(Integer)
    dc   = mapped_column(Integer)
    interest_rate = mapped_column(DECIMAL(5, 2))
    interest_only = mapped_column(Boolean, default=False)
    balloon_date  = mapped_column(Date)
    status        = mapped_column(Enum(LoanStatus), default=LoanStatus.pending)
    client_pic    = mapped_column(JSON, nullable=True)     # Store list/dict of client pics
    guarantor_pic = mapped_column(JSON, nullable=True)     # Store list/dict of guarantor pics
    vehicle_pic   = mapped_column(JSON, nullable=True)


    customer  = relationship(Customer, back_populates="loans")
    schedules = relationship("LoanSchedule", back_populates="loan",
                              cascade="all, delete-orphan")
    payments  = relationship("Payment", back_populates="loan")


    __table_args__ = (Index("idx_loan_status", "status"),)


class ClosedLoan(Base):
    __tablename__ = "closed_loans"
    id: Mapped[int] = PK()
    loan_id = mapped_column(BigInteger, ForeignKey("loans.loan_id"), nullable=False)
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    customer_id = mapped_column(BigInteger, ForeignKey("customers.customer_id"), nullable=False)
    closed_date = mapped_column(Date, nullable=False)
    created_at = mapped_column(DateTime, server_default=func.now())

    # Relationships
    loan = relationship(Loan, foreign_keys=[loan_id])

    __table_args__ = (
        Index("idx_closed_loan_finance", "finance_id"),
        Index("idx_closed_loan_date", "closed_date"),
        Index("idx_closed_loan_unique", "loan_id", unique=True),
    )


class ScheduleStatus(enum.Enum):
    pending  = "pending"
    partial  = "partial"
    paid     = "paid"
    overdue  = "overdue"
    risky="risky"


class LoanSchedule(Base):
    __tablename__ = "loan_schedules"
    schedule_id: Mapped[int] = PK()
    loan_id = mapped_column(BigInteger, ForeignKey("loans.loan_id"))
    due_date      = mapped_column(Date)
    paid_date = mapped_column(Date)
    principal_due = mapped_column(DECIMAL(12, 2))
    interest_due  = mapped_column(DECIMAL(12, 2))
    principal_paid = mapped_column(DECIMAL(12, 2), default=0)
    interest_paid  = mapped_column(DECIMAL(12, 2), default=0)
    status         = mapped_column(Enum(ScheduleStatus), default=ScheduleStatus.pending)
    penalty= mapped_column(DECIMAL(12, 2))

    loan     = relationship(Loan, back_populates="schedules")
    payments = relationship("Payment", back_populates="schedule")

    __table_args__ = (
        Index("idx_sched_loan_status", "loan_id", "status", "due_date"),
        Index("idx_sched_due", "status", "due_date"),
    )


class PayMode(enum.Enum):
    cash = "cash"
    online  = "online"
    cheque = "cheque"


class Payment(Base):
    __tablename__ = "payments"
    payment_id: Mapped[int] = PK()
    schedule_id      = mapped_column(BigInteger, ForeignKey("loan_schedules.schedule_id"))
    loan_id          = mapped_column(BigInteger, ForeignKey("loans.loan_id"))
    amount_principal = mapped_column(DECIMAL(12, 2), default=0)
    amount_interest  = mapped_column(DECIMAL(12, 2), default=0)
    mode             = mapped_column(Enum(PayMode), default=PayMode.cash)
    paid_on          = mapped_column(DateTime, server_default=func.now())
    collected_by     = mapped_column(BigInteger)
    receipt_no       = Str(40)

    loan     = relationship(Loan, back_populates="payments")
    schedule = relationship(LoanSchedule, back_populates="payments")

    __table_args__ = (Index("idx_pay_loan_date", "loan_id", "paid_on"),)


class Direction(enum.Enum):
    IN  = "in"
    OUT = "out"

class TxnSource(enum.Enum):
    loan_out        = "loan_out"
    loan_dc         = "loan_dc"
    collection_pri  = "collection_pri"
    collection_int  = "collection_int"
    penalty         = "penalty"
    expense         = "expense"

class Collector(enum.Enum):
    office = "office"
    owner  = "owner"
    both="both"


from sqlalchemy import Computed, Integer



class AppVersion(Base):
    __tablename__ = "app_versions"
    id: Mapped[int] = PK()
    platform = Str(20)
    current_version = Str(20)
    min_supported_version = Str(20)
    force_update = mapped_column(Boolean, default=False)
    update_url = Str(255, nullable=True)
    message = Str(255, nullable=True)
    button_label = Str(80, nullable=True)
    created_at = mapped_column(DateTime, server_default=func.now())
    updated_at = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

class LedgerTxn(Base):
    __tablename__ = "ledger_txn"

    txn_id: Mapped[int] = PK()
    finance_id   = mapped_column(BigInteger, ForeignKey("finances.finance_id"))
    txn_group    = mapped_column(BigInteger)
    due = mapped_column(Integer)
    txn_date     = mapped_column(Date)
    created_at   = mapped_column(DateTime, server_default=func.now())

    direction = mapped_column(Enum(Direction))
    amount    = mapped_column(DECIMAL(14, 2))
    source    = mapped_column(String(155))

    ref_id      = mapped_column(BigInteger)
    customer_id = mapped_column(BigInteger, ForeignKey("customers.customer_id"))
    note        = Str(120)
    collector   = mapped_column(Enum(Collector))
    pay_mode    = mapped_column(Enum(PayMode))
    office_amount=mapped_column(Integer)
    owner_amount=mapped_column(Integer)

    year_month = mapped_column(
        Integer,
        Computed("YEAR(txn_date)*100+MONTH(txn_date)", persisted=True)
    )
    week_year  = mapped_column(
        Integer,
        Computed("YEARWEEK(txn_date,3)", persisted=True)
    )

    __table_args__ = (
        Index("idx_fin_date",   "finance_id", "txn_date"),
        Index("idx_fin_group",  "finance_id", "txn_group"),
        Index("idx_year_month", "finance_id", "year_month"),
        Index("idx_week_year",  "finance_id", "week_year"),
        # Optimized indexes for mixed view performance with millions of rows
        Index("idx_fin_date_id", "finance_id", "txn_date", "txn_id"),  # For pagination
        Index("idx_fin_group_customer", "finance_id", "txn_group", "customer_id"),  # For bundle completion
        Index("idx_fin_source", "finance_id", "source"),  # For filtering by source
        Index("idx_fin_date_source", "finance_id", "txn_date", "source"),  # Combined filter + sort
    )


class RollupDaily(Base):

    __tablename__ = "rollup_daily"

    finance_id  = mapped_column(BigInteger, ForeignKey("finances.finance_id"),
                                primary_key=True)
    roll_date   = mapped_column(Date, primary_key=True)
    loans  = mapped_column(Integer, default=0)
    dc       = mapped_column(Integer, default=0)
    principal    = mapped_column(Integer, default=0)
    interest    = mapped_column(Integer, default=0)
    penalty  = mapped_column(Integer, default=0)
    expense     = mapped_column(Integer, default=0)
    # New: deposit principal movements and deposit interest totals
    deposit     = mapped_column(Integer, default=0)
    deposit_interest = mapped_column(Integer, default=0)
    deposit_interest_received = mapped_column(Integer, default=0)
    profit      = mapped_column(Integer, default=0) 
    amount_in_hand=  mapped_column(Integer, default=0)
    office=mapped_column(Integer, default=0)
    owner=mapped_column(Integer, default=0)
    due=mapped_column(Integer, default=0)
    new_cust=mapped_column(Integer, default=0)
    closed_cust=mapped_column(Integer, default=0)
    vehicle_bought=mapped_column(Integer, default=0)
    vehicle_sold=mapped_column(Integer, default=0)
    vehicle_expense=mapped_column(Integer, default=0)
    vehicle_bought_amount=mapped_column(Integer, default=0)
    vehicle_sold_amount=mapped_column(Integer, default=0)


class RollupMonthly(Base):
    __tablename__ = "rollup_monthly"


    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), primary_key=True)
    year:       Mapped[int] = mapped_column(Integer, primary_key=True)   # 2025
    month:      Mapped[int] = mapped_column(Integer, primary_key=True)   # 1..12
    loans:           Mapped[int] = mapped_column(Integer, default=0)
    dc:              Mapped[int] = mapped_column(Integer, default=0)
    interest:        Mapped[int] = mapped_column(Integer, default=0)
    penalty:         Mapped[int] = mapped_column(Integer, default=0)
    expense:         Mapped[int] = mapped_column(Integer, default=0)
    profit:          Mapped[int] = mapped_column(Integer, default=0)
    due:             Mapped[int] = mapped_column(Integer, default=0)
    vehicle_sold:Mapped[int] = mapped_column(Integer, default=0)
    vehicle_bought:Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[str] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[str] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)



class ConsultingRollupMonthly(Base):
    """
    Monthly rollup for consulting mode (vehicle consulting).
    Mirrors finance rollup but with consulting metrics.
    """
    __tablename__ = "consulting_rollup_monthly"

    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), primary_key=True)
    year:       Mapped[int] = mapped_column(Integer, primary_key=True)   # 2025
    month:      Mapped[int] = mapped_column(Integer, primary_key=True)   # 1..12

    vehicles_bought_count: Mapped[int] = mapped_column(Integer, default=0)
    vehicles_sold_count:   Mapped[int] = mapped_column(Integer, default=0)
    vehicles_bought_amount: Mapped[int] = mapped_column(Integer, default=0)
    vehicles_sold_amount:   Mapped[int] = mapped_column(Integer, default=0)
    vehicle_expense:       Mapped[int] = mapped_column(Integer, default=0)
    quick_expense:         Mapped[int] = mapped_column(Integer, default=0)
    brokerage:             Mapped[int] = mapped_column(Integer, default=0)
    total_expense:         Mapped[int] = mapped_column(Integer, default=0)
    profit:                Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[str] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[str] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)



class AmountInHand(Base):
    __tablename__ = "amount_in_hand"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    finance_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("finances.finance_id", ondelete="CASCADE"),
        nullable=False
    )
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[float] = mapped_column(DECIMAL(14, 2), nullable=False)
    office: Mapped[int] = mapped_column(Integer, nullable=False)
    owner: Mapped[int] = mapped_column(Integer, nullable=False)

class ReHpTracking(Base):
    """
    Tracks ReHP (Re-Hire Purchase) flexible chains.
    Any HP can be linked to any other HP within the same finance.
    Example: HP 1 → HP 100 → HP 150 (flexible chain)
    """
    __tablename__ = "rehp_tracking"

    rehp_id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    current_hp_id = mapped_column(String(50), nullable=False)  # Current HP ID (can be any format)
    linked_from_hp_id = mapped_column(String(50), nullable=True)  # Previous HP in chain (null for root)
    customer_id = mapped_column(BigInteger, ForeignKey("customers.customer_id"), nullable=False)
    loan_id = mapped_column(BigInteger, ForeignKey("loans.loan_id"), nullable=False)
    chain_position = mapped_column(Integer, nullable=False, default=1)  # Position in chain (1=root, 2=second, etc.)
    root_hp_id = mapped_column(String(50), nullable=False)  # Always points to the root HP of the chain
    created_at = mapped_column(DateTime, server_default=func.now())

    # Relationships
    finance = relationship(Finance)
    customer = relationship(Customer)
    loan = relationship(Loan)

    __table_args__ = (
        Index("idx_rehp_finance_current", "finance_id", "current_hp_id", unique=True),
        Index("idx_rehp_finance_root", "finance_id", "root_hp_id"),
        Index("idx_rehp_linked_from", "finance_id", "linked_from_hp_id"),
        Index("idx_rehp_customer", "customer_id"),
    )


class DueReminder(Base):

    __tablename__ = "due_reminders"

    reminder_id: Mapped[int] = PK()                      # BIGINT AI PK
    finance_id  = mapped_column(
        BigInteger,
        ForeignKey("finances.finance_id"),
        nullable=False
    )
    hp_id       = mapped_column(String(50), nullable=False) # HP number in that finance
    remind_date = mapped_column(Date, nullable=False)    # when the reminder applies
    feedback    = mapped_column(Text)                    # free‑form notes

    created_at  = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("idx_fin_hp_date", "finance_id", "hp_id", "remind_date"),
    )



  # lets SQLAlchemy track changes

class AuthUser(Base):
    __tablename__ = "auth_users"
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )

    phone_no: Mapped[str] = mapped_column(String(15), primary_key=True)

    customer_ids = mapped_column(MutableList.as_mutable(JSON), nullable=True)
    owner_ids    = mapped_column(MutableList.as_mutable(JSON), nullable=True)
    partner_ids  = mapped_column(MutableList.as_mutable(JSON), nullable=True)
    office_ids  = mapped_column(MutableList.as_mutable(JSON), nullable=True)

    created_at   = mapped_column(DateTime, server_default=func.now())


class OtpCode(Base):
    __tablename__ = "otp_codes"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )    

    phone_no: Mapped[str] = mapped_column(
        String(15), primary_key=True
    )
    otp_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


    @staticmethod
    def hash_otp(otp: str) -> str:
        """Return SHA‑256 hex digest of the plain OTP."""
        return sha256(otp.encode("utf-8")).hexdigest()



class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("finances.finance_id"), index=True, nullable=False
    )
    expense: Mapped[int] = mapped_column(Integer, nullable=False)  # integer amount
    expense_type: Mapped[str] = mapped_column(String(120), nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    collector: Mapped[Collector] = mapped_column(Enum(Collector), nullable=False)
    office_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    owner_amount:  Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    note: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    __table_args__ = (
        Index("idx_exp_fin_date", "finance_id", "txn_date"),
    )

    def __repr__(self) -> str:
        return (
            f"Expense(id={self.id}, finance_id={self.finance_id}, expense={self.expense}, "
            f"type='{self.expense_type}', date={self.txn_date}, collector={self.collector.value}, "
            f"office_amount={self.office_amount}, owner_amount={self.owner_amount})"
        )


class ConsultingExpense(Base):
    """Expense table for consulting/auto business mode - separate from finance expenses"""
    __tablename__ = "consulting_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("finances.finance_id"), index=True, nullable=False
    )
    expense: Mapped[int] = mapped_column(Integer, nullable=False)  # integer amount
    expense_type: Mapped[str] = mapped_column(String(120), nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    collector: Mapped[Collector] = mapped_column(Enum(Collector), nullable=False)
    office_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    owner_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    note: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    __table_args__ = (
        Index("idx_cons_exp_fin_date", "finance_id", "txn_date"),
    )

    def __repr__(self) -> str:
        return (
            f"ConsultingExpense(id={self.id}, finance_id={self.finance_id}, expense={self.expense}, "
            f"type='{self.expense_type}', date={self.txn_date}, collector={self.collector.value}, "
            f"office_amount={self.office_amount}, owner_amount={self.owner_amount})"
        )


class ConsultingDepositStatus(enum.Enum):
    active = "active"
    closed = "closed"


class ConsultingDeposit(Base):
    """Deposit table for consulting/auto business mode - separate from finance deposits"""
    __tablename__ = "consulting_deposits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("finances.finance_id"), index=True, nullable=False
    )
    dp_name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # 'get' | 'give'
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    interest_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)
    start_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    frequency: Mapped[str] = mapped_column(String(10), nullable=False, default="monthly")  # 'monthly' | 'yearly'
    status: Mapped[ConsultingDepositStatus] = mapped_column(
        Enum(ConsultingDepositStatus), default=ConsultingDepositStatus.active
    )
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_interest_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now())

    __table_args__ = (
        Index("idx_cons_dep_fin_date", "finance_id", "start_date"),
    )

    def __repr__(self) -> str:
        return (
            f"ConsultingDeposit(id={self.id}, finance_id={self.finance_id}, dp_name='{self.dp_name}', "
            f"kind='{self.kind}', amount={self.amount}, status={self.status.value})"
        )


class ConsultingDepositInterest(Base):
    """Interest payments for consulting deposits"""
    __tablename__ = "consulting_deposit_interest"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deposit_id: Mapped[int] = mapped_column(
        ForeignKey("consulting_deposits.id", ondelete="CASCADE"), index=True
    )
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    pay_mode: Mapped[PayMode] = mapped_column(Enum(PayMode), nullable=False, default=PayMode.cash)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("idx_cons_dep_int_fin", "finance_id", "txn_date"),
    )

    def __repr__(self) -> str:
        return (
            f"ConsultingDepositInterest(id={self.id}, deposit_id={self.deposit_id}, "
            f"amount={self.amount}, txn_date={self.txn_date})"
        )


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

class RefreshSession(Base):
    __tablename__ = "refresh_sessions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    phone_no: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(255), unique=True, index=True)  
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)



class OwnerBusinessMode(Base):
    """
    Stores the business mode preference for each finance company.
    Each finance can choose either 'finance' (loan/HP business) or 'consulting' (vehicle consulting business).
    This determines the entire app flow and features available for that finance.
    """
    __tablename__ = "owner_business_mode"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(BigInteger, index=True, unique=True, nullable=False)
    business_mode: Mapped[str] = mapped_column(
        Enum("finance", "consulting", name="business_mode_type"),
        nullable=False,
        default="finance"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False
    )

    __table_args__ = (
        Index("idx_finance_business_mode", "finance_id", "business_mode"),
    )


class DevicePush(Base):
    __tablename__ = "device_push"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    phone_no: Mapped[str] = mapped_column(String(15), index=True, nullable=False)
    device_id: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    expo_token: Mapped[Optional[str]] = mapped_column(String(500), index=True, nullable=True)
    platform: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # ios|android|web
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    logged_in: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("idx_device_phone_active", "phone_no", "active"),
        Index("idx_device_deviceid", "device_id", unique=True),
        Index("idx_device_phone_logged_active", "phone_no", "logged_in", "active"),
    )


class ExpoToken(Base):
    __tablename__ = "expo_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    mobile_number: Mapped[str] = mapped_column(String(15), nullable=False)
    expo_token: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)
    role: Mapped[str] = mapped_column(Enum("owner", "office", "partner", name="user_roles"), nullable=False)
    finance_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    device_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    device_info: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    is_logged_in: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("idx_mobile_finance", "mobile_number", "finance_id"),
        Index("idx_expo_token", "expo_token"),
        Index("idx_logged_in_active", "is_logged_in", "is_active"),
        Index("idx_role_finance", "role", "finance_id"),
        Index("idx_mobile_role", "mobile_number", "role"),
        Index("idx_device_id", "device_id"),
        Index("idx_device_finance", "device_id", "finance_id"),
    )


class NotificationSettings(Base):
    __tablename__ = "notification_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    bill_notifications: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    payment_notifications: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("idx_notif_settings_finance", "finance_id", unique=True),
    )


class NotificationTemplate(Base):
    __tablename__ = "notification_templates"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    template_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    channel_id: Mapped[str] = mapped_column(String(100), nullable=False)
    priority: Mapped[str] = mapped_column(String(20), default="high", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("idx_template_key", "template_key", unique=True),
    )


class NotificationLog(Base):
    __tablename__ = "notification_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    phone_no: Mapped[str] = mapped_column(String(15), nullable=False)
    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    expo_token: Mapped[str] = mapped_column(String(500), nullable=False)
    template_key: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)  # pending, sent, failed
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_notif_log_phone_finance", "phone_no", "finance_id"),
        Index("idx_notif_log_status", "status"),
    )




class VehicleExpense(Base):
    __tablename__ = "vehicle_expenses"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey("auto_consulting.id", ondelete="CASCADE"), index=True
    )
    expense_pic: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    amount: Mapped[int] = mapped_column(Numeric)
    expense_type: Mapped[str] = mapped_column(String(64))
    expense_date: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text)
    workshop_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    workshop_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("consulting_workshops.id"), nullable=True, index=True)
    is_settled: Mapped[bool] = mapped_column(default=False)
    settled_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paid_amount: Mapped[int] = mapped_column(Numeric, default=0)  # Amount paid so far (for partial payments)
    payment_status: Mapped[str] = mapped_column(String(16), default="unpaid")  # "unpaid" | "partial" | "paid"
    ledger_recorded: Mapped[bool] = mapped_column(default=False)  # True if expense has been recorded in ledger

    vehicle: Mapped["ConsultingVehicle"] = relationship(
        "ConsultingVehicle", back_populates="expenses"
    )
    workshop = relationship("ConsultingWorkshop")


class VehicleDocument(Base):
    __tablename__ = "vehicle_documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey("auto_consulting.id", ondelete="CASCADE"), index=True
    )
    doc_type: Mapped[str] = mapped_column(String(64), index=True)
    other_name: Mapped[Optional[str]] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="not_received")
    received_date: Mapped[Optional[date]] = mapped_column(Date)
    remarks: Mapped[Optional[str]] = mapped_column(Text)

    vehicle: Mapped["ConsultingVehicle"] = relationship(
        "ConsultingVehicle", back_populates="documents"
    )


class VehiclePhoto(Base):
    __tablename__ = "vehicle_photos"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey("auto_consulting.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(Text)
    caption: Mapped[Optional[str]] = mapped_column(String(256))
    tags: Mapped[Optional[str]] = mapped_column(String(256))
    taken_on: Mapped[Optional[date]] = mapped_column(Date)

    vehicle: Mapped["ConsultingVehicle"] = relationship(
        "ConsultingVehicle", back_populates="photos"
    )


# --- Parent ---
class ConsultingVehicle(Base):
    __tablename__ = "auto_consulting"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("finances.finance_id"), index=True, nullable=False
    )
    vehicle_num: Mapped[str] = mapped_column(String(64), index=True)
    vehicle_model: Mapped[str] = mapped_column(String(128), index=True)
    vehicle_name: Mapped[str] = mapped_column(String(128), index=True)
    owner_count: Mapped[Optional[int]] = mapped_column(Numeric)
    total_kms:Mapped[Optional[int]]= mapped_column(Numeric)

    dealer_name: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    dealer_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("consulting_dealers.id"), nullable=True, index=True)
    dealer_amount: Mapped[int] = mapped_column(Numeric, default=0)  # Total amount owed to dealer
    dealer_paid_amount: Mapped[int] = mapped_column(Numeric, default=0)  # Amount paid so far
    dealer_paid: Mapped[bool] = mapped_column(default=False)  # True when fully paid
    dealer_paid_date: Mapped[Optional[date]] = mapped_column(Date)
    dealer_ledger_amount: Mapped[int] = mapped_column(Numeric, default=0)  # Amount recorded in ledger for dealer payment

    buy_price: Mapped[int] = mapped_column(Numeric)
    sold_price: Mapped[Optional[int]] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(String(32), default="unsold", index=True)
    bought_date: Mapped[Optional[date]] = mapped_column(Date)
    sold_date: Mapped[Optional[date]] = mapped_column(Date)

    total_expenses: Mapped[int] = mapped_column(Numeric, default=int("0"))
    profit: Mapped[Optional[int]] = mapped_column(Numeric)
    
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now(), onupdate=datetime.now())
    vehicle_pic   = mapped_column(JSON, nullable=True)
    vehicle_doc   = mapped_column(JSON, nullable=True)
    expense_pic   = mapped_column(JSON, nullable=True)


    selling_price: Mapped[Optional[int]] = mapped_column(Numeric)
    

    expenses: Mapped[List["VehicleExpense"]] = relationship(
        "VehicleExpense", back_populates="vehicle", cascade="all, delete-orphan"
    )
    documents: Mapped[List["VehicleDocument"]] = relationship(
        "VehicleDocument", back_populates="vehicle", cascade="all, delete-orphan"
    )
    photos: Mapped[List["VehiclePhoto"]] = relationship(
        "VehiclePhoto", back_populates="vehicle", cascade="all, delete-orphan"
    )
    dealer = relationship("ConsultingDealer")


Index("ix_vehicle_search", ConsultingVehicle.vehicle_num, ConsultingVehicle.vehicle_name)


class AutoConsultingDoc(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    type: Mapped[str] = mapped_column(String(50), nullable=False)  # loan_client, loan_guarantor_one, loan_vehicle_data
    image_url: Mapped[str] = mapped_column(String(500), nullable=False)  # S3 object URL




class Investment(Base):
    __tablename__ = "investment"

    id          = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id  = mapped_column(Integer, nullable=False, index=True)
    type        = mapped_column(String(20), nullable=False, default="invest")  # "invest" | "withdraw"
    investor    = mapped_column(String(20), nullable=False)   # "owner" | "partner" (for reporting only)
    amount      = mapped_column(Integer, nullable=False)
    txn_date    = mapped_column(Date, nullable=False, index=True)
    note        = mapped_column(Text, nullable=True)

    # Store for completeness; investments always hit OFFICE bucket in rollup
    collector   = mapped_column(Enum(Collector), nullable=False, default=Collector.office)
    pay_mode    = mapped_column(Enum(PayMode), nullable=False, default=PayMode.cash)

    created_at  = mapped_column(DateTime, nullable=False, default=datetime.now())


class DepositStatus(enum.Enum):
    active = "active"
    closed = "closed"


class Deposit(Base):
    __tablename__ = "deposits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    dp_name: Mapped[str] = mapped_column(String(120), nullable=False)
    # kind: get (money received, IN) | give (money paid out, OUT)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # 'get' | 'give'
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    interest_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)  # Interest amount per frequency
    start_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    frequency: Mapped[str] = mapped_column(String(10), nullable=False, default="monthly")  # 'monthly' | 'yearly'
    status: Mapped[DepositStatus] = mapped_column(Enum(DepositStatus), default=DepositStatus.active)
    note: Mapped[Optional[str]] = mapped_column(Text)

    # Tracking
    last_interest_date: Mapped[Optional[date]] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now())


class DepositInterest(Base):
    __tablename__ = "deposit_interest"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deposit_id: Mapped[int] = mapped_column(ForeignKey("deposits.id", ondelete="CASCADE"), index=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    pay_mode: Mapped[PayMode] = mapped_column(Enum(PayMode), nullable=False, default=PayMode.cash)
    note: Mapped[Optional[str]] = mapped_column(Text)


class Broker(Base):
    __tablename__ = "brokers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    broker_name: Mapped[str] = mapped_column(String(120), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(15), nullable=False)
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("documents.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    photo = relationship("AutoConsultingDoc")

    __table_args__ = (
        Index("idx_broker_finance", "finance_id"),
    )


class CommissionStatus(enum.Enum):
    pending = "pending"
    paid = "paid"


class BrokerCommission(Base):
    __tablename__ = "broker_commissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    broker_id: Mapped[int] = mapped_column(Integer, ForeignKey("brokers.id"), nullable=False)
    loan_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("loans.loan_id"), nullable=False)
    vehicle_ids: Mapped[str] = mapped_column(JSON, nullable=False)  # Store as JSON array of vehicle IDs
    commission_amount: Mapped[int] = mapped_column(Integer, nullable=False)  # Amount in same currency unit
    status: Mapped[CommissionStatus] = mapped_column(Enum(CommissionStatus), default=CommissionStatus.pending, nullable=False)
    paid_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    broker = relationship(Broker)
    loan = relationship(Loan)

    __table_args__ = (
        Index("idx_broker_commission_broker", "broker_id"),
        Index("idx_broker_commission_loan", "loan_id"),
        Index("idx_broker_commission_finance", "finance_id"),
        Index("idx_broker_commission_status", "status"),
    )


# ==================== Consulting Mode - Dealer, Workshop, Broker ====================

class ConsultingDealer(Base):
    """Track dealers where vehicles are bought from in consulting mode"""
    __tablename__ = "consulting_dealers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    dealer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(15), nullable=True)
    location: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("documents.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    photo = relationship("AutoConsultingDoc")

    __table_args__ = (
        Index("idx_consulting_dealer_finance", "finance_id"),
    )


class ConsultingWorkshop(Base):
    """Track workshops where vehicles are serviced in consulting mode"""
    __tablename__ = "consulting_workshops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    workshop_name: Mapped[str] = mapped_column(String(120), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(15), nullable=True)
    location: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    specialization: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)  # e.g., "Engine", "Body work", "Electrical"
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("documents.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    photo = relationship("AutoConsultingDoc")

    __table_args__ = (
        Index("idx_consulting_workshop_finance", "finance_id"),
    )


class ConsultingBroker(Base):
    """Track brokers who help in buying/selling vehicles in consulting mode"""
    __tablename__ = "consulting_brokers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    broker_name: Mapped[str] = mapped_column(String(120), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(15), nullable=True)
    commission_type: Mapped[str] = mapped_column(String(20), default="fixed")  # 'fixed' | 'percentage'
    default_commission: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # Default commission amount or percentage
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("documents.id"), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    photo = relationship("AutoConsultingDoc")

    __table_args__ = (
        Index("idx_consulting_broker_finance", "finance_id"),
    )


class ConsultingBrokerCommission(Base):
    """Track broker commissions for vehicle deals in consulting mode"""
    __tablename__ = "consulting_broker_commissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    broker_id: Mapped[int] = mapped_column(Integer, ForeignKey("consulting_brokers.id"), nullable=False)
    vehicle_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auto_consulting.id"), nullable=False)
    commission_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_type: Mapped[str] = mapped_column(String(20), default="buy")  # 'buy' | 'sell' (commission for buying or selling)
    status: Mapped[CommissionStatus] = mapped_column(Enum(CommissionStatus), default=CommissionStatus.pending, nullable=False)
    paid_amount: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Amount paid so far (supports partial payments)
    ledger_amount: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Amount recorded in ledger (prevents duplicates)
    paid_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    broker = relationship(ConsultingBroker)
    vehicle = relationship(ConsultingVehicle)

    __table_args__ = (
        Index("idx_consulting_broker_commission_broker", "broker_id"),
        Index("idx_consulting_broker_commission_vehicle", "vehicle_id"),
        Index("idx_consulting_broker_commission_finance", "finance_id"),
        Index("idx_consulting_broker_commission_status", "status"),
    )


class PinAuth(Base):
    __tablename__ = "pin_auth"

    id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    pin_hash = mapped_column(String(255), nullable=True)
    pin_salt = mapped_column(String(255), nullable=True)
    auth_pin = mapped_column(Boolean, default=False, nullable=False)
    biometric_enabled = mapped_column(Boolean, default=False, nullable=False)
    biometric_type = mapped_column(String(50), nullable=True)
    device_id = mapped_column(String(255), nullable=False)
    failed_attempts = mapped_column(Integer, default=0, nullable=False)
    locked_until = mapped_column(DateTime, nullable=True)
    last_pin_change = mapped_column(DateTime, server_default=func.now())
    reset_otp = mapped_column(String(10), nullable=True)
    reset_otp_expiry = mapped_column(DateTime, nullable=True)
    reset_token = mapped_column(String(255), nullable=True)
    reset_token_expiry = mapped_column(DateTime, nullable=True)
    created_at = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_pin_finance_device", "finance_id", "device_id", unique=True),
        Index("idx_pin_finance", "finance_id"),
    )


class PinResetToken(Base):
    __tablename__ = "pin_reset_tokens"

    id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    phone_number = mapped_column(String(15), nullable=False)
    reset_token = mapped_column(String(255), unique=True, nullable=False)
    expires_at = mapped_column(DateTime, nullable=False)
    used = mapped_column(Boolean, default=False, nullable=False)
    created_at = mapped_column(DateTime, server_default=func.now(), nullable=False)
    
    __table_args__ = (Index("idx_reset_token", "reset_token"),)


class FinanceLocation(Base):
    __tablename__ = "finance_location"

    id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    latitude = mapped_column(DECIMAL(10, 8), nullable=True)
    longitude = mapped_column(DECIMAL(11, 8), nullable=True)
    office_start_time = mapped_column(String(5), nullable=True)  # HH:MM format
    office_end_time = mapped_column(String(5), nullable=True)   # HH:MM format
    created_at = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_finance_location", "finance_id", unique=True),
    )


class Attendance(Base):
    __tablename__ = "attendance"

    id: Mapped[int] = PK()
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    mobile = mapped_column(String(15), nullable=False)
    name = mapped_column(String(100), nullable=False)
    date = mapped_column(Date, nullable=False)
    in_time = mapped_column(String(8), nullable=True)  # HH:MM:SS format
    out_time = mapped_column(String(8), nullable=True)  # HH:MM:SS format
    is_late = mapped_column(Boolean, default=False, nullable=False)
    total_work_timing = mapped_column(String(8), nullable=True)  # HH:MM:SS format
    created_at = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_attendance_finance_mobile_date", "finance_id", "mobile", "date", unique=True),
        Index("idx_attendance_finance_date", "finance_id", "date"),
    )


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[int] = PK()
    ticket_id = mapped_column(String(15), unique=True, nullable=False)  # FV-XXXXXXXXXX format
    finance_id = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    mobile = mapped_column(String(15), nullable=False)
    email = mapped_column(String(100), nullable=False)
    description = mapped_column(Text, nullable=False)
    status = mapped_column(String(20), default="open", nullable=False)  # open, in_progress, resolved, closed
    created_at = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_support_ticket_id", "ticket_id", unique=True),
        Index("idx_support_finance_id", "finance_id"),
        Index("idx_support_status", "status"),
        Index("idx_support_created_at", "created_at"),
    )



class FinanceAggregate(Base):
    __tablename__ = "finance_aggregate"

    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), primary_key=True)
    amount_in_hand: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    office_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    owner_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    last_updated: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_finance_aggregate_finance_id", "finance_id", unique=True),
    )


# ─────────────────── Consulting Mode Ledger Tables ───────────────────

class ConsultingTxnSource(enum.Enum):
    """Transaction sources for consulting mode ledger"""
    vehicle_bought = "vehicle_bought"      # Money OUT when buying a vehicle
    vehicle_sold = "vehicle_sold"          # Money IN when selling a vehicle
    expense = "expense"                    # Money OUT for vehicle expenses
    investment = "investment"              # Money IN for investment/capital added
    withdrawal = "withdrawal"              # Money OUT for withdrawing capital


class ConsultingInvestment(Base):
    """
    Tracks investments and withdrawals for consulting mode.
    Similar to the Investment table but specifically for Auto Consulting business.
    """
    __tablename__ = "consulting_investment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False, default="invest")  # "invest" | "withdraw"
    investor: Mapped[str] = mapped_column(String(50), nullable=False)  # "owner" | "partner" | custom name
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pay_mode: Mapped[PayMode] = mapped_column(Enum(PayMode), nullable=False, default=PayMode.cash)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now())

    __table_args__ = (
        Index("idx_consulting_invest_finance_date", "finance_id", "txn_date"),
        Index("idx_consulting_invest_type", "finance_id", "type"),
    )


class ConsultingLedgerTxn(Base):
    """
    Master ledger for all consulting mode transactions.
    Tracks: vehicle bought, vehicle sold, expenses, investments, withdrawals.
    """
    __tablename__ = "consulting_ledger_txn"

    txn_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    direction: Mapped[Direction] = mapped_column(Enum(Direction), nullable=False)  # IN or OUT
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)  # vehicle_bought, vehicle_sold, expense, investment, withdrawal

    # Reference to source record
    ref_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)  # vehicle_id, expense_id, investment_id
    ref_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)  # vehicle, expense, investment

    note: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    pay_mode: Mapped[Optional[PayMode]] = mapped_column(Enum(PayMode), nullable=True)

    # Computed columns for efficient date-based queries
    year_month: Mapped[int] = mapped_column(
        Integer,
        Computed("YEAR(txn_date)*100+MONTH(txn_date)", persisted=True)
    )

    __table_args__ = (
        Index("idx_consulting_ledger_fin_date", "finance_id", "txn_date"),
        Index("idx_consulting_ledger_source", "finance_id", "source"),
        Index("idx_consulting_ledger_year_month", "finance_id", "year_month"),
        Index("idx_consulting_ledger_ref", "finance_id", "ref_type", "ref_id"),
    )


class ConsultingAggregate(Base):
    """
    Real-time balance tracking for consulting mode.
    Updated atomically with every transaction to maintain accurate amount_in_hand.
    """
    __tablename__ = "consulting_aggregate"

    finance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("finances.finance_id"), primary_key=True)
    amount_in_hand: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_invested: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Total investments made
    total_withdrawn: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Total withdrawals
    total_bought: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Total spent on buying vehicles
    total_sold: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Total received from selling vehicles
    total_expenses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # Total expenses on vehicles
    version: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    last_updated: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    finance = relationship(Finance, lazy="joined")

    __table_args__ = (
        Index("idx_consulting_aggregate_finance", "finance_id", unique=True),
    )


class VehicleNameMaster(Base):
    """
    Master table for vehicle names used in consulting mode.
    Stores both common names (finance_id=NULL) and finance-specific custom names.
    """
    __tablename__ = "vehicle_name_master"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    vehicle_type: Mapped[str] = mapped_column(String(50), nullable=False)  # 'bike', 'scooter', 'electric', 'car'
    finance_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, index=True)  # NULL = common/global
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("idx_vehicle_name_finance", "finance_id"),
        Index("idx_vehicle_name_type", "vehicle_type"),
        Index("idx_vehicle_name_unique", "name", "finance_id", unique=True),
    )

