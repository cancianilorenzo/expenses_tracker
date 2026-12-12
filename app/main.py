import hashlib
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import get_adapter, normalize_merchant_name
from app.classifier import classify_transaction
from app.db import get_db, init_db
from app.models import (
    BucketBreakdown,
    CanonicalTransaction,
    CategorizeRequest,
    CategorizeResponse,
    CategoryBreakdown,
    IngestRequest,
    IngestResponse,
    MonthlyReportResponse,
    SourceBreakdown,
    TransactionORM,
    TransactionOut,
    TransactionResponse,
    TransactionReviewRequest,
)


def compute_fingerprint(tx: CanonicalTransaction) -> str:
    payload = "|".join(
        [
            tx.source,
            normalize_merchant_name(tx.raw_merchant),
            f"{tx.amount:.2f}",
            tx.currency,
            tx.timestamp.strftime("%Y-%m-%d"),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _find_existing(db: Session, tx: CanonicalTransaction, fingerprint: str) -> TransactionORM | None:
    if tx.external_id:
        by_ext = db.execute(
            select(TransactionORM).where(
                TransactionORM.source == tx.source,
                TransactionORM.external_id == tx.external_id,
            )
        ).scalar_one_or_none()
        if by_ext is not None:
            return by_ext

    return db.execute(select(TransactionORM).where(TransactionORM.fingerprint == fingerprint)).scalar_one_or_none()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Budget Categorizer API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8080",
        "http://192.168.104.224:8080",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/transactions/ingest", response_model=IngestResponse)
def ingest_transactions(req: IngestRequest, db: Session = Depends(get_db)) -> IngestResponse:
    adapter = get_adapter(req.source)
    ingested: list[TransactionORM] = []
    duplicates = 0

    for raw_item in req.transactions:
        try:
            canonical = adapter.to_canonical(raw_item)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Invalid transaction payload: {exc}") from exc

        fp = compute_fingerprint(canonical)
        existing = _find_existing(db, canonical, fp)
        if existing is not None:
            duplicates += 1
            continue

        row = TransactionORM(
            source=canonical.source,
            external_id=canonical.external_id,
            fingerprint=fp,
            timestamp=canonical.timestamp,
            amount=canonical.amount,
            currency=canonical.currency,
            raw_merchant=canonical.raw_merchant,
            description=canonical.description,
            account_hint=canonical.account_hint,
            status="new",
        )
        db.add(row)
        ingested.append(row)

    db.commit()
    for row in ingested:
        db.refresh(row)

    return IngestResponse(
        ingested_count=len(ingested),
        duplicate_count=duplicates,
        transactions=[TransactionResponse.model_validate(r) for r in ingested],
    )


@app.post("/transactions/categorize", response_model=CategorizeResponse)
def categorize_transactions(
    payload: CategorizeRequest | None = None,
    db: Session = Depends(get_db),
) -> CategorizeResponse:
    req = payload or CategorizeRequest()

    stmt = select(TransactionORM)
    if req.transaction_ids:
        stmt = stmt.where(TransactionORM.id.in_(req.transaction_ids))
    else:
        stmt = stmt.where(TransactionORM.status == "new").limit(req.limit)

    transactions = list(db.scalars(stmt).all())

    categorized_count = 0
    review_count = 0
    rules_count = 0
    llm_count = 0

    for tx in transactions:
        result, new_status = classify_transaction(tx)
        tx.category = result.category
        tx.budget_bucket = result.budget_bucket
        tx.confidence = result.confidence
        tx.status = new_status
        if hasattr(tx, "classifier_source"):
            tx.classifier_source = result.classifier_source
        if hasattr(tx, "rationale"):
            tx.rationale = result.rationale

        if new_status == "categorized":
            categorized_count += 1
        else:
            review_count += 1

        if result.classifier_source == "rules":
            rules_count += 1
        else:
            llm_count += 1

    db.commit()

    return CategorizeResponse(
        processed=len(transactions),
        categorized=categorized_count,
        needs_review=review_count,
        by_rules=rules_count,
        by_external_llm=llm_count,
    )


@app.get("/transactions", response_model=list[TransactionOut])
def list_transactions(
    status: str | None = Query(default=None),
    category: str | None = Query(default=None),
    source: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[TransactionORM]:
    stmt = select(TransactionORM)
    if status:
        stmt = stmt.where(TransactionORM.status == status)
    if category:
        stmt = stmt.where(TransactionORM.category == category)
    if source:
        stmt = stmt.where(TransactionORM.source == source)

    stmt = stmt.order_by(TransactionORM.timestamp.desc()).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@app.patch("/transactions/{transaction_id}/review", response_model=TransactionOut)
def review_transaction(
    transaction_id: str,
    payload: TransactionReviewRequest,
    db: Session = Depends(get_db),
) -> TransactionORM:
    tx = db.get(TransactionORM, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")

    tx.category = payload.category
    tx.budget_bucket = payload.budget_bucket
    tx.confidence = 1.0
    tx.status = "categorized"
    if hasattr(tx, "classifier_source"):
        tx.classifier_source = "manual_review"

    db.commit()
    db.refresh(tx)
    return tx


@app.get("/reports/monthly", response_model=MonthlyReportResponse)
def get_monthly_report(
    month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$", examples=["2026-11"]),
    currency: str = Query(default="EUR"),
    db: Session = Depends(get_db),
) -> MonthlyReportResponse:
    year_str, month_str = month.split("-")
    year, mon = int(year_str), int(month_str)

    start_dt = datetime(year, mon, 1, tzinfo=timezone.utc)
    if mon == 12:
        end_dt = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end_dt = datetime(year, mon + 1, 1, tzinfo=timezone.utc)

    normalized_currency = currency.strip().upper()
    stmt = select(TransactionORM).where(
        TransactionORM.timestamp >= start_dt,
        TransactionORM.timestamp < end_dt,
        TransactionORM.currency == normalized_currency,
    )
    rows = list(db.scalars(stmt).all())

    cat_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    cat_counts: dict[str, int] = defaultdict(int)

    bucket_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    bucket_counts: dict[str, int] = defaultdict(int)

    source_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    source_counts: dict[str, int] = defaultdict(int)

    total_amount = Decimal("0.00")
    categorized_count = 0
    pending_review_count = 0

    for tx in rows:
        if tx.status == "needs_review":
            pending_review_count += 1
        if tx.status != "categorized":
            continue

        categorized_count += 1
        amt = Decimal(str(tx.amount))
        total_amount += amt

        cat = tx.category or "misc"
        cat_totals[cat] += amt
        cat_counts[cat] += 1

        bucket = tx.budget_bucket or "wants"
        bucket_totals[bucket] += amt
        bucket_counts[bucket] += 1

        source_totals[tx.source] += amt
        source_counts[tx.source] += 1

    return MonthlyReportResponse(
        month=month,
        currency=normalized_currency,
        categorized_count=categorized_count,
        pending_review_count=pending_review_count,
        total_amount=total_amount,
        by_category=[CategoryBreakdown(category=k, count=cat_counts[k], total=cat_totals[k]) for k in sorted(cat_totals.keys())],
        by_bucket=[
            BucketBreakdown(budget_bucket=k, count=bucket_counts[k], total=bucket_totals[k]) for k in sorted(bucket_totals.keys())
        ],
        by_source=[SourceBreakdown(source=k, count=source_counts[k], total=source_totals[k]) for k in sorted(source_totals.keys())],
    )


@app.delete("/transactions/{transaction_id}", status_code=204)
def delete_transaction(
    transaction_id: str,
    db: Session = Depends(get_db),
) -> None:
    tx = db.get(TransactionORM, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")

    db.delete(tx)
    db.commit()
