"""Provider boundary. No real merchant integration is enabled at this stage."""
import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _


def require_demo():
    if not settings.DEBUG or settings.PAYMENTS_MODE != "demo":
        raise ValidationError(_("Payments are currently unavailable."))


def signature(body):
    key = hmac.digest(settings.SECRET_KEY.encode(), b"dars-local-payment-provider-v1", "sha256")
    return hmac.new(key, body, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Result:
    event_id: uuid.UUID
    payment_id: uuid.UUID
    order_id: uuid.UUID
    provider: str
    account: str
    reference: str
    amount: Decimal
    currency: str
    status: str


def verify_notification(body, supplied_signature):
    require_demo()
    if len(body) > 8192 or not re.fullmatch(r"[a-fA-F0-9]{64}", supplied_signature or "") or not hmac.compare_digest(signature(body), supplied_signature.lower()):
        raise ValidationError(_("Invalid payment notification."))
    try:
        data = json.loads(body, parse_float=Decimal)
        if not isinstance(data["amount"], str):
            raise ValueError
        amount = Decimal(data["amount"])
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.001")):
            raise ValueError
        if data["status"] not in {"approved", "declined", "cancelled"} or data["provider"] != "demo":
            raise ValueError
        result = Result(uuid.UUID(data["event_id"]), uuid.UUID(data["payment_id"]), uuid.UUID(data["order_id"]), data["provider"], data["account"], data["reference"], amount, data["currency"], data["status"])
        if not all(isinstance(value, str) and len(value) <= 100 for value in (result.account, result.reference, result.currency)):
            raise ValueError
        return result
    except (ValueError, TypeError, KeyError, InvalidOperation, UnicodeDecodeError):
        raise ValidationError(_("Invalid payment notification.")) from None


def demo_notification(sale):
    attempt = sale.attempt
    data = {"event_id": str(sale.pk), "payment_id": str(attempt.pk), "order_id": str(attempt.order_id), "provider": "demo", "account": attempt.account, "reference": attempt.reference, "amount": str(sale.amount), "currency": sale.currency, "status": sale.status}
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
