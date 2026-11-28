import hashlib
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import get_adapter, normalize_merchant_name
from app.classifier import classify_transaction
from app.db import get_db, init_db
from app.models import (
    CanonicalTransaction,
    CategorizeRequest,
    CategorizeResponse,
    IngestRequest,
    IngestResponse,
    TransactionORM,
    TransactionOut,
    TransactionResponse,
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
