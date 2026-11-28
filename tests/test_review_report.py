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


def test_manual_review_updates_status_and_feeds_monthly_report(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "fake-test-key")
    client = _make_test_client()

    ingest_res = client.post(
        "/transactions/ingest",
        json={
            "source": "apple_wallet",
            "transactions": [
                {
                    "transaction_identifier": "aw_m1",
                    "transaction_date": "2026-11-05T10:00:00Z",
                    "amount": "20.00",
                    "currency_code": "EUR",
                    "merchant_name": "Esselunga",
                    "location": "Milano",
                },
                {
                    "transaction_identifier": "aw_m2",
                    "transaction_date": "2026-11-18T16:30:00Z",
                    "amount": "35.00",
                    "currency_code": "EUR",
                    "merchant_name": "POS 77123 MYSTERY",
                    "location": "Milano",
                },
            ],
        },
    )
    assert ingest_res.status_code == 200
    txs = ingest_res.json()["transactions"]
    tx_mystery_id = txs[1]["id"]

    low_conf_json = '{"category": "misc", "budget_bucket": "wants", ' '"confidence": 0.40, "rationale": "Unclear merchant"}'
    with patch("app.classifier.httpx.Client", return_value=_mock_llm_response(low_conf_json)):
        cat_res = client.post("/transactions/categorize")
    assert cat_res.status_code == 200
    assert cat_res.json()["categorized"] == 1
    assert cat_res.json()["needs_review"] == 1

    review_res = client.patch(
        f"/transactions/{tx_mystery_id}/review",
        json={"category": "groceries", "budget_bucket": "needs"},
    )
    assert review_res.status_code == 200
    reviewed = review_res.json()
    assert reviewed["status"] == "categorized"
    assert reviewed["category"] == "groceries"
    assert reviewed["budget_bucket"] == "needs"
    assert reviewed["confidence"] == 1.0

    report_res = client.get("/reports/monthly", params={"month": "2026-11"})
    assert report_res.status_code == 200
    report = report_res.json()
    assert report["month"] == "2026-11"
    assert report["currency"] == "EUR"
    assert report["categorized_count"] == 2
    assert report["pending_review_count"] == 0
    assert report["total_amount"] == "55.00"
    assert report["by_category"] == [{"category": "groceries", "count": 2, "total": "55.00"}]
    assert report["by_bucket"] == [{"budget_bucket": "needs", "count": 2, "total": "55.00"}]


def test_manual_review_validation_and_not_found():
    client = _make_test_client()

    missing_res = client.patch(
        "/transactions/non-existent-id/review",
        json={"category": "groceries", "budget_bucket": "needs"},
    )
    assert missing_res.status_code == 404

    ingest_res = client.post(
        "/transactions/ingest",
        json={
            "source": "apple_wallet",
            "transactions": [
                {
                    "transaction_identifier": "aw_v1",
                    "transaction_date": "2026-11-05T10:00:00Z",
                    "amount": "10.00",
                    "currency_code": "EUR",
                    "merchant_name": "Bar Centrale",
                    "location": "Milano",
                }
            ],
        },
    )
    tx_id = ingest_res.json()["transactions"][0]["id"]

    invalid_res = client.patch(
        f"/transactions/{tx_id}/review",
        json={"category": "invalid_cat", "budget_bucket": "needs"},
    )
    assert invalid_res.status_code == 422
