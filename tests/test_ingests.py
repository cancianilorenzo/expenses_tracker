from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app


def _make_test_client() -> TestClient:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def test_ingest_and_deduplicate_apple_wallet():
    client = _make_test_client()
    payload = {
        "source": "apple_wallet",
        "transactions": [
            {
                "transaction_identifier": "aw_001",
                "transaction_date": "2026-11-10T09:15:00Z",
                "amount": "14.50",
                "currency_code": "eur",
                "merchant_name": "Esselunga Milano",
                "location": "Via Solferino",
            }
        ],
    }

    first = client.post("/transactions/ingest", json=payload)
    assert first.status_code == 200
    assert first.json()["ingested_count"] == 1
    assert first.json()["duplicate_count"] == 0
    assert first.json()["transactions"][0]["amount"] == "14.50"
    assert first.json()["transactions"][0]["currency"] == "EUR"

    second = client.post("/transactions/ingest", json=payload)
    assert second.status_code == 200
    assert second.json()["ingested_count"] == 0
    assert second.json()["duplicate_count"] == 1


def test_ingest_paypal_fingerprint_dedup_without_external_id():
    client = _make_test_client()
    tx = {
        "created_at": "2026-11-12T18:30:00+01:00",
        "amount": 9.99,
        "currency": "EUR",
        "counterparty": "PAYPAL *SPOTIFY",
        "note": "Monthly plan",
    }

    r1 = client.post("/transactions/ingest", json={"source": "paypal", "transactions": [tx]})
    assert r1.status_code == 200
    assert r1.json()["ingested_count"] == 1

    tx_variant = {**tx, "counterparty": "spotify"}
    r2 = client.post("/transactions/ingest", json={"source": "paypal", "transactions": [tx_variant]})
    assert r2.status_code == 200
    assert r2.json()["duplicate_count"] == 1
