"""Append-only Mandi ledger storage.

All business rules (idempotency, credit interlock, duplicate gate, reversals, HITL approval)
live once in `MandiRepository` and run inside a backend transaction (`UnitOfWork`), so the
Firestore and SQLite backends behave identically. Money is Decimal, persisted as strings.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import sqlite3
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.policy import CreditCheckResult, DuplicateCheckResult, check_credit_limit, detect_duplicate_trade
from app.core.pricing import PricingValidationError, calculate_patti, money

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
ZERO = Decimal("0.00")
T = TypeVar("T")

EntryStatus = Literal["COMMITTED", "PENDING_OVERRIDE", "REVERSED"]
EntryType = Literal["SALE", "REVERSAL"]

CROP_CATALOG: dict[str, dict[str, Any]] = {
    "Onion": {"hsn": "07031010", "local": "कांदा / प्याज", "aliases": ["onion", "kanda", "kaanda", "pyaz", "pyaaz", "कांदा", "प्याज", "डुंगळी"]},
    "Potato": {"hsn": "07019000", "local": "बटाटा / आलू", "aliases": ["potato", "batata", "aloo", "alu", "बटाटा", "आलू", "બટાકા"]},
    "Tomato": {"hsn": "07020000", "local": "टोमॅटो / टमाटर", "aliases": ["tomato", "tamatar", "tameta", "टोमॅटो", "टमाटर", "ટામેટા"]},
}
_ALIAS = {a.lower(): name for name, c in CROP_CATALOG.items() for a in c["aliases"]}


def normalize_crop(crop: str) -> str:
    c = str(crop).strip()
    return _ALIAS.get(c.lower(), c.title())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def entry_id_for(idempotency_key: str) -> str:
    return "le_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]


def patti_id_for(idempotency_key: str) -> str:
    digest = int(hashlib.sha256(b"patti:" + idempotency_key.encode()).hexdigest(), 16)
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I ambiguity when read aloud
    return "KS-" + "".join(alphabet[(digest >> (5 * i)) & 31] for i in range(6))


# ----------------------------------------------------------------------------- models
class StorageError(Exception):
    code = "STORAGE_ERROR"

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": str(self)}


class NotFoundError(StorageError):
    code = "NOT_FOUND"


class LedgerStateError(StorageError):
    code = "INVALID_STATE"


class IdempotencyConflictError(StorageError):
    code = "IDEMPOTENCY_CONFLICT"


class Party(BaseModel):
    id: str
    name: str
    name_local: str = ""
    role: Literal["FARMER", "BUYER"]
    language: str = "hi"
    phone: str = ""
    village: str = ""
    gstin: str = ""
    credit_limit: Decimal = ZERO
    current_balance: Decimal = ZERO  # buyers: receivable; farmers: payable
    created_at: str = Field(default_factory=lambda: iso(utcnow()))


class TradeRequest(BaseModel):
    farmer_id: str
    buyer_id: str
    crop: str
    grade: str = "FAQ"
    quantity_quintals: Any
    rate_per_quintal: Any
    freight_deduction: Any = 0
    hammali_deduction: Any = 0


class LedgerEntry(BaseModel):
    id: str
    patti_id: str
    idempotency_key: str
    payload_hash: str = ""
    entry_type: EntryType
    status: EntryStatus
    farmer_id: str
    farmer_name: str
    buyer_id: str
    buyer_name: str
    crop: str
    crop_local: str = ""
    grade: str
    quantity_quintals: Decimal
    rate_per_quintal: Decimal
    gross_amount: Decimal
    freight_deduction: Decimal
    hammali_deduction: Decimal
    net_amount: Decimal
    created_at: str
    committed_at: str | None = None
    source: str = "VOICE"
    actor: str = "system"
    reason: str = ""
    reverses_entry_id: str | None = None
    reversed_by_entry_id: str | None = None
    corrects_entry_id: str | None = None
    override_id: str | None = None
    approved_by: str | None = None


# Only these fields may ever change on a persisted entry; everything financial is frozen.
_MUTABLE_ENTRY_FIELDS = {"status", "committed_at", "reversed_by_entry_id", "approved_by"}
_ALLOWED_TRANSITIONS = {("PENDING_OVERRIDE", "COMMITTED"), ("PENDING_OVERRIDE", "REVERSED"), ("COMMITTED", "REVERSED")}


class PendingOverride(BaseModel):
    id: str
    entry_id: str
    buyer_id: str
    status: Literal["OPEN", "APPROVED", "REJECTED"] = "OPEN"
    warning: dict[str, Any]
    projected_balance: Decimal
    credit_limit: Decimal
    created_at: str
    resolved_at: str | None = None
    resolved_by: str | None = None
    note: str = ""


class AuditLog(BaseModel):
    id: str = Field(default_factory=lambda: "al_" + uuid.uuid4().hex)
    ts: str = Field(default_factory=lambda: iso(utcnow()))
    action: str
    entity_id: str
    actor: str
    details: dict[str, Any] = Field(default_factory=dict)


class CommitResult(BaseModel):
    status: Literal["COMMITTED", "PENDING_OVERRIDE", "DUPLICATE_SUSPECTED", "REVERSED"]
    entry: LedgerEntry | None = None
    replayed: bool = False
    credit: CreditCheckResult | None = None
    duplicate: DuplicateCheckResult | None = None
    override_id: str | None = None
    warning: dict[str, Any] | None = None


def _dump(m: BaseModel) -> dict[str, Any]:
    return m.model_dump(mode="json")  # Decimal -> str, exact


# ------------------------------------------------------------------------ unit of work
class UnitOfWork(Protocol):
    """Transactional view. Implementations must allow all reads before any write (Firestore rule)."""

    def get_party(self, party_id: str) -> Party | None: ...
    def get_entry(self, entry_id: str) -> LedgerEntry | None: ...
    def get_override(self, override_id: str) -> PendingOverride | None: ...
    def entries_since(self, since_iso: str) -> list[LedgerEntry]: ...
    def insert_entry(self, entry: LedgerEntry) -> None: ...
    def update_entry(self, entry: LedgerEntry) -> None: ...
    def put_party(self, party: Party) -> None: ...
    def put_override(self, override: PendingOverride) -> None: ...
    def add_audit(self, log_: AuditLog) -> None: ...


class MandiRepository(ABC):
    backend_name = "abstract"

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    # ---- backend primitives
    @abstractmethod
    def _run(self, work: Callable[[UnitOfWork], T]) -> T: ...
    @abstractmethod
    def get_party(self, party_id: str) -> Party | None: ...
    @abstractmethod
    def list_parties(self, role: str | None = None) -> list[Party]: ...
    @abstractmethod
    def get_entry(self, entry_id: str) -> LedgerEntry | None: ...
    @abstractmethod
    def list_entries(self, since: datetime | None = None, until: datetime | None = None) -> list[LedgerEntry]: ...
    @abstractmethod
    def list_audit_logs(self, entity_id: str | None = None, limit: int = 500) -> list[AuditLog]: ...
    @abstractmethod
    def list_pending_overrides(self, status: str | None = "OPEN") -> list[PendingOverride]: ...

    # ---- helpers
    @staticmethod
    def _require_party(uow: UnitOfWork, party_id: str, role: str) -> Party:
        p = uow.get_party(party_id)
        if p is None or p.role != role:
            raise NotFoundError(f"{role.lower()} '{party_id}' not found")
        return p

    @staticmethod
    def _transition(uow: UnitOfWork, old: LedgerEntry, **changes: Any) -> LedgerEntry:
        if set(changes) - _MUTABLE_ENTRY_FIELDS:
            raise LedgerStateError(f"immutable ledger fields: {sorted(set(changes) - _MUTABLE_ENTRY_FIELDS)}")
        new_status = changes.get("status", old.status)
        if new_status != old.status and (old.status, new_status) not in _ALLOWED_TRANSITIONS:
            raise LedgerStateError(f"illegal transition {old.status} -> {new_status}")
        new = old.model_copy(update=changes)
        uow.update_entry(new)
        return new

    @staticmethod
    def _adjust_balances(uow: UnitOfWork, farmer: Party, buyer: Party, delta: Decimal) -> None:
        uow.put_party(buyer.model_copy(update={"current_balance": money(buyer.current_balance + delta)}))
        uow.put_party(farmer.model_copy(update={"current_balance": money(farmer.current_balance + delta)}))

    @staticmethod
    def _payload_hash(trade: TradeRequest, calc: Any) -> str:
        sig = [trade.farmer_id, trade.buyer_id, calc.crop, calc.grade, str(calc.quantity_quintals),
               str(calc.rate_per_quintal), str(calc.freight_deduction), str(calc.hammali_deduction)]
        return hashlib.sha256(json.dumps(sig).encode()).hexdigest()[:16]

    # ---- commands
    def commit_ledger_entry(
        self,
        trade: TradeRequest | dict[str, Any],
        idempotency_key: str,
        *,
        actor: str = "voice-agent",
        confirm_duplicate: bool = False,
        source: str = "VOICE",
        corrects_entry_id: str | None = None,
        now: datetime | None = None,
    ) -> CommitResult:
        """Idempotent append. Over-limit trades are persisted as PENDING_OVERRIDE (no balance change)."""
        if not idempotency_key or not idempotency_key.strip():
            raise PricingValidationError("MISSING_FIELD", "idempotency_key", "idempotency_key is required")
        trade = trade if isinstance(trade, TradeRequest) else TradeRequest.model_validate(trade)
        crop = normalize_crop(trade.crop)
        calc = calculate_patti(crop, trade.grade, trade.quantity_quintals, trade.rate_per_quintal,
                               trade.freight_deduction, trade.hammali_deduction)
        payload_hash = self._payload_hash(trade, calc)
        now = now or utcnow()
        entry_id = entry_id_for(idempotency_key)

        def work(uow: UnitOfWork) -> CommitResult:
            existing = uow.get_entry(entry_id)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise IdempotencyConflictError(f"idempotency_key '{idempotency_key}' reused with different trade data")
                return CommitResult(status=existing.status, entry=existing, replayed=True,
                                    override_id=existing.override_id)
            farmer = self._require_party(uow, trade.farmer_id, "FARMER")
            buyer = self._require_party(uow, trade.buyer_id, "BUYER")
            recent = [] if confirm_duplicate else uow.entries_since(
                iso(now - timedelta(seconds=self.settings.duplicate_window_seconds)))
            if not confirm_duplicate:
                dup = detect_duplicate_trade(
                    {"farmer_id": farmer.id, "buyer_id": buyer.id, "crop": calc.crop,
                     "quantity_quintals": calc.quantity_quintals, "rate_per_quintal": calc.rate_per_quintal},
                    [_dump(e) for e in recent], now=now, window_seconds=self.settings.duplicate_window_seconds)
                if dup.is_duplicate:
                    return CommitResult(status="DUPLICATE_SUSPECTED", duplicate=dup, warning={
                        "code": "DUPLICATE_TRADE", "requires_confirmation": True,
                        "matching_entry_id": dup.matching_entry_id,
                        "message": f"Identical trade recorded {dup.seconds_since:.0f}s ago. Confirm to record again."})

            credit = check_credit_limit(_dump(buyer), calc.net_amount)
            override_id = None if credit.allowed else "ov_" + entry_id[3:]
            entry = LedgerEntry(
                id=entry_id, patti_id=patti_id_for(idempotency_key), idempotency_key=idempotency_key,
                payload_hash=payload_hash, entry_type="SALE",
                status="COMMITTED" if credit.allowed else "PENDING_OVERRIDE",
                farmer_id=farmer.id, farmer_name=farmer.name, buyer_id=buyer.id, buyer_name=buyer.name,
                crop=calc.crop, crop_local=CROP_CATALOG.get(calc.crop, {}).get("local", ""), grade=calc.grade,
                quantity_quintals=calc.quantity_quintals, rate_per_quintal=calc.rate_per_quintal,
                gross_amount=calc.gross_amount, freight_deduction=calc.freight_deduction,
                hammali_deduction=calc.hammali_deduction, net_amount=calc.net_amount,
                created_at=iso(now), committed_at=iso(now) if credit.allowed else None,
                source=source, actor=actor, corrects_entry_id=corrects_entry_id, override_id=override_id)
            uow.insert_entry(entry)
            if credit.allowed:
                self._adjust_balances(uow, farmer, buyer, calc.net_amount)
                uow.add_audit(AuditLog(ts=iso(now), action="LEDGER_COMMIT", entity_id=entry.id, actor=actor,
                                       details={"patti_id": entry.patti_id, "net_amount": str(entry.net_amount),
                                                "buyer_balance_after": str(credit.projected_balance)}))
            else:
                uow.put_override(PendingOverride(
                    id=override_id, entry_id=entry.id, buyer_id=buyer.id, warning=credit.warning,
                    projected_balance=credit.projected_balance, credit_limit=credit.credit_limit, created_at=iso(now)))
                uow.add_audit(AuditLog(ts=iso(now), action="CREDIT_BLOCK", entity_id=entry.id, actor=actor,
                                       details={"override_id": override_id, **credit.warning,
                                                "projected_balance": str(credit.projected_balance)}))
            return CommitResult(status=entry.status, entry=entry, credit=credit, override_id=override_id,
                                warning=credit.warning)

        return self._run(work)

    def approve_override(self, override_id: str, approver: str, note: str = "",
                         now: datetime | None = None) -> LedgerEntry:
        """Explicit HITL (Arhatiya) approval: commit entry and update balances atomically."""
        if not approver or not approver.strip():
            raise LedgerStateError("approver identity is required for HITL override")
        now = now or utcnow()

        def work(uow: UnitOfWork) -> LedgerEntry:
            ov = uow.get_override(override_id)
            if ov is None:
                raise NotFoundError(f"override '{override_id}' not found")
            entry = uow.get_entry(ov.entry_id)
            if ov.status == "APPROVED":
                return entry  # idempotent replay
            if ov.status != "OPEN":
                raise LedgerStateError(f"override is {ov.status}")
            farmer = self._require_party(uow, entry.farmer_id, "FARMER")
            buyer = self._require_party(uow, entry.buyer_id, "BUYER")
            committed = self._transition(uow, entry, status="COMMITTED", committed_at=iso(now), approved_by=approver)
            self._adjust_balances(uow, farmer, buyer, entry.net_amount)
            uow.put_override(ov.model_copy(update={"status": "APPROVED", "resolved_at": iso(now),
                                                   "resolved_by": approver, "note": note}))
            uow.add_audit(AuditLog(ts=iso(now), action="OVERRIDE_APPROVED", entity_id=entry.id, actor=approver,
                                   details={"override_id": ov.id, "note": note, "net_amount": str(entry.net_amount),
                                            "buyer_balance_after": str(money(buyer.current_balance + entry.net_amount)),
                                            "credit_limit": str(buyer.credit_limit)}))
            return committed

        return self._run(work)

    def reject_override(self, override_id: str, approver: str, note: str = "",
                        now: datetime | None = None) -> LedgerEntry:
        now = now or utcnow()

        def work(uow: UnitOfWork) -> LedgerEntry:
            ov = uow.get_override(override_id)
            if ov is None:
                raise NotFoundError(f"override '{override_id}' not found")
            entry = uow.get_entry(ov.entry_id)
            if ov.status == "REJECTED":
                return entry
            if ov.status != "OPEN":
                raise LedgerStateError(f"override is {ov.status}")
            rejected = self._transition(uow, entry, status="REVERSED")
            uow.put_override(ov.model_copy(update={"status": "REJECTED", "resolved_at": iso(now),
                                                   "resolved_by": approver, "note": note}))
            uow.add_audit(AuditLog(ts=iso(now), action="OVERRIDE_REJECTED", entity_id=entry.id, actor=approver,
                                   details={"override_id": ov.id, "note": note}))
            return rejected

        return self._run(work)

    def reverse_ledger_entry(self, entry_id: str, reason: str, idempotency_key: str, *,
                             actor: str = "voice-agent", now: datetime | None = None) -> LedgerEntry:
        """Undo via a linked, negated REVERSAL entry. The original's amounts are never touched."""
        if not idempotency_key:
            raise PricingValidationError("MISSING_FIELD", "idempotency_key", "idempotency_key is required")
        now = now or utcnow()
        rev_id = entry_id_for(idempotency_key)

        def work(uow: UnitOfWork) -> LedgerEntry:
            existing = uow.get_entry(rev_id)
            if existing is not None:
                if existing.reverses_entry_id != entry_id:
                    raise IdempotencyConflictError(f"idempotency_key '{idempotency_key}' already used")
                return existing
            orig = uow.get_entry(entry_id)
            if orig is None:
                raise NotFoundError(f"ledger entry '{entry_id}' not found")
            if orig.entry_type != "SALE" or orig.status != "COMMITTED":
                raise LedgerStateError(f"only COMMITTED SALE entries can be reversed (got {orig.entry_type}/{orig.status})")
            farmer = self._require_party(uow, orig.farmer_id, "FARMER")
            buyer = self._require_party(uow, orig.buyer_id, "BUYER")
            rev = orig.model_copy(update={
                "id": rev_id, "patti_id": patti_id_for(idempotency_key), "idempotency_key": idempotency_key,
                "payload_hash": "", "entry_type": "REVERSAL", "status": "COMMITTED",
                "quantity_quintals": -orig.quantity_quintals, "gross_amount": -orig.gross_amount,
                "freight_deduction": -orig.freight_deduction, "hammali_deduction": -orig.hammali_deduction,
                "net_amount": -orig.net_amount, "created_at": iso(now), "committed_at": iso(now),
                "actor": actor, "reason": reason, "reverses_entry_id": orig.id, "reversed_by_entry_id": None,
                "corrects_entry_id": None, "override_id": None, "approved_by": None})
            uow.insert_entry(rev)
            self._transition(uow, orig, status="REVERSED", reversed_by_entry_id=rev.id)
            self._adjust_balances(uow, farmer, buyer, -orig.net_amount)
            uow.add_audit(AuditLog(ts=iso(now), action="LEDGER_REVERSAL", entity_id=orig.id, actor=actor,
                                   details={"reversal_entry_id": rev.id, "reason": reason,
                                            "net_amount": str(rev.net_amount)}))
            return rev

        return self._run(work)

    def correct_ledger_entry(self, entry_id: str, trade: TradeRequest | dict[str, Any], idempotency_key: str,
                             reason: str, *, actor: str = "voice-agent",
                             now: datetime | None = None) -> tuple[LedgerEntry, CommitResult]:
        """Correction = linked REVERSAL + fresh SALE (credit/duplicate gates re-applied)."""
        rev = self.reverse_ledger_entry(entry_id, reason, f"{idempotency_key}:reversal", actor=actor, now=now)
        result = self.commit_ledger_entry(trade, f"{idempotency_key}:sale", actor=actor, confirm_duplicate=True,
                                          corrects_entry_id=entry_id, now=now)
        return rev, result

    # ---- queries
    def daily_summary(self, day: date | None = None) -> dict[str, Any]:
        """Deterministic EOD analytics for a calendar day in IST (REVERSALs net out)."""
        day = day or utcnow().astimezone(IST).date()
        start = datetime.combine(day, time.min, IST)
        entries = [e for e in self.list_entries(start, start + timedelta(days=1)) if e.status != "PENDING_OVERRIDE"]
        crops: dict[str, dict[str, Any]] = {}
        for e in entries:
            c = crops.setdefault(e.crop, {"crop": e.crop, "crop_local": e.crop_local, "trades": 0,
                                          "quantity_quintals": Decimal("0"), "gross_amount": ZERO, "net_amount": ZERO})
            c["quantity_quintals"] += e.quantity_quintals
            c["gross_amount"] += e.gross_amount
            c["net_amount"] += e.net_amount
            if e.entry_type == "SALE" and e.status == "COMMITTED":
                c["trades"] += 1
        for c in crops.values():
            q = c["quantity_quintals"]
            c["avg_rate_per_quintal"] = money(c["gross_amount"] / q) if q else ZERO
        return {
            "date": day.isoformat(),
            "trades": sum(c["trades"] for c in crops.values()),
            "quantity_quintals": sum((c["quantity_quintals"] for c in crops.values()), Decimal("0")),
            "gross_amount": sum((c["gross_amount"] for c in crops.values()), ZERO),
            "net_amount": sum((c["net_amount"] for c in crops.values()), ZERO),
            "pending_overrides": len(self.list_pending_overrides("OPEN")),
            "by_crop": sorted(crops.values(), key=lambda c: c["net_amount"], reverse=True),
        }

    def export_enam_gst_csv(self, since: datetime | None = None, until: datetime | None = None) -> str:
        """eNAM / GST-ready CSV. Fresh vegetables (HSN 0701-0703) are GST-exempt (0%)."""
        cols = ["patti_id", "entry_id", "date_ist", "entry_type", "status", "farmer_id", "farmer_name",
                "buyer_id", "buyer_name", "buyer_gstin", "commodity", "hsn_code", "grade", "quantity_quintals",
                "rate_per_quintal", "gross_amount", "freight_deduction", "hammali_deduction", "net_amount",
                "gst_rate_percent", "gst_amount", "reverses_entry_id", "idempotency_key"]
        gstins = {p.id: p.gstin for p in self.list_parties("BUYER")}
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for e in self.list_entries(since, until):
            if e.status == "PENDING_OVERRIDE":
                continue
            w.writerow({
                "patti_id": e.patti_id, "entry_id": e.id,
                "date_ist": datetime.fromisoformat(e.created_at).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                "entry_type": e.entry_type, "status": e.status, "farmer_id": e.farmer_id,
                "farmer_name": e.farmer_name, "buyer_id": e.buyer_id, "buyer_name": e.buyer_name,
                "buyer_gstin": gstins.get(e.buyer_id, ""), "commodity": e.crop,
                "hsn_code": CROP_CATALOG.get(e.crop, {}).get("hsn", ""), "grade": e.grade,
                "quantity_quintals": e.quantity_quintals, "rate_per_quintal": e.rate_per_quintal,
                "gross_amount": e.gross_amount, "freight_deduction": e.freight_deduction,
                "hammali_deduction": e.hammali_deduction, "net_amount": e.net_amount,
                "gst_rate_percent": "0.00", "gst_amount": "0.00",
                "reverses_entry_id": e.reverses_entry_id or "", "idempotency_key": e.idempotency_key})
        return buf.getvalue()

    # ---- seed
    def seed_mandi_data(self, now: datetime | None = None) -> dict[str, Any]:
        """Idempotent demo seed. Buyer balances are as-of-now and already include the morning trades."""
        if self.list_parties():
            return {"seeded": False, "reason": "parties already present"}
        now = now or utcnow()
        parties = [
            Party(id="farmer_ramesh_patil", name="Ramesh Patil", name_local="रमेश पाटील", role="FARMER",
                  language="mr", phone="+919822000101", village="Lasalgaon, Nashik"),
            Party(id="farmer_sunita_devi", name="Sunita Devi", name_local="सुनीता देवी", role="FARMER",
                  language="hi", phone="+919415000202", village="Agra, Uttar Pradesh"),
            Party(id="farmer_harish_patel", name="Harish Patel", name_local="હરીશ પટેલ", role="FARMER",
                  language="gu", phone="+919825000303", village="Mahuva, Bhavnagar"),
            Party(id="buyer_x", name="Buyer X", name_local="बायर एक्स", role="BUYER", language="hi",
                  phone="+919890000404", gstin="27AABCX1234F1Z5",
                  credit_limit=Decimal("200000.00"), current_balance=Decimal("130000.00")),
            Party(id="buyer_sharma_agro", name="Sharma Agro Traders", name_local="शर्मा ॲग्रो ट्रेडर्स",
                  role="BUYER", language="hi", phone="+919890000505", gstin="27AAFCS5678K1Z2",
                  credit_limit=Decimal("500000.00"), current_balance=Decimal("110000.00")),
        ]
        today = now.astimezone(IST).date()
        if datetime.combine(today, time(8, 40), IST) > now:
            today -= timedelta(days=1)
        trades = [  # (farmer, buyer, crop, grade, qty, rate, freight, hammali, HH:MM IST)
            ("farmer_ramesh_patil", "buyer_sharma_agro", "Onion", "A", "25", "2100", "500", "250", (7, 5)),
            ("farmer_sunita_devi", "buyer_sharma_agro", "Potato", "FAQ", "30", "1350", "600", "300", (7, 20)),
            ("farmer_harish_patel", "buyer_x", "Tomato", "A", "18", "1600", "400", "180", (7, 40)),
            ("farmer_ramesh_patil", "buyer_x", "Onion", "B", "12", "1750", "240", "120", (8, 10)),
            ("farmer_sunita_devi", "buyer_sharma_agro", "Tomato", "B", "20", "1450", "350", "200", (8, 35)),
        ]
        by_id = {p.id: p for p in parties}

        def work(uow: UnitOfWork) -> int:
            for p in parties:
                uow.put_party(p)
            for n, (f, b, crop, grade, qty, rate, fr, ham, (hh, mm)) in enumerate(trades, 1):
                ts = datetime.combine(today, time(hh, mm), IST)
                key = f"seed:{today.isoformat()}:{n}"
                calc = calculate_patti(crop, grade, qty, rate, fr, ham)
                tr = TradeRequest(farmer_id=f, buyer_id=b, crop=crop, grade=grade, quantity_quintals=qty,
                                  rate_per_quintal=rate, freight_deduction=fr, hammali_deduction=ham)
                uow.insert_entry(LedgerEntry(
                    id=entry_id_for(key), patti_id=patti_id_for(key), idempotency_key=key,
                    payload_hash=self._payload_hash(tr, calc), entry_type="SALE", status="COMMITTED",
                    farmer_id=f, farmer_name=by_id[f].name, buyer_id=b, buyer_name=by_id[b].name,
                    crop=crop, crop_local=CROP_CATALOG[crop]["local"], grade=calc.grade,
                    quantity_quintals=calc.quantity_quintals, rate_per_quintal=calc.rate_per_quintal,
                    gross_amount=calc.gross_amount, freight_deduction=calc.freight_deduction,
                    hammali_deduction=calc.hammali_deduction, net_amount=calc.net_amount,
                    created_at=iso(ts), committed_at=iso(ts), source="SEED", actor="seed"))
            uow.add_audit(AuditLog(ts=iso(now), action="SEED", entity_id="mandi", actor="seed",
                                   details={"parties": len(parties), "trades": len(trades)}))
            return len(trades)

        return {"seeded": True, "parties": len(parties), "trades": self._run(work), "trade_date": today.isoformat()}


# ---------------------------------------------------------------------------- SQLite
_SCHEMA = """
CREATE TABLE IF NOT EXISTS parties (id TEXT PRIMARY KEY, role TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ledger_entries (
    id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ledger_created ON ledger_entries(created_at);
CREATE TABLE IF NOT EXISTS audit_logs (id TEXT PRIMARY KEY, ts TEXT NOT NULL, entity_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending_overrides (id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger_entries
    BEGIN SELECT RAISE(ABORT, 'ledger_entries is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
    BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
    BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
"""


class _SQLiteUoW:
    def __init__(self, conn: sqlite3.Connection):
        self.c = conn

    def _one(self, sql: str, arg: str) -> dict | None:
        row = self.c.execute(sql, (arg,)).fetchone()
        return json.loads(row[0]) if row else None

    def get_party(self, party_id: str) -> Party | None:
        d = self._one("SELECT data FROM parties WHERE id=?", party_id)
        return Party.model_validate(d) if d else None

    def get_entry(self, entry_id: str) -> LedgerEntry | None:
        d = self._one("SELECT data FROM ledger_entries WHERE id=?", entry_id)
        return LedgerEntry.model_validate(d) if d else None

    def get_override(self, override_id: str) -> PendingOverride | None:
        d = self._one("SELECT data FROM pending_overrides WHERE id=?", override_id)
        return PendingOverride.model_validate(d) if d else None

    def entries_since(self, since_iso: str) -> list[LedgerEntry]:
        rows = self.c.execute("SELECT data FROM ledger_entries WHERE created_at>=? ORDER BY created_at", (since_iso,))
        return [LedgerEntry.model_validate_json(r[0]) for r in rows]

    def insert_entry(self, entry: LedgerEntry) -> None:
        self.c.execute("INSERT INTO ledger_entries(id, idempotency_key, created_at, data) VALUES (?,?,?,?)",
                       (entry.id, entry.idempotency_key, entry.created_at, json.dumps(_dump(entry))))

    def update_entry(self, entry: LedgerEntry) -> None:
        cur = self.c.execute("UPDATE ledger_entries SET data=? WHERE id=?", (json.dumps(_dump(entry)), entry.id))
        if cur.rowcount != 1:
            raise NotFoundError(entry.id)

    def put_party(self, party: Party) -> None:
        self.c.execute("INSERT OR REPLACE INTO parties(id, role, data) VALUES (?,?,?)",
                       (party.id, party.role, json.dumps(_dump(party))))

    def put_override(self, override: PendingOverride) -> None:
        self.c.execute("INSERT OR REPLACE INTO pending_overrides(id, status, data) VALUES (?,?,?)",
                       (override.id, override.status, json.dumps(_dump(override))))

    def add_audit(self, log_: AuditLog) -> None:
        self.c.execute("INSERT INTO audit_logs(id, ts, entity_id, data) VALUES (?,?,?,?)",
                       (log_.id, log_.ts, log_.entity_id, json.dumps(_dump(log_))))


class SQLiteRepository(MandiRepository):
    backend_name = "sqlite"

    def __init__(self, settings: Settings | None = None, path: str | Path | None = None):
        super().__init__(settings)
        self.path = str(path or self.settings.sqlite_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self._conn.executescript(_SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def _run(self, work: Callable[[UnitOfWork], T]) -> T:
        with self._tx() as conn:
            return work(_SQLiteUoW(conn))

    def _rows(self, sql: str, args: tuple = ()) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute(sql, args).fetchall()]

    def get_party(self, party_id: str) -> Party | None:
        with self._lock:
            return _SQLiteUoW(self._conn).get_party(party_id)

    def list_parties(self, role: str | None = None) -> list[Party]:
        sql, args = ("SELECT data FROM parties WHERE role=? ORDER BY id", (role,)) if role else ("SELECT data FROM parties ORDER BY id", ())
        return [Party.model_validate_json(d) for d in self._rows(sql, args)]

    def get_entry(self, entry_id: str) -> LedgerEntry | None:
        with self._lock:
            return _SQLiteUoW(self._conn).get_entry(entry_id)

    def list_entries(self, since: datetime | None = None, until: datetime | None = None) -> list[LedgerEntry]:
        lo = iso(since) if since else ""
        hi = iso(until) if until else "￿"
        rows = self._rows("SELECT data FROM ledger_entries WHERE created_at>=? AND created_at<? ORDER BY created_at, rowid", (lo, hi))
        return [LedgerEntry.model_validate_json(d) for d in rows]

    def list_audit_logs(self, entity_id: str | None = None, limit: int = 500) -> list[AuditLog]:
        if entity_id:
            rows = self._rows("SELECT data FROM audit_logs WHERE entity_id=? ORDER BY ts, rowid LIMIT ?", (entity_id, limit))
        else:
            rows = self._rows("SELECT data FROM audit_logs ORDER BY ts, rowid LIMIT ?", (limit,))
        return [AuditLog.model_validate_json(d) for d in rows]

    def list_pending_overrides(self, status: str | None = "OPEN") -> list[PendingOverride]:
        sql, args = ("SELECT data FROM pending_overrides WHERE status=? ORDER BY rowid", (status,)) if status else ("SELECT data FROM pending_overrides ORDER BY rowid", ())
        return [PendingOverride.model_validate_json(d) for d in self._rows(sql, args)]

    def close(self) -> None:
        self._conn.close()


# ------------------------------------------------------------------------- Firestore
class _FirestoreUoW:
    def __init__(self, db: Any, tx: Any):
        self.db, self.tx = db, tx

    def _get(self, col: str, doc_id: str) -> dict | None:
        snap = self.db.collection(col).document(doc_id).get(transaction=self.tx)
        return snap.to_dict() if snap.exists else None

    def get_party(self, party_id: str) -> Party | None:
        d = self._get("parties", party_id)
        return Party.model_validate(d) if d else None

    def get_entry(self, entry_id: str) -> LedgerEntry | None:
        d = self._get("ledger_entries", entry_id)
        return LedgerEntry.model_validate(d) if d else None

    def get_override(self, override_id: str) -> PendingOverride | None:
        d = self._get("pending_overrides", override_id)
        return PendingOverride.model_validate(d) if d else None

    def entries_since(self, since_iso: str) -> list[LedgerEntry]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.db.collection("ledger_entries").where(filter=FieldFilter("created_at", ">=", since_iso))
        return [LedgerEntry.model_validate(s.to_dict()) for s in q.get(transaction=self.tx)]

    def insert_entry(self, entry: LedgerEntry) -> None:
        self.tx.create(self.db.collection("ledger_entries").document(entry.id), _dump(entry))

    def update_entry(self, entry: LedgerEntry) -> None:
        self.tx.set(self.db.collection("ledger_entries").document(entry.id), _dump(entry))

    def put_party(self, party: Party) -> None:
        self.tx.set(self.db.collection("parties").document(party.id), _dump(party))

    def put_override(self, override: PendingOverride) -> None:
        self.tx.set(self.db.collection("pending_overrides").document(override.id), _dump(override))

    def add_audit(self, log_: AuditLog) -> None:
        self.tx.create(self.db.collection("audit_logs").document(log_.id), _dump(log_))


class FirestoreRepository(MandiRepository):
    backend_name = "firestore"

    def __init__(self, settings: Settings | None = None, client: Any = None, probe: bool = True):
        super().__init__(settings)
        if client is None:
            from google.cloud import firestore

            client = firestore.Client(project=self.settings.google_cloud_project or None)
        self.db = client
        if probe:  # fail fast so the factory can fall back to SQLite
            list(self.db.collection("parties").limit(1).stream(timeout=5))

    def _run(self, work: Callable[[UnitOfWork], T]) -> T:
        from google.cloud import firestore

        @firestore.transactional
        def _fn(tx: Any) -> T:
            return work(_FirestoreUoW(self.db, tx))

        return _fn(self.db.transaction())

    def _docs(self, query: Any) -> list[dict]:
        return [s.to_dict() for s in query.stream()]

    def get_party(self, party_id: str) -> Party | None:
        s = self.db.collection("parties").document(party_id).get()
        return Party.model_validate(s.to_dict()) if s.exists else None

    def list_parties(self, role: str | None = None) -> list[Party]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.db.collection("parties")
        if role:
            q = q.where(filter=FieldFilter("role", "==", role))
        return sorted((Party.model_validate(d) for d in self._docs(q)), key=lambda p: p.id)

    def get_entry(self, entry_id: str) -> LedgerEntry | None:
        s = self.db.collection("ledger_entries").document(entry_id).get()
        return LedgerEntry.model_validate(s.to_dict()) if s.exists else None

    def list_entries(self, since: datetime | None = None, until: datetime | None = None) -> list[LedgerEntry]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.db.collection("ledger_entries")
        if since:
            q = q.where(filter=FieldFilter("created_at", ">=", iso(since)))
        if until:
            q = q.where(filter=FieldFilter("created_at", "<", iso(until)))
        return [LedgerEntry.model_validate(d) for d in self._docs(q.order_by("created_at"))]

    def list_audit_logs(self, entity_id: str | None = None, limit: int = 500) -> list[AuditLog]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.db.collection("audit_logs")
        if entity_id:  # equality-only query + in-memory sort avoids a composite index
            logs = [AuditLog.model_validate(d) for d in self._docs(q.where(filter=FieldFilter("entity_id", "==", entity_id)))]
            return sorted(logs, key=lambda a: a.ts)[:limit]
        return [AuditLog.model_validate(d) for d in self._docs(q.order_by("ts").limit(limit))]

    def list_pending_overrides(self, status: str | None = "OPEN") -> list[PendingOverride]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.db.collection("pending_overrides")
        if status:
            q = q.where(filter=FieldFilter("status", "==", status))
        return sorted((PendingOverride.model_validate(d) for d in self._docs(q)), key=lambda o: o.created_at)


# --------------------------------------------------------------------------- factory
_repo: MandiRepository | None = None
_repo_lock = threading.Lock()


def build_repository(settings: Settings | None = None) -> MandiRepository:
    settings = settings or get_settings()
    if settings.storage_backend == "firestore":
        try:
            return FirestoreRepository(settings)
        except Exception as exc:  # no creds / offline / API disabled
            log.warning("Firestore unavailable (%s); falling back to SQLite at %s", exc, settings.sqlite_path)
    return SQLiteRepository(settings)


def get_repository() -> MandiRepository:
    global _repo
    with _repo_lock:
        if _repo is None:
            _repo = build_repository()
        return _repo
