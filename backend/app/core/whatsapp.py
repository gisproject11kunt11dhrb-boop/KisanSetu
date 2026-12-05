"""WhatsApp delivery of Mandi Pattis.

Always stores a rich local preview (image URL + bilingual text + localized audio script) for
instant demo rendering; additionally sends via Meta WhatsApp Business Cloud API when
`WHATSAPP_TOKEN` + `WHATSAPP_PHONE_NUMBER_ID` are configured. Delivery failures never raise.
"""
from __future__ import annotations

import json
import logging
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.patti_gen import PattiArtifact, _inr

if TYPE_CHECKING:
    from app.storage.repository import LedgerEntry, Party

log = logging.getLogger(__name__)
GRAPH_URL = "https://graph.facebook.com/{version}/{phone_id}/messages"

CROP_NAMES = {
    "Onion": {"mr": "कांदा", "hi": "प्याज", "gu": "ડુંગળી"},
    "Potato": {"mr": "बटाटा", "hi": "आलू", "gu": "બટાકા"},
    "Tomato": {"mr": "टोमॅटो", "hi": "टमाटर", "gu": "ટામેટા"},
}
TEMPLATES = {
    "mr": {
        "text": "नमस्कार {name}, तुमचा {crop} {qty} क्विंटल {rate} प्रति क्विंटल दराने {buyer} यांना विकला. "
                "भाडे व हमाली वजा करून निव्वळ रक्कम {net}. पट्टी क्र. {patti}.",
        "audio": "नमस्कार {name}. तुमचा {qty} क्विंटल {crop}, {rate_words} रुपये क्विंटल भावाने विकला गेला. "
                 "सर्व कपात करून तुम्हाला {net_words} रुपये मिळतील. पट्टी क्रमांक {patti}. धन्यवाद.",
        "pending": "ही नोंद अडत्यांच्या मंजुरीसाठी प्रलंबित आहे.",
        "reversed": "ही नोंद रद्द करण्यात आली आहे.",
    },
    "hi": {
        "text": "नमस्ते {name}, आपका {crop} {qty} क्विंटल {rate} प्रति क्विंटल के भाव पर {buyer} को बिका. "
                "भाड़ा और हम्माली काटकर कुल रकम {net}. पट्टी नं. {patti}.",
        "audio": "नमस्ते {name}. आपका {qty} क्विंटल {crop}, {rate_words} रुपये क्विंटल के भाव से बिका है. "
                 "सारी कटौती के बाद आपको {net_words} रुपये मिलेंगे. पट्टी नंबर {patti}. धन्यवाद.",
        "pending": "यह सौदा आढ़तिया की मंज़ूरी के लिए रुका हुआ है.",
        "reversed": "यह एंट्री रद्द कर दी गई है.",
    },
    "gu": {
        "text": "નમસ્તે {name}, તમારો {crop} {qty} ક્વિન્ટલ {rate} પ્રતિ ક્વિન્ટલના ભાવે {buyer}ને વેચાયો. "
                "ભાડું અને હમાલી બાદ કરતાં ચોખ્ખી રકમ {net}. પટ્ટી નં. {patti}.",
        "audio": "નમસ્તે {name}. તમારો {qty} ક્વિન્ટલ {crop}, {rate_words} રૂપિયે ક્વિન્ટલના ભાવે વેચાયો છે. "
                 "બધી કપાત પછી તમને {net_words} રૂપિયા મળશે. પટ્ટી નંબર {patti}. આભાર.",
        "pending": "આ સોદો આડતિયાની મંજૂરી માટે બાકી છે.",
        "reversed": "આ એન્ટ્રી રદ કરવામાં આવી છે.",
    },
}


class WhatsAppMessage(BaseModel):
    patti_id: str
    to: str
    language: str
    image_url: str
    summary_en: str
    summary_local: str
    caption: str
    audio_script: str
    status: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    delivery: dict[str, Any] = Field(default_factory=dict)


_previews: deque[WhatsAppMessage] = deque(maxlen=200)
_lock = threading.Lock()


def _qty(q) -> str:
    return f"{q.normalize():f}"


def build_message(entry: "LedgerEntry", farmer: "Party", patti: PattiArtifact) -> WhatsAppMessage:
    lang = farmer.language if farmer.language in TEMPLATES else "hi"
    t = TEMPLATES[lang]
    crop_local = CROP_NAMES.get(entry.crop, {}).get(lang, entry.crop)
    name = farmer.name_local or farmer.name
    fields = dict(name=name, crop=crop_local, qty=_qty(entry.quantity_quintals), rate=_inr(entry.rate_per_quintal),
                  net=_inr(entry.net_amount), buyer=entry.buyer_name, patti=entry.patti_id,
                  rate_words=_inr(entry.rate_per_quintal).removeprefix("₹").removesuffix(".00"),
                  net_words=_inr(entry.net_amount).removeprefix("₹").removesuffix(".00"))
    local, audio = t["text"].format(**fields), t["audio"].format(**fields)
    if entry.status == "PENDING_OVERRIDE":
        local, audio = f"{local} {t['pending']}", f"{audio} {t['pending']}"
    elif entry.status == "REVERSED" or entry.entry_type == "REVERSAL":
        local, audio = f"{local} {t['reversed']}", f"{audio} {t['reversed']}"
    english = (f"Kisan-Setu Patti {entry.patti_id}: {entry.farmer_name} sold {_qty(entry.quantity_quintals)} qtl "
               f"{entry.crop} (Grade {entry.grade}) to {entry.buyer_name} @ {_inr(entry.rate_per_quintal)}/qtl. "
               f"Gross {_inr(entry.gross_amount)} - freight {_inr(entry.freight_deduction)} - hammali "
               f"{_inr(entry.hammali_deduction)} = Net {_inr(entry.net_amount)}. Status: {entry.status}.")
    return WhatsAppMessage(patti_id=entry.patti_id, to=farmer.phone, language=lang, image_url=patti.url,
                           summary_en=english, summary_local=local, caption=f"{local}\n\n{english}",
                           audio_script=audio, status=entry.status)


def _store_preview(msg: WhatsAppMessage, settings: Settings) -> None:
    with _lock:
        _previews.append(msg)
    out = Path(settings.static_dir) / "whatsapp"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{msg.patti_id}.json").write_text(msg.model_dump_json(indent=2), encoding="utf-8")


def recent_previews(limit: int = 20) -> list[WhatsAppMessage]:
    with _lock:
        return list(_previews)[-limit:][::-1]


def _send_cloud_api(msg: WhatsAppMessage, settings: Settings, transport: httpx.BaseTransport | None) -> dict[str, Any]:
    url = GRAPH_URL.format(version=settings.whatsapp_api_version, phone_id=settings.whatsapp_phone_number_id)
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": msg.to.lstrip("+"),
            "type": "image", "image": {"link": msg.image_url, "caption": msg.caption[:1024]}}
    try:
        with httpx.Client(timeout=10, transport=transport) as client:
            r = client.post(url, json=body, headers={"Authorization": f"Bearer {settings.whatsapp_token}"})
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text}
        if r.is_success:
            return {"mode": "cloud_api", "status": "SENT", "provider_message_id": (data.get("messages") or [{}])[0].get("id")}
        return {"mode": "cloud_api", "status": "FAILED", "http_status": r.status_code, "error": data.get("error", data)}
    except httpx.HTTPError as exc:
        return {"mode": "cloud_api", "status": "FAILED", "error": str(exc)}


def send_patti(
    entry: "LedgerEntry",
    farmer: "Party",
    patti: PattiArtifact,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
) -> WhatsAppMessage:
    settings = settings or get_settings()
    msg = build_message(entry, farmer, patti)
    if settings.whatsapp_token and settings.whatsapp_phone_number_id and msg.to:
        msg.delivery = _send_cloud_api(msg, settings, transport)
        if msg.delivery["status"] != "SENT":
            log.warning("WhatsApp Cloud API delivery failed for %s: %s", msg.patti_id, msg.delivery)
    else:
        msg.delivery = {"mode": "local_preview", "status": "PREVIEW_ONLY"}
    _store_preview(msg, settings)
    return msg


def preview_json(patti_id: str, settings: Settings | None = None) -> dict[str, Any] | None:
    p = Path((settings or get_settings()).static_dir) / "whatsapp" / f"{patti_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
