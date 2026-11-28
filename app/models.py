import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import DateTime, Float, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.db import Base

SourceType = Literal["amex", "apple_wallet", "mastercard", "paypal", "generic"]
TxStatus = Literal["new", "categorized", "needs_review"]


class TransactionORM(Base):
    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("fingerprint", name="uq_transactions_fingerprint"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    source: Mapped[str] = mapped_column(String(32), index=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")

    raw_merchant: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    account_hint: Mapped[str | None] = mapped_column(String(128), nullable=True)

    status: Mapped[str] = mapped_column(String(24), nullable=False, default="new", index=True)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    budget_bucket: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class CanonicalTransaction(BaseModel):
    source: SourceType
    external_id: str | None = None
    timestamp: datetime
    amount: Decimal
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    raw_merchant: str = Field(min_length=1)
    description: str = ""
    account_hint: str | None = None

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("timestamp")
    @classmethod
    def ensure_tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc)

    @field_validator("amount")
    @classmethod
    def quantize_amount(cls, v: Decimal) -> Decimal:
        return v.quantize(Decimal("0.01"))


class IngestRequest(BaseModel):
    source: SourceType
    transactions: list[dict[str, Any]] = Field(min_length=1)


class TransactionResponse(BaseModel):
    id: str
    source: str
    external_id: str | None
    fingerprint: str
    timestamp: datetime
    amount: Decimal
    currency: str
    raw_merchant: str
    description: str
    account_hint: str | None
    status: str
    category: str | None
    budget_bucket: str | None
    confidence: float | None
    rationale: str | None

    model_config = {"from_attributes": True}


class IngestResponse(BaseModel):
    ingested_count: int
    duplicate_count: int
    transactions: list[TransactionResponse]


class CategorizeRequest(BaseModel):
    transaction_ids: list[str] | None = None
    limit: int = Field(default=100, ge=1, le=500)


class CategorizeResponse(BaseModel):
    processed: int
    categorized: int
    needs_review: int
    by_rules: int
    by_external_llm: int


class TransactionOut(BaseModel):
    id: str
    source: str
    external_id: str | None = None
    timestamp: datetime
    amount: Decimal
    currency: str
    raw_merchant: str
    normalized_merchant: str | None = None
    description: str
    category: str | None = None
    budget_bucket: str | None = None
    confidence: float | None = None
    classifier_source: str | None = None
    status: str

    model_config = {"from_attributes": True}


class TransactionReviewRequest(BaseModel):
    category: str
    budget_bucket: str

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in settings.allowed_categories:
            raise ValueError(f"Unsupported category: {cleaned}")
        return cleaned

    @field_validator("budget_bucket")
    @classmethod
    def validate_bucket(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in settings.allowed_buckets:
            raise ValueError(f"Unsupported budget_bucket: {cleaned}")
        return cleaned


class CategoryBreakdown(BaseModel):
    category: str
    count: int
    total: Decimal


class BucketBreakdown(BaseModel):
    budget_bucket: str
    count: int
    total: Decimal


class SourceBreakdown(BaseModel):
    source: str
    count: int
    total: Decimal


class MonthlyReportResponse(BaseModel):
    month: str
    currency: str
    categorized_count: int
    pending_review_count: int
    total_amount: Decimal
    by_category: list[CategoryBreakdown]
    by_bucket: list[BucketBreakdown]
    by_source: list[SourceBreakdown]
