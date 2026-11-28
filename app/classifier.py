import json
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.models import TransactionORM
from app.rules import ClassificationResult, apply_deterministic_rules


class _LLMOutput(BaseModel):
    category: str
    budget_bucket: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(min_length=1, max_length=300)

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in settings.allowed_categories:
            return "misc"
        return cleaned

    @field_validator("budget_bucket")
    @classmethod
    def validate_bucket(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in settings.allowed_buckets:
            return "wants"
        return cleaned


def classify_with_external_llm(tx: TransactionORM) -> ClassificationResult:
    if not settings.llm_api_key:
        return ClassificationResult(
            category="misc",
            budget_bucket="wants",
            confidence=0.0,
            rationale="LLM_API_KEY not configured; routed to manual review",
            classifier_source="external_llm",
        )

    system_prompt = (
        "You are a financial transaction classifier. Classify the transaction into one allowed category "
        "and one budget_bucket. Respond ONLY with valid JSON matching this schema: "
        '{"category": string, "budget_bucket": string, "confidence": float (0.0-1.0), "rationale": string}. '
        f"Allowed categories: {settings.allowed_categories}. "
        f"Allowed budget_bucket values: {settings.allowed_buckets}. "
        "If ambiguous, lower the confidence below 0.70."
    )
    user_payload = {
        "source": tx.source,
        "amount": str(tx.amount),
        "currency": tx.currency,
        "raw_merchant": tx.raw_merchant,
        "description": tx.description,
        "timestamp": tx.timestamp.isoformat(),
    }

    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    body: dict[str, Any] = {
        "model": settings.llm_model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload)},
        ],
    }

    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()

        content = data["choices"][0]["message"]["content"]
        parsed = _LLMOutput.model_validate_json(content)
        return ClassificationResult(
            category=parsed.category,
            budget_bucket=parsed.budget_bucket,
            confidence=parsed.confidence,
            rationale=parsed.rationale,
            classifier_source="external_llm",
        )
    except Exception as exc:
        return ClassificationResult(
            category="misc",
            budget_bucket="wants",
            confidence=0.0,
            rationale=f"External LLM error ({type(exc).__name__}); routed to review",
            classifier_source="external_llm",
        )


def classify_transaction(tx: TransactionORM) -> tuple[ClassificationResult, str]:
    """Run Pass 1 (rules) then Pass 2 (external LLM), returning (result, status)."""
    rule_hit = apply_deterministic_rules(tx)
    result = rule_hit if rule_hit is not None else classify_with_external_llm(tx)

    status = "categorized" if result.confidence >= settings.review_confidence_threshold else "needs_review"
    return result, status
