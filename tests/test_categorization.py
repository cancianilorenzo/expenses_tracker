from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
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


def _mock_llm_response(payload_json: str) -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"choices": [{"message": {"content": payload_json}}]}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp
    return mock_client


def test_categorize_by_rules_without_calling_llm():
    client = _make_test_client()
    ingest_res = client.post(
        "/transactions/ingest",
        json={
            "source": "apple_wallet",
            "transactions": [
                {
                    "transaction_identifier": "aw_rule_1",
                    "transaction_date": "2026-11-10T09:15:00Z",
                    "amount": "14.50",
                    "currency_code": "EUR",
                    "merchant_name": "Esselunga Milano",
                    "location": "Via Solferino",
                }
            ],
        },
    )
    assert ingest_res.status_code == 200
    tx_id = ingest_res.json()["transactions"][0]["id"]

    with patch("app.classifier.httpx.Client") as mock_http:
        res = client.post("/transactions/categorize")

    assert res.status_code == 200
    assert res.json() == {
        "processed": 1,
        "categorized": 1,
        "needs_review": 0,
        "by_rules": 1,
        "by_external_llm": 0,
    }
    mock_http.assert_not_called()

    get_res = client.get("/transactions", params={"status": "categorized"})
    assert get_res.status_code == 200
    items = get_res.json()
    assert len(items) == 1
    assert items[0]["id"] == tx_id
    assert items[0]["category"] == "groceries"
    assert items[0]["budget_bucket"] == "needs"
    assert items[0]["confidence"] == 1.0


def test_categorize_by_external_llm_high_confidence(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "fake-test-key")
    client = _make_test_client()

    ingest_res = client.post(
        "/transactions/ingest",
        json={
            "source": "paypal",
            "transactions": [
                {
                    "created_at": "2026-11-12T20:30:00+01:00",
                    "amount": 24.00,
                    "currency": "EUR",
                    "counterparty": "PAYPAL *TRATTORIA DA PINO",
                    "note": "Cena con amici",
                }
            ],
        },
    )
    assert ingest_res.status_code == 200
    tx_id = ingest_res.json()["transactions"][0]["id"]

    fake_json = '{"category": "dining", "budget_bucket": "wants", ' '"confidence": 0.92, "rationale": "Restaurant meal"}'
    with patch("app.classifier.httpx.Client", return_value=_mock_llm_response(fake_json)):
        res = client.post("/transactions/categorize", json={"transaction_ids": [tx_id]})

    assert res.status_code == 200
    assert res.json() == {
        "processed": 1,
        "categorized": 1,
        "needs_review": 0,
        "by_rules": 0,
        "by_external_llm": 1,
    }


def test_categorize_low_confidence_routes_to_needs_review(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "fake-test-key")
    client = _make_test_client()

    ingest_res = client.post(
        "/transactions/ingest",
        json={
            "source": "apple_wallet",
            "transactions": [
                {
                    "transaction_identifier": "aw_low_1",
                    "transaction_date": "2026-11-13T11:00:00Z",
                    "amount": "49.90",
                    "currency_code": "EUR",
                    "merchant_name": "POS 99812 UNKNOWN SHOP",
                    "location": "Milano",
                }
            ],
        },
    )
    assert ingest_res.status_code == 200
    tx_id = ingest_res.json()["transactions"][0]["id"]

    fake_json = '{"category": "misc", "budget_bucket": "wants", ' '"confidence": 0.45, "rationale": "Ambiguous merchant"}'
    with patch("app.classifier.httpx.Client", return_value=_mock_llm_response(fake_json)):
        res = client.post("/transactions/categorize", json={"transaction_ids": [tx_id]})

    assert res.status_code == 200
    assert res.json() == {
        "processed": 1,
        "categorized": 0,
        "needs_review": 1,
        "by_rules": 0,
        "by_external_llm": 1,
    }

    review_res = client.get("/transactions", params={"status": "needs_review"})
    assert review_res.status_code == 200
    items = review_res.json()
    assert len(items) == 1
    assert items[0]["id"] == tx_id
    assert items[0]["status"] == "needs_review"
