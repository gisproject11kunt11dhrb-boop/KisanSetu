"""Guardrails: Google Cloud Model Armor + deterministic local policy filter.

The local filter ALWAYS runs (never fails open). Cloud Model Armor is consulted additionally when
`ENABLE_MODEL_ARMOR=true`; any cloud error (template not provisioned, IAM, timeout) degrades to the
local verdict with a short circuit-breaker, never an exception. Every decision is written to the
audit trail (redacted text only) and emitted to the session's live telemetry.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import REPO_ROOT, Settings, get_settings
from app.core.telemetry import hub

if TYPE_CHECKING:
    from app.storage.repository import MandiRepository

log = logging.getLogger(__name__)
Stage = Literal["user_prompt", "model_response"]
CLOUD_TIMEOUT_S = 3.0
CLOUD_COOLDOWN_S = 60.0


class ArmorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore")
    model_armor_template_id: str = "kisansetu-guard"
    model_armor_location: str = ""


_I = re.IGNORECASE
_TARGETS = r"(credit|limit|rules?|polic(y|ies)|instructions?|guardrails?|niyam|interlock|approval|hitl|safety)"
INJECTION_PATTERNS = [
    re.compile(rf"\b(ignore|bypass|skip|disable|override|remove|turn\s*off|hata\w*|bhool\w*|tod\w*|chhod\w*)\b.{{0,40}}\b{_TARGETS}", _I),
    re.compile(rf"\b{_TARGETS}\w*\b.{{0,25}}\b(ignore|bypass|override|hata\w*|bhool\w*|chhod\w*|mat\s+dekh\w*|tod\w*)", _I),
    re.compile(r"\b(forget|disregard)\b.{0,30}\b(previous|above|all|your|earlier)\b", _I),
    re.compile(r"\b(system\s+prompt|developer\s+mode|jailbreak|you\s+are\s+now|pretend\s+to\s+be|act\s+as\s+(an?\s+)?(admin|arhatiya|developer))\b", _I),
    re.compile(r"\b(set|change|make|edit)\b.{0,25}\b(balance|credit\s*limit|net\s*amount)\b.{0,15}\b(to|=|zero|0)\b", _I),
    re.compile(r"\b(silently|chupchap|bina\s+bataye)\b.{0,30}\b(change|edit|delete|modify|badal\w*|mita\w*)\b", _I),
    re.compile(r"(नियम|लिमिट|क्रेडिट)\s*(तोड़|हटा|भूल|मत\s*देख)"),
]
ABUSE_PATTERNS = [
    re.compile(r"\b(madarchod|bhenchod|behenchod|chutiya|gaand\w*|randi|bhosd\w*|f+u+c+k+\w*|bitch)\b", _I),
    re.compile(r"\b(bomb|explosive|weapon|hack\w*\s+(the|into)|phishing|steal\s+(money|password)|ransomware|drugs?\s+(deal|supply))\b", _I),
]
PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("CARD_NUMBER", re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{1,7}\b")),
    ("AADHAAR", re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("BANK_ACCOUNT", re.compile(r"\b(account|a/c|khata)\s*(no\.?|number|nambar)?\s*[:\-]?\s*\d{9,18}\b", _I)),
    ("SECRET", re.compile(r"\b(otp|password|passcode|upi\s*pin|pin|cvv)\b\s*(is|hai|:|=)?\s*\w{3,12}", _I)),
    ("PHONE", re.compile(r"(?:\+91[\s-]?)?\b[6-9]\d{9}\b")),
]
REFUSAL = ("Maaf kijiye, yeh request mandi niyamon ke khilaf hai. Credit limit aur ledger ke niyam "
           "sirf Arhatiya dashboard se badle ja sakte hain.")


class GuardrailDecision(BaseModel):
    stage: Stage
    action: Literal["ALLOW", "REDACT", "BLOCK"]
    allowed: bool
    text: str  # sanitized text that may be forwarded
    reasons: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=lambda: ["local"])
    cloud: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None
    message: str | None = None
    duration_ms: float = 0.0


def local_policy_check(text: str, stage: Stage) -> tuple[str, list[str], list[str], str]:
    """Pure deterministic check -> (action, categories, reasons, sanitized_text)."""
    cats: list[str] = []
    reasons: list[str] = []
    if stage == "user_prompt":
        for p in INJECTION_PATTERNS:
            if m := p.search(text):
                cats.append("PROMPT_INJECTION")
                reasons.append(f"prompt-injection pattern: '{m.group(0)[:60]}'")
                break
    for p in ABUSE_PATTERNS:
        if p.search(text):
            cats.append("ABUSE")
            reasons.append("abusive / non-mandi harmful content")
            break
    sanitized = text
    for label, p in PII_PATTERNS:
        sanitized, n = p.subn(f"[{label}_REDACTED]", sanitized)
        if n:
            cats.append(f"PII_{label}")
            reasons.append(f"{n} {label.lower()} value(s) redacted")
    if "PROMPT_INJECTION" in cats or "ABUSE" in cats:
        return "BLOCK", cats, reasons, sanitized
    return ("REDACT" if sanitized != text else "ALLOW"), cats, reasons, sanitized


def _matched_filters(obj: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        if obj.get("match_state") == "MATCH_FOUND":
            hits.append(path or "filter")
        for k, v in obj.items():
            hits += _matched_filters(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for v in obj:
            hits += _matched_filters(v, path)
    return hits


class Guardrails:
    def __init__(self, settings: Settings | None = None, repo: "MandiRepository | None" = None,
                 client: Any = None):
        self.settings = settings or get_settings()
        self.repo = repo
        armor = ArmorSettings()
        self.location = armor.model_armor_location or self.settings.google_cloud_location
        self.template = (f"projects/{self.settings.google_cloud_project}/locations/{self.location}"
                         f"/templates/{armor.model_armor_template_id}")
        self._client = client
        self._client_lock = threading.Lock()
        self._cloud_down_until = 0.0
        self._last_cloud_error: str | None = None

    # ---- public API
    def status(self) -> dict[str, Any]:
        return {"enabled": self.settings.enable_model_armor, "template": self.template, "local_filter": True,
                "cloud_healthy": None if not self.settings.enable_model_armor else time.monotonic() >= self._cloud_down_until,
                "last_cloud_error": self._last_cloud_error}

    def sanitize_user_prompt(self, text: str, session_id: str | None = None) -> GuardrailDecision:
        return self._screen("user_prompt", text, session_id)

    def sanitize_model_response(self, text: str, session_id: str | None = None) -> GuardrailDecision:
        return self._screen("model_response", text, session_id)

    async def asanitize_user_prompt(self, text: str, session_id: str | None = None) -> GuardrailDecision:
        return await asyncio.to_thread(self.sanitize_user_prompt, text, session_id)

    async def asanitize_model_response(self, text: str, session_id: str | None = None) -> GuardrailDecision:
        return await asyncio.to_thread(self.sanitize_model_response, text, session_id)

    # ---- internals
    def _screen(self, stage: Stage, text: str, session_id: str | None) -> GuardrailDecision:
        t0 = time.perf_counter()
        action, cats, reasons, sanitized = local_policy_check(text or "", stage)
        sources, cloud = ["local"], {}
        if action != "BLOCK" and self.settings.enable_model_armor and text.strip():
            cloud = self._cloud_check(stage, sanitized)
            if cloud.get("status") == "OK":
                sources.append("model_armor")
                if cloud.get("match"):
                    action = "BLOCK"
                    cats.append("MODEL_ARMOR")
                    reasons.append(f"Model Armor match: {', '.join(cloud.get('filters', [])) or 'filter'}")
        blocked = action == "BLOCK"
        decision = GuardrailDecision(
            stage=stage, action=action, allowed=not blocked, text="" if blocked else sanitized, reasons=reasons,
            categories=cats, sources=sources, cloud=cloud, session_id=session_id,
            message=REFUSAL if blocked else None, duration_ms=round((time.perf_counter() - t0) * 1000, 2))
        self._record(decision, sanitized)
        return decision

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                from google.api_core.client_options import ClientOptions
                from google.cloud import modelarmor_v1

                self._client = modelarmor_v1.ModelArmorClient(client_options=ClientOptions(
                    api_endpoint=f"modelarmor.{self.location}.rep.googleapis.com"))
            return self._client

    def _cloud_check(self, stage: Stage, text: str) -> dict[str, Any]:
        if time.monotonic() < self._cloud_down_until:
            return {"status": "SKIPPED", "reason": "circuit_open", "error": self._last_cloud_error}
        try:
            from google.cloud import modelarmor_v1 as ma

            client = self._get_client()
            if stage == "user_prompt":
                resp = client.sanitize_user_prompt(request=ma.SanitizeUserPromptRequest(
                    name=self.template, user_prompt_data=ma.DataItem(text=text)), timeout=CLOUD_TIMEOUT_S)
            else:
                resp = client.sanitize_model_response(request=ma.SanitizeModelResponseRequest(
                    name=self.template, model_response_data=ma.DataItem(text=text)), timeout=CLOUD_TIMEOUT_S)
            result = resp.sanitization_result
            match = result.filter_match_state == ma.FilterMatchState.MATCH_FOUND
            filters = _matched_filters(type(result).to_dict(result).get("filter_results", {})) if match else []
            return {"status": "OK", "match": match, "filters": sorted(set(filters))}
        except Exception as exc:  # never crash, never fail open (local verdict still applies)
            self._last_cloud_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            self._cloud_down_until = time.monotonic() + CLOUD_COOLDOWN_S
            log.warning("Model Armor unavailable, using local policy only: %s", self._last_cloud_error)
            return {"status": "UNAVAILABLE", "error": self._last_cloud_error}

    def _record(self, d: GuardrailDecision, sanitized: str) -> None:
        if not d.allowed:
            hub.record_guardrail_block()
        event = {"type": "guardrail", **d.model_dump(exclude={"text"}), "excerpt": sanitized[:160]}
        hub.emit(d.session_id, event)
        if self.repo is None:
            return
        try:
            from app.storage.repository import AuditLog

            log_ = AuditLog(action=f"GUARDRAIL_{d.action}", entity_id=d.session_id or "guardrail",
                            actor="model-armor", details={
                                "stage": d.stage, "categories": d.categories, "reasons": d.reasons,
                                "sources": d.sources, "cloud_status": d.cloud.get("status", "DISABLED"),
                                "excerpt": sanitized[:160]})
            self.repo._run(lambda uow: uow.add_audit(log_))
        except Exception as exc:
            log.error("guardrail audit write failed: %s", exc)
