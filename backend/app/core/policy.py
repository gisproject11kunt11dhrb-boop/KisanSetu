"""Deterministic policy gates: credit-limit interlock and duplicate-trade detection."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from app.core.pricing import money

DUPLICATE_WINDOW_SECONDS = 120


class CreditCheckResult(BaseModel):
    allowed: bool
    buyer_id: str
    current_balance: Decimal
    credit_limit: Decimal
    trade_amount: Decimal
    projected_balance: Decimal
    headroom: Decimal
    excess: Decimal
    warning: dict[str, Any] | None = None


class DuplicateCheckResult(BaseModel):
    is_duplicate: bool
    requires_confirmation: bool
    matching_entry_id: str | None = None
    seconds_since: float | None = None


def check_credit_limit(buyer: Mapping[str, Any], net_amount: Any) -> CreditCheckResult:
    """HARD BLOCK when current_balance + net > credit_limit (equality is allowed)."""
    balance = money(buyer["current_balance"])
    limit = money(buyer["credit_limit"])
    amount = money(net_amount)
    projected = balance + amount
    allowed = projected <= limit
    excess = max(projected - limit, Decimal("0.00"))
    warning = None
    if not allowed:
        warning = {
            "code": "CREDIT_LIMIT_BREACH",
            "severity": "BLOCK",
            "requires_hitl": True,
            "buyer_id": buyer["id"],
            "buyer_name": buyer.get("name"),
            "message": (
                f"{buyer.get('name', buyer['id'])}: projected balance ₹{projected} exceeds "
                f"credit limit ₹{limit} by ₹{excess}. Arhatiya approval required."
            ),
        }
    return CreditCheckResult(
        allowed=allowed, buyer_id=buyer["id"], current_balance=balance, credit_limit=limit,
        trade_amount=amount, projected_balance=projected, headroom=limit - balance,
        excess=excess, warning=warning,
    )


def _aware(ts: datetime | str) -> datetime:
    dt = datetime.fromisoformat(ts) if isinstance(ts, str) else ts
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def detect_duplicate_trade(
    candidate: Mapping[str, Any],
    recent_entries: Iterable[Mapping[str, Any]],
    now: datetime | None = None,
    window_seconds: int = DUPLICATE_WINDOW_SECONDS,
) -> DuplicateCheckResult:
    """Same farmer + buyer + crop + qty + rate within `window_seconds` -> needs confirmation."""
    now = _aware(now or datetime.now(timezone.utc))
    key = (
        candidate.get("farmer_id"), candidate.get("buyer_id"),
        str(candidate["crop"]).strip().lower(),
        Decimal(str(candidate["quantity_quintals"])), money(candidate["rate_per_quintal"]),
    )
    best: DuplicateCheckResult | None = None
    for e in recent_entries:
        if e.get("entry_type") != "SALE" or e.get("status") == "REVERSED":
            continue
        ekey = (
            e.get("farmer_id"), e.get("buyer_id"), str(e["crop"]).strip().lower(),
            Decimal(str(e["quantity_quintals"])), money(e["rate_per_quintal"]),
        )
        if ekey != key:
            continue
        delta = (now - _aware(e["created_at"])).total_seconds()
        if 0 <= delta <= window_seconds and (best is None or delta < best.seconds_since):
            best = DuplicateCheckResult(
                is_duplicate=True, requires_confirmation=True,
                matching_entry_id=e["id"], seconds_since=delta,
            )
    return best or DuplicateCheckResult(is_duplicate=False, requires_confirmation=False)
