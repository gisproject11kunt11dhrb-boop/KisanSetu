"""Offline core suite: Decimal math, policy gates, append-only ledger, HITL, Patti PNG, WhatsApp."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from PIL import Image

from app.core import whatsapp
from app.core.config import Settings
from app.core.patti_gen import _inr, generate_patti, render_patti_png
from app.core.policy import check_credit_limit, detect_duplicate_trade
from app.core.pricing import PricingValidationError, calculate_patti
from app.storage import repository as repo_mod
from app.storage.repository import (
    IdempotencyConflictError,
    LedgerStateError,
    NotFoundError,
    SQLiteRepository,
    TradeRequest,
    build_repository,
    normalize_crop,
)

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=IST)
ONION_BREACH = dict(farmer_id="farmer_ramesh_patil", buyer_id="buyer_x", crop="Kaanda", grade="A",
                    quantity_quintals="40", rate_per_quintal="1970")
SHARMA_POTATO = dict(farmer_id="farmer_sunita_devi", buyer_id="buyer_sharma_agro", crop="batata", grade="FAQ",
                     quantity_quintals="22.5", rate_per_quintal="1412.50", freight_deduction="450.25",
                     hammali_deduction="180")


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    return Settings(storage_backend="sqlite", sqlite_path=tmp_path / "ledger.db", static_dir=tmp_path / "static",
                    gcs_patti_bucket="", whatsapp_token="", whatsapp_phone_number_id="",
                    public_base_url="http://testserver")


@pytest.fixture
def repo(settings):
    r = SQLiteRepository(settings)
    r.seed_mandi_data(now=NOW)
    yield r
    r.close()


def bal(repo, pid) -> Decimal:
    return repo.get_party(pid).current_balance


# ------------------------------------------------------------------------- pricing
def test_exact_decimal_math():
    c = calculate_patti("Onion", "A", 40, 1970)
    assert c.gross_amount == Decimal("78800.00") and c.net_amount == Decimal("78800.00")
    c = calculate_patti("Potato", "FAQ", "22.5", "1412.50", "450.25", "180")
    assert c.gross_amount == Decimal("31781.25")
    assert c.total_deductions == Decimal("630.25")
    assert c.net_amount == Decimal("31151.00")


def test_rounding_half_up_and_float_safety():
    assert calculate_patti("Tomato", "B", "12.5", "1987.35").gross_amount == Decimal("24841.88")  # .875 -> .88
    c = calculate_patti("Tomato", "B", 0.1, 0.3)  # binary float 0.1*0.3 != 0.03
    assert c.gross_amount == Decimal("0.03") and isinstance(c.gross_amount, Decimal)
    assert calculate_patti("Onion", "A", "1,000", "2,050").gross_amount == Decimal("2050000.00")


@pytest.mark.parametrize("qty,rate,code", [
    (0, 1000, "NON_POSITIVE_QUANTITY"), (-5, 1000, "NON_POSITIVE_QUANTITY"),
    (10, 0, "NON_POSITIVE_RATE"), (10, -1970, "NON_POSITIVE_RATE"),
    ("5000.01", 1000, "QUANTITY_OUTLIER"), (10, "100000.01", "RATE_OUTLIER"),
    ("abc", 1000, "INVALID_NUMBER"), (10, "NaN", "INVALID_NUMBER"), (True, 1000, "INVALID_NUMBER"),
])
def test_invalid_and_outlier_inputs_rejected(qty, rate, code):
    with pytest.raises(PricingValidationError) as ei:
        calculate_patti("Onion", "A", qty, rate)
    assert ei.value.code == code
    assert set(ei.value.to_dict()) == {"error", "field", "message", "value"}


def test_boundaries_and_deduction_rules():
    assert calculate_patti("Onion", "A", 5000, 100000).gross_amount == Decimal("500000000.00")
    with pytest.raises(PricingValidationError, match="cannot be negative"):
        calculate_patti("Onion", "A", 10, 2000, freight_deduction=-1)
    with pytest.raises(PricingValidationError) as ei:
        calculate_patti("Onion", "A", 1, 100, freight_deduction=60, hammali_deduction=40)
    assert ei.value.code == "DEDUCTIONS_EXCEED_GROSS"
    with pytest.raises(PricingValidationError):
        calculate_patti("  ", "A", 1, 100)


# -------------------------------------------------------------------------- policy
def test_credit_limit_interlock_math():
    buyer = {"id": "buyer_x", "name": "Buyer X", "credit_limit": "200000", "current_balance": "130000"}
    r = check_credit_limit(buyer, Decimal("78800"))
    assert not r.allowed and r.projected_balance == Decimal("208800.00") and r.excess == Decimal("8800.00")
    assert r.warning["code"] == "CREDIT_LIMIT_BREACH" and r.warning["requires_hitl"] is True
    assert check_credit_limit(buyer, "70000").allowed  # exactly at limit is allowed


def test_duplicate_detection_window():
    base = {"farmer_id": "f", "buyer_id": "b", "crop": "Onion", "quantity_quintals": "40", "rate_per_quintal": "1970"}
    prior = [{**base, "id": "e1", "entry_type": "SALE", "status": "COMMITTED", "crop": "onion",
              "quantity_quintals": "40.0", "rate_per_quintal": "1970.00", "created_at": (NOW - timedelta(seconds=90)).isoformat()}]
    d = detect_duplicate_trade(base, prior, now=NOW)
    assert d.is_duplicate and d.requires_confirmation and d.matching_entry_id == "e1"
    assert not detect_duplicate_trade(base, prior, now=NOW + timedelta(seconds=31)).is_duplicate  # 121s
    assert not detect_duplicate_trade({**base, "quantity_quintals": "41"}, prior, now=NOW).is_duplicate
    assert not detect_duplicate_trade(base, [{**prior[0], "status": "REVERSED"}], now=NOW).is_duplicate


# ------------------------------------------------------------------- repository
def test_seed_mandi_data(repo):
    farmers, buyers = repo.list_parties("FARMER"), repo.list_parties("BUYER")
    assert {p.name for p in farmers} == {"Ramesh Patil", "Sunita Devi", "Harish Patel"}
    assert {p.language for p in farmers} == {"mr", "hi", "gu"}
    bx = repo.get_party("buyer_x")
    assert (bx.credit_limit, bx.current_balance) == (Decimal("200000.00"), Decimal("130000.00"))
    assert bal(repo, "buyer_sharma_agro") == Decimal("110000.00")
    entries = repo.list_entries()
    assert len(entries) == 5 and {e.crop for e in entries} == {"Onion", "Potato", "Tomato"}
    assert repo.seed_mandi_data(now=NOW)["seeded"] is False and len(repo.list_entries()) == 5
    s = repo.daily_summary(NOW.date())
    assert s["trades"] == 5 and s["quantity_quintals"] == Decimal("105")
    assert s["gross_amount"] == sum((e.gross_amount for e in entries), Decimal("0"))
    assert {c["crop"] for c in s["by_crop"]} == {"Onion", "Potato", "Tomato"}


def test_commit_updates_balances_and_audits(repo):
    r = repo.commit_ledger_entry(SHARMA_POTATO, "utt-001", now=NOW)
    assert r.status == "COMMITTED" and not r.replayed
    e = r.entry
    assert e.crop == "Potato" and e.net_amount == Decimal("31151.00") and re.fullmatch(r"KS-[A-Z2-9]{6}", e.patti_id)
    assert bal(repo, "buyer_sharma_agro") == Decimal("141151.00")
    assert bal(repo, "farmer_sunita_devi") == Decimal("31151.00")
    assert [a.action for a in repo.list_audit_logs(e.id)] == ["LEDGER_COMMIT"]


def test_idempotency_replay(repo):
    first = repo.commit_ledger_entry(SHARMA_POTATO, "utt-xyz", now=NOW)
    again = repo.commit_ledger_entry(SHARMA_POTATO, "utt-xyz", now=NOW + timedelta(seconds=5))
    assert again.replayed and again.entry.id == first.entry.id and again.entry.patti_id == first.entry.patti_id
    assert bal(repo, "buyer_sharma_agro") == Decimal("141151.00")
    assert len(repo.list_entries()) == 6
    with pytest.raises(IdempotencyConflictError):
        repo.commit_ledger_entry({**SHARMA_POTATO, "quantity_quintals": "23"}, "utt-xyz", now=NOW)


def test_duplicate_trade_requires_confirmation(repo):
    repo.commit_ledger_entry(SHARMA_POTATO, "k1", now=NOW)
    dup = repo.commit_ledger_entry(SHARMA_POTATO, "k2", now=NOW + timedelta(seconds=45))
    assert dup.status == "DUPLICATE_SUSPECTED" and dup.entry is None and dup.warning["requires_confirmation"]
    assert len(repo.list_entries()) == 6  # nothing written
    ok = repo.commit_ledger_entry(SHARMA_POTATO, "k2", confirm_duplicate=True, now=NOW + timedelta(seconds=50))
    assert ok.status == "COMMITTED"
    later = repo.commit_ledger_entry(SHARMA_POTATO, "k3", now=NOW + timedelta(seconds=50 + 121))
    assert later.status == "COMMITTED"


def test_credit_block_then_hitl_override(repo):
    r = repo.commit_ledger_entry(ONION_BREACH, "utt-onion", now=NOW)
    assert r.status == "PENDING_OVERRIDE" and r.entry.status == "PENDING_OVERRIDE"
    assert r.credit.projected_balance == Decimal("208800.00") and r.warning["code"] == "CREDIT_LIMIT_BREACH"
    assert bal(repo, "buyer_x") == Decimal("130000.00")  # hard block: no balance change
    [ov] = repo.list_pending_overrides()
    assert ov.id == r.override_id and ov.entry_id == r.entry.id
    assert repo.daily_summary(NOW.date())["pending_overrides"] == 1
    assert "PENDING_OVERRIDE" not in repo.export_enam_gst_csv()

    with pytest.raises(LedgerStateError):
        repo.approve_override(ov.id, approver="  ")
    approved = repo.approve_override(ov.id, approver="Arhatiya Deshmukh", note="known buyer", now=NOW + timedelta(minutes=2))
    assert approved.status == "COMMITTED" and approved.approved_by == "Arhatiya Deshmukh"
    assert bal(repo, "buyer_x") == Decimal("208800.00")
    assert repo.list_pending_overrides() == [] and repo.list_pending_overrides("APPROVED")[0].resolved_by == "Arhatiya Deshmukh"
    repo.approve_override(ov.id, approver="Arhatiya Deshmukh")  # idempotent
    assert bal(repo, "buyer_x") == Decimal("208800.00")
    assert [a.action for a in repo.list_audit_logs(approved.id)] == ["CREDIT_BLOCK", "OVERRIDE_APPROVED"]
    with pytest.raises(NotFoundError):
        repo.approve_override("ov_missing", approver="x")


def test_reject_override(repo):
    r = repo.commit_ledger_entry(ONION_BREACH, "utt-reject", now=NOW)
    e = repo.reject_override(r.override_id, approver="Arhatiya", note="limit firm")
    assert e.status == "REVERSED" and bal(repo, "buyer_x") == Decimal("130000.00")
    with pytest.raises(LedgerStateError):
        repo.approve_override(r.override_id, approver="Arhatiya")


def test_append_only_reversal_undo(repo):
    sale = repo.commit_ledger_entry(SHARMA_POTATO, "s1", now=NOW).entry
    rev = repo.reverse_ledger_entry(sale.id, "wrong buyer", "undo-1", now=NOW + timedelta(seconds=30))
    assert rev.entry_type == "REVERSAL" and rev.reverses_entry_id == sale.id
    assert rev.net_amount == -sale.net_amount and rev.quantity_quintals == Decimal("-22.5")
    orig = repo.get_entry(sale.id)
    assert orig.status == "REVERSED" and orig.reversed_by_entry_id == rev.id
    assert orig.model_dump(exclude={"status", "reversed_by_entry_id"}) == sale.model_dump(exclude={"status", "reversed_by_entry_id"})
    assert bal(repo, "buyer_sharma_agro") == Decimal("110000.00") and bal(repo, "farmer_sunita_devi") == Decimal("0.00")
    assert repo.reverse_ledger_entry(sale.id, "wrong buyer", "undo-1").id == rev.id  # replay
    assert len(repo.list_entries()) == 7
    with pytest.raises(LedgerStateError):
        repo.reverse_ledger_entry(sale.id, "again", "undo-2")
    with pytest.raises(LedgerStateError):
        repo.reverse_ledger_entry(rev.id, "reverse a reversal", "undo-3")
    # net effect of sale + reversal on the day is zero for Potato beyond the seed trade
    potato = next(c for c in repo.daily_summary(NOW.date())["by_crop"] if c["crop"] == "Potato")
    assert potato["quantity_quintals"] == Decimal("30") and potato["trades"] == 1


def test_ledger_is_physically_append_only(repo, settings):
    e = repo.commit_ledger_entry(SHARMA_POTATO, "s-ao", now=NOW).entry
    with sqlite3.connect(settings.sqlite_path) as raw, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw.execute("DELETE FROM ledger_entries WHERE id=?", (e.id,))
    with pytest.raises(LedgerStateError, match="immutable"):
        repo._run(lambda uow: repo._transition(uow, uow.get_entry(e.id), net_amount=Decimal("1")))
    with pytest.raises(LedgerStateError, match="illegal transition"):
        repo._run(lambda uow: repo._transition(uow, uow.get_entry(e.id), status="PENDING_OVERRIDE"))


def test_correction_creates_reversal_and_new_sale(repo):
    sale = repo.commit_ledger_entry(SHARMA_POTATO, "c1", now=NOW).entry
    rev, new = repo.correct_ledger_entry(sale.id, {**SHARMA_POTATO, "rate_per_quintal": "1450"}, "fix-1",
                                         "rate misheard", now=NOW + timedelta(seconds=20))
    assert rev.reverses_entry_id == sale.id and new.status == "COMMITTED"
    assert new.entry.corrects_entry_id == sale.id and new.entry.gross_amount == Decimal("32625.00")
    assert bal(repo, "buyer_sharma_agro") == Decimal("110000.00") + new.entry.net_amount


def test_export_enam_gst_csv(repo):
    repo.commit_ledger_entry(SHARMA_POTATO, "csv-1", now=NOW)
    repo.commit_ledger_entry(ONION_BREACH, "csv-2", now=NOW)  # pending -> excluded
    rows = list(csv.DictReader(io.StringIO(repo.export_enam_gst_csv())))
    assert len(rows) == 6 and all(r["status"] == "COMMITTED" for r in rows)
    potato = next(r for r in rows if r["idempotency_key"] == "csv-1")
    assert potato["hsn_code"] == "07019000" and potato["net_amount"] == "31151.00"
    assert potato["buyer_gstin"] == "27AAFCS5678K1Z2" and potato["gst_amount"] == "0.00"


def test_crop_alias_normalisation():
    assert normalize_crop("Kaanda") == normalize_crop("प्याज") == "Onion"
    assert normalize_crop("batata") == "Potato" and normalize_crop("tamatar") == "Tomato"


def test_repository_factory_and_firestore_fallback(settings, monkeypatch):
    r = build_repository(settings)
    assert isinstance(r, SQLiteRepository)
    r.close()

    def boom(*a, **k):
        raise RuntimeError("no credentials")
    monkeypatch.setattr(repo_mod, "FirestoreRepository", boom)
    r = build_repository(settings.model_copy(update={"storage_backend": "firestore"}))
    assert r.backend_name == "sqlite"
    r.close()


def test_unknown_party_and_bad_trade(repo):
    with pytest.raises(NotFoundError):
        repo.commit_ledger_entry({**SHARMA_POTATO, "buyer_id": "farmer_ramesh_patil"}, "bad-1", now=NOW)
    with pytest.raises(PricingValidationError):
        repo.commit_ledger_entry({**SHARMA_POTATO, "quantity_quintals": "-3"}, "bad-2", now=NOW)
    assert len(repo.list_entries()) == 5


# ---------------------------------------------------------------- patti + whatsapp
def test_inr_formatting():
    assert _inr(Decimal("208800")) == "₹2,08,800.00"
    assert _inr(Decimal("12345678.5")) == "₹1,23,45,678.50"
    assert _inr(Decimal("-950")) == "-₹950.00"


@pytest.mark.parametrize("trade,key", [(SHARMA_POTATO, "png-1"), (ONION_BREACH, "png-2")])
def test_patti_png_generation(repo, settings, trade, key):
    e = repo.commit_ledger_entry(trade, key, now=NOW).entry
    art = generate_patti(e, repo.get_party(e.farmer_id), repo.get_party(e.buyer_id), settings=settings)
    assert art.storage == "local" and art.url == f"http://testserver/static/pattis/{e.patti_id}.png"
    data = open(art.path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and art.size_bytes == len(data)
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (1000, 1320)
        assert len(img.getcolors(1 << 20)) > 50  # real rendered content, not a blank canvas


def test_patti_renders_reversal(repo):
    sale = repo.commit_ledger_entry(SHARMA_POTATO, "r-png", now=NOW).entry
    rev = repo.reverse_ledger_entry(sale.id, "test", "r-png-undo", now=NOW)
    assert render_patti_png(rev)[:4] == b"\x89PNG"


def test_whatsapp_local_preview(repo, settings):
    e = repo.commit_ledger_entry({**SHARMA_POTATO, "farmer_id": "farmer_ramesh_patil"}, "wa-1", now=NOW).entry
    farmer = repo.get_party(e.farmer_id)
    art = generate_patti(e, farmer, repo.get_party(e.buyer_id), settings=settings)
    msg = whatsapp.send_patti(e, farmer, art, settings=settings)
    assert msg.delivery == {"mode": "local_preview", "status": "PREVIEW_ONLY"}
    assert msg.language == "mr" and "बटाटा" in msg.summary_local and "₹31,151.00" in msg.summary_local
    assert "31,151" in msg.audio_script and "Net ₹31,151.00" in msg.summary_en and msg.image_url == art.url
    assert whatsapp.recent_previews(1)[0].patti_id == e.patti_id
    assert whatsapp.preview_json(e.patti_id, settings)["audio_script"] == msg.audio_script


def test_whatsapp_cloud_api(repo, settings):
    e = repo.commit_ledger_entry(SHARMA_POTATO, "wa-2", now=NOW).entry
    farmer = repo.get_party(e.farmer_id)
    art = generate_patti(e, farmer, settings=settings)
    cfg = settings.model_copy(update={"whatsapp_token": "test-token", "whatsapp_phone_number_id": "123"})
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"], seen["body"], seen["url"] = req.headers["authorization"], json.loads(req.content), str(req.url)
        return httpx.Response(200, json={"messages": [{"id": "wamid.TEST"}]})

    msg = whatsapp.send_patti(e, farmer, art, settings=cfg, transport=httpx.MockTransport(handler))
    assert msg.delivery["status"] == "SENT" and msg.delivery["provider_message_id"] == "wamid.TEST"
    assert seen["auth"] == "Bearer test-token" and seen["url"].endswith("/123/messages")
    assert seen["body"]["type"] == "image" and seen["body"]["image"]["link"] == art.url
    assert seen["body"]["to"] == "919415000202" and msg.language == "hi"

    fail = whatsapp.send_patti(e, farmer, art, settings=cfg,
                               transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"error": {"message": "bad token"}})))
    assert fail.delivery["status"] == "FAILED" and fail.delivery["http_status"] == 401
