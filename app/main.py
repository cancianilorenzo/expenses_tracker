import hashlib
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import get_adapter, normalize_merchant_name
from app.db import get_db, init_db
from app.models import (
    CanonicalTransaction,
    IngestRequest,
    IngestResponse,
    TransactionORM,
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
