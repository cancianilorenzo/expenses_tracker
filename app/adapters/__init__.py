import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Protocol

from app.models import CanonicalTransaction, SourceType


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    raise ValueError(f"Unsupported timestamp: {value!r}")


def _parse_amount(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"))
    if isinstance(value, (int, float)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    if isinstance(value, str):
        cleaned = value.strip().replace(",", ".")
        return Decimal(cleaned).quantize(Decimal("0.01"))
    raise ValueError(f"Unsupported amount: {value!r}")


def normalize_merchant_name(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip().lower())
    cleaned = re.sub(r"^(paypal\s*\*|sq\s*\*|tst\s*\*)\s*", "", cleaned)
    return cleaned


class SourceAdapter(Protocol):
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction: ...


class GenericAdapter:
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction:
        return CanonicalTransaction(
            source="generic",
            external_id=raw.get("external_id"),
            timestamp=_parse_dt(raw["timestamp"]),
            amount=_parse_amount(raw["amount"]),
            currency=raw.get("currency", "EUR"),
            raw_merchant=str(raw.get("raw_merchant") or raw.get("merchant") or "unknown"),
            description=str(raw.get("description") or ""),
            account_hint=raw.get("account_hint"),
        )


class AmexAdapter:
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction:
        merchant = raw.get("merchant") or raw.get("raw_merchant") or raw.get("extended_details") or "AMEX MERCHANT"
        return CanonicalTransaction(
            source="amex",
            external_id=raw.get("charge_id") or raw.get("external_id"),
            timestamp=_parse_dt(raw.get("date") or raw.get("timestamp")),
            amount=_parse_amount(raw["amount"]),
            currency=raw.get("currency", "EUR"),
            raw_merchant=str(merchant),
            description=str(raw.get("description") or raw.get("category_hint") or ""),
            account_hint=raw.get("card_last4") or raw.get("account_hint"),
        )


class AppleWalletAdapter:
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction:
        return CanonicalTransaction(
            source="apple_wallet",
            external_id=raw.get("transaction_identifier") or raw.get("external_id"),
            timestamp=_parse_dt(raw.get("transaction_date") or raw.get("timestamp")),
            amount=_parse_amount(raw["amount"]),
            currency=raw.get("currency_code") or raw.get("currency") or "EUR",
            raw_merchant=str(raw.get("merchant_name") or raw.get("raw_merchant") or "APPLE PAY"),
            description=str(raw.get("location") or raw.get("description") or ""),
            account_hint=raw.get("pass_identifier") or raw.get("account_hint"),
        )


class MastercardAdapter:
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction:
        return CanonicalTransaction(
            source="mastercard",
            external_id=raw.get("id") or raw.get("external_id"),
            timestamp=_parse_dt(raw.get("posted_at") or raw.get("timestamp")),
            amount=_parse_amount(raw["amount"]),
            currency=raw.get("currency", "EUR"),
            raw_merchant=str(raw.get("merchant_descriptor") or raw.get("raw_merchant") or "MASTERCARD"),
            description=str(raw.get("city") or raw.get("description") or ""),
            account_hint=raw.get("card_ending") or raw.get("account_hint"),
        )


class PayPalAdapter:
    def to_canonical(self, raw: dict[str, Any]) -> CanonicalTransaction:
        counterparty = raw.get("counterparty") or raw.get("merchant") or raw.get("raw_merchant") or "PAYPAL"
        note = raw.get("note") or raw.get("description") or ""
        return CanonicalTransaction(
            source="paypal",
            external_id=raw.get("transaction_id") or raw.get("external_id"),
            timestamp=_parse_dt(raw.get("created_at") or raw.get("timestamp")),
            amount=_parse_amount(raw["amount"]),
            currency=raw.get("currency", "EUR"),
            raw_merchant=str(counterparty),
            description=str(note),
            account_hint=raw.get("paypal_email") or raw.get("account_hint"),
        )


ADAPTERS: dict[SourceType, SourceAdapter] = {
    "generic": GenericAdapter(),
    "amex": AmexAdapter(),
    "apple_wallet": AppleWalletAdapter(),
    "mastercard": MastercardAdapter(),
    "paypal": PayPalAdapter(),
}


def get_adapter(source: SourceType) -> SourceAdapter:
    return ADAPTERS[source]
