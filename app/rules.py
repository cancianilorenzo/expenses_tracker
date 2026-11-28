import re
from dataclasses import dataclass
from decimal import Decimal

from app.adapters import normalize_merchant_name
from app.models import TransactionORM


@dataclass(frozen=True)
class ClassificationResult:
    category: str
    budget_bucket: str
    confidence: float
    rationale: str
    classifier_source: str  # "rules" | "external_llm"


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    category: str
    budget_bucket: str
    label: str


_RULES: list[_Rule] = [
    _Rule(
        re.compile(r"\b(esselunga|carrefour|coop|conad|lidl|eurospin|pam|md)\b", re.I),
        "groceries",
        "needs",
        "supermarket rule",
    ),
    _Rule(
        re.compile(r"\b(atm|trenitalia|italo|uber|taxi|frecciarossa|autostrade|telepass)\b", re.I),
        "transport",
        "needs",
        "transport rule",
    ),
    _Rule(
        re.compile(r"\b(netflix|spotify|disney\+|prime video|apple music|youtube premium|icloud)\b", re.I),
        "subscriptions",
        "wants",
        "subscription rule",
    ),
    _Rule(
        re.compile(r"\b(enel|eni|a2a|iren|fastweb|tim|vodafone|iliad|affitto|mutuo)\b", re.I),
        "utilities_housing",
        "needs",
        "utilities/housing rule",
    ),
    _Rule(
        re.compile(r"\b(palestra|virgin active|mcfit|farmacia|para farmacia|dentista)\b", re.I),
        "health_fitness",
        "needs",
        "health/fitness rule",
    ),
    _Rule(
        re.compile(r"\b(stipendio|salary|payroll|bonifico entrata)\b", re.I),
        "income_transfer",
        "savings_transfers",
        "income/transfer rule",
    ),
]


def apply_deterministic_rules(tx: TransactionORM) -> ClassificationResult | None:
    merchant_norm = normalize_merchant_name(tx.raw_merchant)
    haystack = f"{merchant_norm} {tx.description.lower()}".strip()

    if Decimal(str(tx.amount)) > Decimal("0.00") and re.search(r"\b(stipendio|salary|payroll)\b", haystack):
        return ClassificationResult(
            category="income_transfer",
            budget_bucket="savings_transfers",
            confidence=1.0,
            rationale="Matched incoming salary rule",
            classifier_source="rules",
        )

    for rule in _RULES:
        if rule.pattern.search(haystack):
            return ClassificationResult(
                category=rule.category,
                budget_bucket=rule.budget_bucket,
                confidence=1.0,
                rationale=f"Matched {rule.label} ({rule.pattern.pattern})",
                classifier_source="rules",
            )

    return None
