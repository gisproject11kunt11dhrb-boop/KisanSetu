"""Bilingual (Devanagari + English) Mandi Patti PNG receipt renderer.

Indic conjuncts need complex shaping (libraqm). When Pillow lacks raqm, or no Indic font is
installed, any Indic text that would render incorrectly is dropped in favour of English.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFont, features
from pydantic import BaseModel

from app.core.config import Settings, get_settings

if TYPE_CHECKING:
    from app.storage.repository import LedgerEntry, Party

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
W, H = 1000, 1320

# Entries are "path" or "path#ttc_index". Helvetica/DejaVu/Noto carry the ₹ glyph; Arial does not.
LATIN_FONTS = [
    "/System/Library/Fonts/Helvetica.ttc#0",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
]
LATIN_BOLD_FONTS = [
    "/System/Library/Fonts/Helvetica.ttc#1",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
] + LATIN_FONTS
INDIC_FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/DevanagariMT.ttc",
    "/System/Library/Fonts/Kohinoor.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
]

# Codepoints that require reordering/conjunct formation (viramas, pre-base vowel signs, nukta).
_SHAPING_CHARS = {"्", "ि", "़", "્", "િ", "઼"}

STATUS_STYLE = {
    "COMMITTED": ("#15803d", "COMMITTED  ·  जमा"),
    "PENDING_OVERRIDE": ("#b45309", "PENDING ARHATIYA APPROVAL"),
    "REVERSED": ("#b91c1c", "REVERSED  ·  रद्द"),
}


class PattiArtifact(BaseModel):
    patti_id: str
    url: str
    storage: str  # "gcs" | "local"
    path: str | None = None
    width: int = W
    height: int = H
    size_bytes: int


def _first_font(paths: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont | None:
    for entry in paths:
        p, _, idx = entry.partition("#")
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size, index=int(idx or 0))
            except OSError:
                continue
    return None


@lru_cache(maxsize=64)
def _font(size: int, bold: bool = False, indic: bool = False):
    f = _first_font(INDIC_FONTS if indic else (LATIN_BOLD_FONTS if bold else LATIN_FONTS), size)
    if f is None and not indic:
        f = ImageFont.load_default(size=size)
    return f


@lru_cache(maxsize=64)
def _has_glyph(font, ch: str) -> bool:
    """True unless `ch` renders identically to the font's .notdef (tofu) glyph."""
    try:
        return bytes(font.getmask(ch)) != bytes(font.getmask("\U0010fffd"))
    except Exception:
        return False


def _font_for(s: str, size: int, bold: bool):
    f = _font(size, bold=bold, indic=_is_indic(s)) if _renderable(s) else _font(size, bold=bold)
    if "₹" in s and not _has_glyph(f, "₹"):
        for alt in (_font(size), _first_font(["/System/Library/Fonts/Kohinoor.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"], size)):
            if alt is not None and _has_glyph(alt, "₹"):
                return alt, s
        return f, s.replace("₹", "Rs.")
    return f, s


@lru_cache(maxsize=1)
def indic_supported() -> bool:
    return _font(20, indic=True) is not None


def _is_indic(text: str) -> bool:
    return any("ऀ" <= ch <= "૿" for ch in text)


def _renderable(text: str) -> bool:
    if not _is_indic(text):
        return True
    if not indic_supported():
        return False
    return features.check("raqm") or not (set(text) & _SHAPING_CHARS)


def _bi(en: str, local: str) -> str:
    """'English / स्थानिक' when the local text renders correctly, else English only."""
    return f"{en} / {local}" if local and _renderable(local) else en


def _inr(amount) -> str:
    """Indian digit grouping: 208800.5 -> 2,08,800.50"""
    neg = amount < 0
    whole, frac = f"{abs(amount):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    s = ",".join(groups + [tail]) if groups else tail
    return f"{'-' if neg else ''}₹{s}.{frac}"


def render_patti_png(entry: "LedgerEntry", farmer: "Party | None" = None, buyer: "Party | None" = None) -> bytes:
    img = Image.new("RGB", (W, H), "#fbfaf5")
    d = ImageDraw.Draw(img)

    def text(xy, s, size, fill="#1f2937", bold=False, anchor="la"):
        f, s = _font_for(s, size, bold)
        d.text(xy, s, font=f, fill=fill, anchor=anchor)

    # Header
    d.rectangle([0, 0, W, 170], fill="#14532d")
    text((50, 42), "KISAN-SETU", 46, "#fefce8", bold=True)
    text((50, 108), _bi("Digital Mandi Patti", "मंडी पावती"), 30, "#bbf7d0")
    text((W - 50, 50), entry.patti_id, 40, "#fde68a", bold=True, anchor="ra")
    ts = datetime.fromisoformat(entry.committed_at or entry.created_at).astimezone(IST)
    text((W - 50, 112), ts.strftime("%d %b %Y, %I:%M %p IST"), 24, "#dcfce7", anchor="ra")

    # Status badge
    color, label = STATUS_STYLE.get(entry.status, ("#374151", entry.status))
    if entry.entry_type == "REVERSAL":
        color, label = "#b91c1c", "REVERSAL ENTRY"
    label = label if _renderable(label) else label.split("  ·  ")[0]
    bw = int(d.textlength(label, font=_font(26, bold=True, indic=_is_indic(label)) or _font(26, bold=True))) + 60
    d.rounded_rectangle([50, 200, 50 + bw, 252], radius=26, fill=color)
    text((50 + bw // 2, 226), label, 26, "#ffffff", bold=True, anchor="mm")

    # Parties
    y = 290
    for en, local, name, name_local, extra in (
        ("Farmer", "शेतकरी", entry.farmer_name, farmer.name_local if farmer else "", farmer.village if farmer else ""),
        ("Buyer", "खरेदीदार", entry.buyer_name, buyer.name_local if buyer else "", f"GSTIN {buyer.gstin}" if buyer and buyer.gstin else ""),
    ):
        text((50, y), _bi(en.upper(), local), 22, "#6b7280")
        text((50, y + 34), _bi(name, name_local), 34, bold=True)
        if extra:
            text((W - 50, y + 42), extra, 22, "#6b7280", anchor="ra")
        y += 110

    # Line items
    d.line([50, y, W - 50, y], fill="#d1d5db", width=2)
    y += 24
    crop_label = _bi(entry.crop, entry.crop_local.split(" / ")[0] if entry.crop_local else "")
    rows = [
        (_bi("Crop", "पीक"), f"{crop_label}  ·  Grade {entry.grade}"),
        (_bi("Quantity", "वजन"), f"{entry.quantity_quintals.normalize():f} quintal"),
        (_bi("Rate", "भाव"), f"{_inr(entry.rate_per_quintal)} / quintal"),
        (_bi("Gross Amount", "एकूण रक्कम"), _inr(entry.gross_amount)),
        (_bi("Freight", "भाडे"), f"- {_inr(entry.freight_deduction)}"),
        (_bi("Hammali", "हमाली"), f"- {_inr(entry.hammali_deduction)}"),
    ]
    for label_, value in rows:
        text((50, y), label_, 28, "#374151")
        text((W - 50, y), value, 28, "#111827", bold=True, anchor="ra")
        y += 62
    d.line([50, y, W - 50, y], fill="#d1d5db", width=2)

    # Net total
    y += 30
    d.rounded_rectangle([50, y, W - 50, y + 140], radius=18, fill="#ecfdf5", outline="#15803d", width=3)
    text((80, y + 30), _bi("NET PAYABLE", "निव्वळ रक्कम"), 28, "#166534", bold=True)
    text((W - 80, y + 70), _inr(entry.net_amount), 56, "#14532d", bold=True, anchor="rm")
    y += 180

    if entry.status == "PENDING_OVERRIDE":
        text((50, y), "Credit limit exceeded — not posted until Arhatiya approves.", 24, "#b45309", bold=True)
        y += 44
    if entry.approved_by:
        text((50, y), f"HITL override approved by {entry.approved_by}", 24, "#15803d")
        y += 44
    if entry.reverses_entry_id:
        text((50, y), f"Reverses entry {entry.reverses_entry_id}  ·  {entry.reason}", 22, "#b91c1c")

    # Footer
    d.rectangle([0, H - 90, W, H], fill="#f3f4f6")
    text((50, H - 62), f"Entry {entry.id}  ·  {entry.entry_type}", 20, "#6b7280")
    text((50, H - 34), "Computed with deterministic Decimal arithmetic · Append-only ledger", 18, "#9ca3af")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _upload_gcs(bucket: str, name: str, data: bytes) -> str:
    from google.cloud import storage

    blob = storage.Client().bucket(bucket).blob(name)
    blob.cache_control = "public, max-age=31536000, immutable"
    blob.upload_from_string(data, content_type="image/png")
    return f"https://storage.googleapis.com/{bucket}/{name}"


def generate_patti(
    entry: "LedgerEntry",
    farmer: "Party | None" = None,
    buyer: "Party | None" = None,
    settings: Settings | None = None,
) -> PattiArtifact:
    """Render the patti and upload to GCS (if configured), else save under backend/static/pattis/."""
    settings = settings or get_settings()
    data = render_patti_png(entry, farmer, buyer)
    filename = f"{entry.patti_id}.png"
    if settings.gcs_patti_bucket:
        try:
            url = _upload_gcs(settings.gcs_patti_bucket, f"pattis/{filename}", data)
            return PattiArtifact(patti_id=entry.patti_id, url=url, storage="gcs", size_bytes=len(data))
        except Exception as exc:
            log.warning("GCS upload failed (%s); saving patti locally", exc)
    out_dir = Path(settings.static_dir) / "pattis"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    path.write_bytes(data)
    return PattiArtifact(
        patti_id=entry.patti_id, url=f"{settings.public_base_url.rstrip('/')}/static/pattis/{filename}",
        storage="local", path=str(path), size_bytes=len(data))
