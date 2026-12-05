"""Deterministic Decimal arithmetic for Mandi Patti. The LLM never computes money."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict

PAISA = Decimal("0.01")
MAX_QUANTITY_QUINTALS = Decimal("5000")
MAX_RATE_PER_QUINTAL = Decimal("100000")


class PricingValidationError(ValueError):
    """Structured validation failure suitable for returning to an agent/UI."""

    def __init__(self, code: str, field: str, message: str, value: Any = None):
        super().__init__(message)
        self.code, self.field, self.message, self.value = code, field, message, value

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": self.code,
            "field": self.field,
            "message": self.message,
            "value": None if self.value is None else str(self.value),
        }


class PattiCalculation(BaseModel):
    model_config = ConfigDict(frozen=True)

    crop: str
    grade: str
    quantity_quintals: Decimal
    rate_per_quintal: Decimal
    gross_amount: Decimal
    freight_deduction: Decimal
    hammali_deduction: Decimal
    total_deductions: Decimal
    net_amount: Decimal


def money(value: Any) -> Decimal:
    return to_decimal(value, "amount").quantize(PAISA, rounding=ROUND_HALF_UP)


def to_decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise PricingValidationError("INVALID_NUMBER", field, f"{field} must be numeric", value)
    try:
        # str() avoids binary-float artefacts (e.g. 0.1 -> 0.1000000000000000055...)
        d = value if isinstance(value, Decimal) else Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError, TypeError):
        raise PricingValidationError("INVALID_NUMBER", field, f"{field} must be numeric", value) from None
    if not d.is_finite():
        raise PricingValidationError("INVALID_NUMBER", field, f"{field} must be finite", value)
    return d


def calculate_patti(
    crop: str,
    grade: str,
    quantity_quintals: Any,
    rate_per_quintal: Any,
    freight_deduction: Any = 0,
    hammali_deduction: Any = 0,
) -> PattiCalculation:
    """gross = qty * rate; net = gross - freight - hammali (INR, 2dp, ROUND_HALF_UP)."""
    if not crop or not str(crop).strip():
        raise PricingValidationError("MISSING_FIELD", "crop", "crop is required")
    qty = to_decimal(quantity_quintals, "quantity_quintals")
    rate = to_decimal(rate_per_quintal, "rate_per_quintal")
    freight = to_decimal(freight_deduction or 0, "freight_deduction")
    hammali = to_decimal(hammali_deduction or 0, "hammali_deduction")

    if qty <= 0:
        raise PricingValidationError("NON_POSITIVE_QUANTITY", "quantity_quintals", "Quantity must be greater than zero", qty)
    if rate <= 0:
        raise PricingValidationError("NON_POSITIVE_RATE", "rate_per_quintal", "Rate must be greater than zero", rate)
    if qty > MAX_QUANTITY_QUINTALS:
        raise PricingValidationError("QUANTITY_OUTLIER", "quantity_quintals", f"Quantity exceeds {MAX_QUANTITY_QUINTALS} quintals; please confirm", qty)
    if rate > MAX_RATE_PER_QUINTAL:
        raise PricingValidationError("RATE_OUTLIER", "rate_per_quintal", f"Rate exceeds ₹{MAX_RATE_PER_QUINTAL}/quintal; please confirm", rate)
    for name, val in (("freight_deduction", freight), ("hammali_deduction", hammali)):
        if val < 0:
            raise PricingValidationError("NEGATIVE_DEDUCTION", name, f"{name} cannot be negative", val)

    gross = (qty * rate).quantize(PAISA, rounding=ROUND_HALF_UP)
    freight, hammali = freight.quantize(PAISA, ROUND_HALF_UP), hammali.quantize(PAISA, ROUND_HALF_UP)
    deductions = freight + hammali
    net = gross - deductions
    if net <= 0:
        raise PricingValidationError("DEDUCTIONS_EXCEED_GROSS", "net_amount", "Deductions exceed gross amount", net)

    return PattiCalculation(
        crop=str(crop).strip(),
        grade=str(grade or "").strip() or "FAQ",
        quantity_quintals=qty,
        rate_per_quintal=rate.quantize(PAISA, ROUND_HALF_UP),
        gross_amount=gross,
        freight_deduction=freight,
        hammali_deduction=hammali,
        total_deductions=deductions,
        net_amount=net,
    )
