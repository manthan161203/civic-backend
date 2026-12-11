"""
Notification Service — DB Persistence and FCM Push
===================================================
Saves notifications to the database and fires Firebase Cloud Messaging (FCM)
push notifications to mobile devices.

Key design points:
- Every notification is always persisted to the DB regardless of push outcome.
- FCM push is best-effort — failure is logged but does not raise exceptions.
- Supports multilingual messages (English, Hindi, Gujarati) via template keys.
- With PUSH_BACKEND="console", FCM pushes are only logged (no Firebase calls).

Usage:
    # Direct message (title + body already known):
    notify(db, user_id, "Title", "Body", "assignment", issue_id, fcm_token)

    # Templated message (uses localized strings based on user language):
    notify_localized(db, user, key="assignment", notification_type="assignment",
                     issue_id=str(issue.id), issue_type="pothole", ward="Ward 5")
"""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import now_utc
from app.core.config import settings
from app.core.logger import get_logger
from app.models.notification_model import Notification
from app.services.outbox_service import PushTokenGoneError, queue_push, queue_sms
from app.utils.issue_type_label import build_issue_type_label, with_indefinite_article
from app.utils.phone_masking import mask_phone

logger = get_logger("notification")

_firebase_initialized = False

# What a tapped push about an issue does when its sender names no other action.
DEFAULT_ISSUE_PUSH_ACTION = "open_issue"

# ── Multilingual notification templates ──────────────────────────────────────
# Each key maps to {lang: (title_template, body_template)}.
# Use {placeholders} for dynamic values — filled at runtime via str.format(**kwargs).

_MESSAGES: dict[str, dict[str, tuple[str, str]]] = {
    "assignment": {
        "en": (
            "New task assigned",
            "{issue_type_with_article} issue has been assigned to you in {ward}.",
        ),
        "hi": ("नया कार्य सौंपा गया", "{ward} में एक {issue_type} समस्या आपको सौंपी गई है।"),
        "gu": ("નવું કાર્ય સોંપાયું", "{ward} માં {issue_type} સમસ્યા તમને સોંપવામાં આવી છે।"),
    },
    # To the reporter when a worker gets their issue; only an SMS was sent for this step (B43).
    "issue_assigned": {
        "en": (
            "A worker has your issue",
            "Your {issue_type} report in {ward} has been assigned to a worker.",
        ),
        "hi": (
            "आपकी समस्या एक कर्मचारी को सौंपी गई",
            "{ward} में आपकी {issue_type} रिपोर्ट एक कर्मचारी को सौंपी गई है।",
        ),
        "gu": (
            "તમારી સમસ્યા કર્મચારીને સોંપાઈ",
            "{ward} માં તમારી {issue_type} ફરિયાદ એક કર્મચારીને સોંપવામાં આવી છે.",
        ),
    },
    "in_progress": {
        "en": (
            "Work started on your issue",
            "A worker has started working on your {issue_type} complaint in {ward}.",
        ),
        "hi": (
            "आपकी समस्या पर काम शुरू हुआ",
            "{ward} में आपकी {issue_type} शिकायत पर एक कर्मचारी ने काम शुरू किया है।",
        ),
        "gu": (
            "તમારી સમસ્યા પર કામ શરૂ થયું",
            "{ward} માં તમારી {issue_type} ફરિયાદ પર કામ શરૂ થઈ ગયું છે।",
        ),
    },
    "resolution": {
        "en": (
            "Issue resolved!",
            "Your {issue_type} complaint in {ward} has been resolved. Please rate the service.",
        ),
        "hi": (
            "समस्या हल हो गई!",
            "{ward} में आपकी {issue_type} शिकायत हल हो गई है। कृपया सेवा को रेटिंग दें।",
        ),
        "gu": (
            "સમસ્યા ઉકેલાઈ!",
            "{ward} માં તમારી {issue_type} ફરિયાદ ઉકેલાઈ ગઈ છે। કૃપા કરી સેવાને રેટિંગ આપો।",
        ),
    },
    "blocked": {
        "en": (
            "Task blocked — action needed",
            "Issue #{issue_id_short} is blocked: {reason}. Manual review required.",
        ),
        "hi": (
            "कार्य अवरुद्ध — कार्रवाई जरूरी",
            "समस्या #{issue_id_short} अवरुद्ध है: {reason}। मैन्युअल समीक्षा आवश्यक।",
        ),
        "gu": (
            "કાર્ય અટક્યું — કાર્યવાહી જરૂરી",
            "સમસ્યા #{issue_id_short} અટકી ગઈ: {reason}। મૅન્યુઅલ સમીક્ષા જરૂરી।",
        ),
    },
    "escalation": {
        "en": (
            "Issue auto-escalated",
            "Issue #{issue_id_short} ({issue_type}, {ward}) has been open for over 48 hours and was auto-escalated.",
        ),
        "hi": (
            "समस्या स्वतः एस्कलेट हुई",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) 48 घंटे से अधिक खुली है और स्वतः एस्कलेट हो गई।",
        ),
        "gu": (
            "સમસ્યા ઓટો-એસ્કેલેટ થઈ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) 48 કલાકથી વધુ ખુલ્લી છે અને ઓટો-એસ્કેલેટ થઈ ગઈ।",
        ),
    },
    "rejection": {
        "en": (
            "Issue reassigned",
            "Your {issue_type} issue could not be handled by the previous worker and has been reassigned.",
        ),
        "hi": (
            "समस्या पुनः सौंपी गई",
            "आपकी {issue_type} समस्या पिछले कर्मचारी द्वारा नहीं संभाली जा सकी और पुनः सौंपी गई है।",
        ),
        "gu": (
            "સમસ્યા ફરી સોંપવામાં આવી",
            "તમારી {issue_type} સમસ્યા અગાઉના કર્મચારી દ્વારા ન સંભળાઈ, ફરી સોંપવામાં આવી છે।",
        ),
    },
    "poor_resolution": {
        "en": (
            "AI quality check failed",
            "Issue #{issue_id_short} ({issue_type}, {ward}) was marked resolved but AI detected the fix is incomplete. Please review.",
        ),
        "hi": (
            "AI गुणवत्ता जांच विफल",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) हल चिह्नित की गई, पर AI ने अधूरा समाधान पाया। कृपया समीक्षा करें।",
        ),
        "gu": (
            "AI ગુણવત્તા તપાસ નિષ્ફળ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) ઉકેલાઈ ગઈ ચિહ્નિત, પણ AI એ અધૂરો ઉકેલ શોધ્યો. કૃપા કરી સમીક્ષા કરો.",
        ),
    },
    # Auto-assignment found no worker. This key was missing, so the alert raised a
    # KeyError and no admin was ever told an issue needed a worker by hand.
    # An admin cleared or answered a worker's blocked task. Both keys were missing, so
    # each route saved its change and then answered 500 on the KeyError.
    "unblocked": {
        "en": ("Task unblocked", "Your {issue_type} task in {ward} can go ahead: {admin_note}"),
        "hi": ("कार्य अनब्लॉक हुआ", "{ward} में आपका {issue_type} कार्य आगे बढ़ सकता है: {admin_note}"),
        "gu": ("કાર્ય અનબ્લોક થયું", "{ward} માં તમારું {issue_type} કાર્ય આગળ વધી શકે છે: {admin_note}"),
    },
    "block_response": {
        "en": ("Reply about your blocked task", "{message}{proceed_note}"),
        "hi": ("आपके रुके कार्य पर जवाब", "{message}{proceed_note}"),
        "gu": ("તમારા અટકેલા કાર્ય પર જવાબ", "{message}{proceed_note}"),
    },
    "manual_assignment_required": {
        "en": (
            "Issue needs a worker",
            "No worker is available for issue #{issue_id_short} ({issue_type}, {ward}). Please assign one.",
        ),
        "hi": (
            "समस्या के लिए कर्मचारी चाहिए",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) के लिए कोई कर्मचारी उपलब्ध नहीं है। कृपया किसी को सौंपें।",
        ),
        "gu": (
            "સમસ્યા માટે કર્મચારી જોઈએ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) માટે કોઈ કર્મચારી ઉપલબ્ધ નથી. કૃપા કરી કોઈને સોંપો.",
        ),
    },
    "sos_alert": {
        "en": (
            "🚨 SOS Alert",
            "Critical SOS issue #{issue_id_short} ({issue_type}) reported at {address}. Immediate attention required.",
        ),
        "hi": (
            "🚨 SOS अलर्ट",
            "#{issue_id_short} ({issue_type}) पर गंभीर SOS समस्या {address} पर रिपोर्ट की गई। तत्काल ध्यान जरूरी।",
        ),
        "gu": (
            "🚨 SOS ચેતવણી",
            "#{issue_id_short} ({issue_type}) ગંભીર SOS સમસ્યા {address} પર નોંધાઈ. તાત્કાલિક ધ્યાન જરૂરી.",
        ),
    },
    "comment": {
        "en": (
            "New update on your issue",
            "An official update was added to your {issue_type} complaint in {ward}.",
        ),
        "hi": (
            "आपकी समस्या पर नया अपडेट",
            "{ward} में आपकी {issue_type} शिकायत पर एक आधिकारिक अपडेट जोड़ा गया।",
        ),
        "gu": (
            "તમારી સમસ્યા પર નવો અપડેટ",
            "{ward} માં તમારી {issue_type} ફરિયાદ પર સત્તાવાર અપડેટ ઉમેરવામાં આવ્યો.",
        ),
    },
    "reply": {
        "en": (
            "Someone replied to your comment",
            "Your comment on the {issue_type} issue in {ward} received a reply.",
        ),
        "hi": ("आपकी टिप्पणी पर जवाब", "{ward} में {issue_type} समस्या पर आपकी टिप्पणी का जवाब मिला।"),
        "gu": ("તમારી ટિપ્પણીનો જવાબ", "{ward} માં {issue_type} સમસ્યા પર તમારી ટિપ્પણીનો જવાબ મળ્યો."),
    },
    "rated": {
        "en": (
            "Your work was rated",
            "A citizen gave your {issue_type} resolution in {ward} a {rating}★ rating.",
        ),
        "hi": (
            "आपके काम को रेटिंग मिली",
            "एक नागरिक ने {ward} में {issue_type} समस्या के आपके समाधान को {rating}★ दिया।",
        ),
        "gu": (
            "તમારા કામને રેટિંગ મળ્યું",
            "એક નાગરિકે {ward} માં {issue_type} સમસ્યા પર તમારા ઉકેલને {rating}★ રેટિંગ આપ્યું.",
        ),
    },
    "closed": {
        "en": (
            "Issue closed by citizen",
            "The citizen has closed issue #{issue_id_short} ({issue_type}, {ward}).",
        ),
        "hi": (
            "नागरिक द्वारा समस्या बंद",
            "नागरिक ने समस्या #{issue_id_short} ({issue_type}, {ward}) बंद की।",
        ),
        "gu": (
            "નાગરિક દ્વારા સમસ્યા બંધ",
            "નાગરિકે સમસ્યા #{issue_id_short} ({issue_type}, {ward}) બંધ કરી.",
        ),
    },
    "reopened": {
        "en": (
            "Issue reopened",
            "Issue #{issue_id_short} ({issue_type}, {ward}) was reopened and needs reassignment.",
        ),
        "hi": (
            "समस्या पुनः खोली गई",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) पुनः खोली गई और पुन: सौंपने की जरूरत है।",
        ),
        "gu": (
            "સમસ્યા ફરી ખોલવામાં આવી",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) ફરી ખોલવામાં આવી, ફરી સોંપણી જરૂરી.",
        ),
    },
    "dispute_opened": {
        "en": (
            "Resolution disputed",
            "A citizen has disputed the resolution of issue #{issue_id_short} ({issue_type}) in {ward}. Review required.",
        ),
        "hi": (
            "समाधान पर विवाद",
            "एक नागरिक ने {ward} में समस्या #{issue_id_short} ({issue_type}) के समाधान पर विवाद किया है। समीक्षा आवश्यक।",
        ),
        "gu": (
            "ઉકેલ પર વિવાદ",
            "એક નાગરિકે {ward} માં સમસ્યા #{issue_id_short} ({issue_type}) ના ઉકેલ પર વિવાદ કર્યો છે. સમીક્ષા જરૂરી.",
        ),
    },
    "dispute_resolved": {
        "en": ("Dispute resolved", "Your dispute on issue #{issue_id_short} has been {outcome}."),
        "hi": (
            "विवाद सुलझाया गया",
            "समस्या #{issue_id_short} पर आपका विवाद {outcome} कर दिया गया है।",
        ),
        "gu": ("વિવાદ ઉકેલાયો", "સમસ્યા #{issue_id_short} પર તમારો વિવાદ {outcome} કરવામાં આવ્યો છે."),
    },
    # The same decision with the admin's note to the citizen, which reached nobody (B67).
    "dispute_resolved_with_note": {
        "en": (
            "Dispute resolved",
            "Your dispute on issue #{issue_id_short} has been {outcome}. Note from the admin: "
            "{admin_note}",
        ),
        "hi": (
            "विवाद सुलझाया गया",
            "समस्या #{issue_id_short} पर आपका विवाद {outcome} कर दिया गया है। एडमिन की टिप्पणी: "
            "{admin_note}",
        ),
        "gu": (
            "વિવાદ ઉકેલાયો",
            "સમસ્યા #{issue_id_short} પર તમારો વિવાદ {outcome} કરવામાં આવ્યો છે. એડમિનની નોંધ: "
            "{admin_note}",
        ),
    },
    "worker_complaint": {
        "en": (
            "Worker complaint received",
            "A complaint has been filed against worker in {ward} for issue #{issue_id_short}. Review required.",
        ),
        "hi": (
            "कर्मचारी शिकायत प्राप्त",
            "{ward} में समस्या #{issue_id_short} के लिए कर्मचारी के खिलाफ शिकायत दर्ज की गई। समीक्षा आवश्यक।",
        ),
        "gu": (
            "કર્મચારી ફરિયાદ મળી",
            "{ward} માં સમસ્યા #{issue_id_short} માટે કર્મચારી સામે ફરિયાદ નોંધાઈ. સમીક્ષા જરૂરી.",
        ),
    },
    "escalation_upvotes": {
        "en": (
            "Issue escalated by citizens",
            "Issue #{issue_id_short} ({issue_type}, {ward}) reached {upvote_count} upvotes and was escalated.",
        ),
        "hi": (
            "नागरिकों ने समस्या एस्कलेट की",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) को {upvote_count} अपवोट मिले और यह एस्कलेट हो गई।",
        ),
        "gu": (
            "નાગરિકોએ સમસ્યા એસ્કેલેટ કરી",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) ને {upvote_count} અપવોટ મળ્યા અને તે એસ્કેલેટ થઈ.",
        ),
    },
    "escalation_ward": {
        "en": (
            "Issue escalated to ward admin",
            "Issue #{issue_id_short} ({issue_type}, {ward}) has breached SLA ({sla_hours}h). Escalated to ward level.",
        ),
        "hi": (
            "समस्या वार्ड एडमिन को एस्कलेट",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) ने SLA ({sla_hours}h) का उल्लंघन किया। वार्ड स्तर पर एस्कलेट।",
        ),
        "gu": (
            "સમસ્યા વોર્ડ એડમિનને એસ્કેલેટ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) SLA ({sla_hours}h) ભંગ. વોર્ડ સ્તરે એસ્કેલેટ.",
        ),
    },
    "escalation_taluka": {
        "en": (
            "Issue escalated to taluka admin",
            "Issue #{issue_id_short} ({issue_type}, {ward}) breached 2x SLA. Escalated to taluka level.",
        ),
        "hi": (
            "समस्या तालुका एडमिन को एस्कलेट",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) ने 2x SLA का उल्लंघन किया। तालुका स्तर पर एस्कलेट।",
        ),
        "gu": (
            "સમસ્યા તાલુકા એડમિનને એસ્કેલેટ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) 2x SLA ભંગ. તાલુકા સ્તરે એસ્કેલેટ.",
        ),
    },
    "escalation_district": {
        "en": (
            "Issue escalated to district admin",
            "Issue #{issue_id_short} ({issue_type}, {ward}) breached 3x SLA. Critical escalation to district level.",
        ),
        "hi": (
            "समस्या जिला एडमिन को एस्कलेट",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) ने 3x SLA का उल्लंघन किया। जिला स्तर पर गंभीर एस्कलेशन।",
        ),
        "gu": (
            "સમસ્યા જિલ્લા એડમિનને એસ્કેલેટ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) 3x SLA ભંગ. જિલ્લા સ્તરે ગંભીર એસ્કેલેશન.",
        ),
    },
    "bookmark_update": {
        "en": (
            "Bookmarked issue updated",
            "An issue you bookmarked (#{issue_id_short}, {issue_type}) in {ward} changed status to {new_status}.",
        ),
        "hi": (
            "बुकमार्क समस्या अपडेट",
            "आपकी बुकमार्क समस्या (#{issue_id_short}, {issue_type}) {ward} में {new_status} हो गई।",
        ),
        "gu": (
            "બુકમાર્ક સમસ્યા અપડેટ",
            "તમારી બુકમાર્ક સમસ્યા (#{issue_id_short}, {issue_type}) {ward} માં {new_status} થઈ ગઈ.",
        ),
    },
    "sla_violation": {
        "en": (
            "SLA violation",
            "Issue #{issue_id_short} ({issue_type}, {ward}) — {priority} priority — breached {sla_hours}h SLA. Overdue by {hours_overdue}h.",
        ),
        "hi": (
            "SLA उल्लंघन",
            "समस्या #{issue_id_short} ({issue_type}, {ward}) — {priority} प्राथमिकता — {sla_hours}h SLA का उल्लंघन। {hours_overdue}h विलंब।",
        ),
        "gu": (
            "SLA ભંગ",
            "સમસ્યા #{issue_id_short} ({issue_type}, {ward}) — {priority} પ્રાથમિકતા — {sla_hours}h SLA ભંગ. {hours_overdue}h વિલંબ.",
        ),
    },
}

# Issue status texts sent by SMS. India's DLT rules let a business send only texts registered
# word for word, so each language has ONE template and the specifics are its variables:
# issue_type, issue_number, and update (what happened). Register exactly these texts, with each
# {name} written as DLT's variable ({#var#}) and named the same in the MSG91 flow; the flow IDs
# go in MSG91_STATUS_FLOW_ID_EN / _HI / _GU. Each update phrase stays under DLT's 30-character
# limit for one variable.
STATUS_SMS_TEMPLATES: dict[str, str] = {
    "en": "Civic: your {issue_type} report #{issue_number} {update}. Track it in the Civic app.",
    "hi": "Civic: आपकी {issue_type} रिपोर्ट #{issue_number} {update}। Civic ऐप में देखें।",
    "gu": "Civic: તમારી {issue_type} ફરિયાદ #{issue_number} {update}. Civic એપમાં જુઓ.",
}
STATUS_SMS_UPDATES: dict[str, dict[str, str]] = {
    "assigned": {
        "en": "has been assigned to a worker",
        "hi": "एक कर्मचारी को सौंपी गई है",
        "gu": "કર્મચારીને સોંપાઈ છે",
    },
    "in_progress": {
        "en": "is being worked on",
        "hi": "पर काम शुरू हो गया है",
        "gu": "પર કામ શરૂ થયું છે",
    },
    "resolved": {
        "en": "has been resolved",
        "hi": "हल हो गई है",
        "gu": "ઉકેલાઈ ગઈ છે",
    },
}
MSG91_FLOW_URL = "https://control.msg91.com/api/v5/flow"
MSG91_TIMEOUT_SECONDS = 10


def _status_flow_id(lang: str) -> str:
    """The MSG91 flow for status texts in ``lang``, or "" when none is configured."""
    return {
        "en": settings.MSG91_STATUS_FLOW_ID_EN,
        "hi": settings.MSG91_STATUS_FLOW_ID_HI,
        "gu": settings.MSG91_STATUS_FLOW_ID_GU,
    }.get(lang, "")


def _localize(lang: Optional[str], key: str, **kwargs) -> tuple[str, str]:
    """Resolve a notification template key to (title, body) in the user's language.

    Falls back to English if the language is not supported or the template is missing.

    Args:
        lang:    User's preferred language — ``"en"``, ``"hi"``, or ``"gu"``.
        key:     Template key (e.g. ``"assignment"``, ``"resolution"``).
        **kwargs: Placeholder values to substitute in the template strings.

    Returns:
        Tuple of (title, body) with placeholders filled in.
    """
    lang = lang if lang in ("en", "hi", "gu") else "en"
    if "issue_type" in kwargs:
        # Callers pass build_issue_type_label(...); English needs "A"/"An" before it.
        kwargs["issue_type_with_article"] = with_indefinite_article(
            str(kwargs["issue_type"]), is_sentence_start=True
        )
    title_tpl, body_tpl = _MESSAGES.get(key, {}).get(lang) or _MESSAGES[key]["en"]
    return title_tpl.format(**kwargs), body_tpl.format(**kwargs)


def build_push_data(
    *,
    notification_id: Optional[str] = None,
    issue_id: Optional[str] = None,
    action_type: Optional[str] = None,
    location_lat: Optional[float] = None,
    location_lng: Optional[float] = None,
) -> dict[str, str]:
    """The data a push carries so a tap opens the right screen; every value a string (FCM).

    It carried only a map location, so tapping a push about an issue opened nothing (B42).
    A push about an issue says which one and what to do with it (``open_issue`` unless the
    caller names another action).
    """
    data: dict[str, str] = {}
    if notification_id:
        data["notification_id"] = notification_id
    if issue_id:
        data["issue_id"] = str(issue_id)
        data["action_type"] = action_type or DEFAULT_ISSUE_PUSH_ACTION
    elif action_type:
        data["action_type"] = action_type
    if location_lat is not None and location_lng is not None:
        data["location_lat"] = str(location_lat)
        data["location_lng"] = str(location_lng)
    return data


def notify(
    db: Session,
    user_id: str,
    title: str,
    body: str,
    notification_type: str,
    issue_id: Optional[str] = None,
    fcm_token: Optional[str] = None,
    location_lat: Optional[float] = None,
    location_lng: Optional[float] = None,
    action_type: Optional[str] = None,
) -> Notification:
    """Save a notification to DB and optionally fire an FCM push.

    FIX HIGH PRIORITY BUG #11: Notification broadcasting race condition
    Added idempotency check to prevent duplicate notifications for assignment broadcasts.

    The DB record is always created. FCM push is only attempted if ``fcm_token``
    is provided. FCM failure is logged but does not raise or block the DB write.

    Args:
        db:                SQLAlchemy database session.
        user_id:           Target user's UUID string.
        title:             Notification title.
        body:              Notification body text.
        notification_type: Category — ``"status_update"``, ``"assignment"``,
                           ``"resolution"``, or ``"system"``.
        issue_id:          Related issue UUID string (optional).
        fcm_token:         Device FCM token for push (optional).
        location_lat:      Latitude of an attached map location (optional).
        location_lng:      Longitude of an attached map location (optional).

    Returns:
        The saved ``Notification`` ORM object.
    """
    # Check for duplicate assignment notifications (race condition prevention)
    # Only check for assignment notifications to avoid false duplicates
    if notification_type == "assignment" and issue_id:
        existing = (
            db.query(Notification)
            .filter(
                Notification.user_id == user_id,
                Notification.issue_id == issue_id,
                Notification.type == "assignment",
                Notification.created_at >= (now_utc() - timedelta(seconds=5)),  # Within 5 seconds
            )
            .first()
        )
        if existing:
            logger.info(
                "Duplicate notification prevented (idempotency)",
                extra={"user_id": user_id, "issue_id": issue_id, "type": notification_type},
            )
            return existing

    notif = Notification(
        id=uuid.uuid4(),
        user_id=user_id,
        issue_id=issue_id,
        title=title,
        body=body,
        type=notification_type,
        action_type=action_type,
        location_lat=location_lat,
        location_lng=location_lng,
    )
    try:
        db.add(notif)
        if fcm_token:
            data = build_push_data(
                notification_id=str(notif.id),
                issue_id=issue_id,
                action_type=action_type,
                location_lat=location_lat,
                location_lng=location_lng,
            )
            # Queued with the notification row; the jobs process sends it (outbox_service).
            queue_push(db, token=fcm_token, title=title, body=body, data=data, commit=False)
        db.commit()
        logger.info(f"Notification saved for user {user_id}: [{notification_type}] {title}")
    except Exception as e:
        # Roll back before raising: a failed insert left the caller's transaction aborted,
        # and its next statement failed too.
        db.rollback()
        logger.error(f"Failed to save notification for user {user_id}: {e}", exc_info=True)
        raise

    return notif


def notify_localized(
    db: Session,
    user,
    key: str,
    notification_type: str,
    issue_id: Optional[str] = None,
    action_type: Optional[str] = None,
    **kwargs,
) -> Notification:
    """Send a notification using a localized message template key.

    Looks up the message template by ``key``, formats it in the user's
    preferred language, then calls ``notify()``.

    Args:
        db:                SQLAlchemy database session.
        user:              User ORM object (must have ``.id``, ``.language``, ``.fcm_token``).
        key:               Template key — one of: ``"assignment"``, ``"in_progress"``,
                           ``"resolution"``, ``"blocked"``, ``"escalation"``,
                           ``"rejection"``, ``"poor_resolution"``, etc.
        notification_type: Category for the DB record.
        issue_id:          Related issue UUID string (optional).
        action_type:       Deep link action for mobile app (e.g. ``"open_issue"``).
        **kwargs:          Template placeholder values (e.g. ``issue_type="pothole"``).

    Returns:
        The saved ``Notification`` ORM object.
    """
    title, body = _localize(getattr(user, "language", "en"), key, **kwargs)
    return notify(
        db=db,
        user_id=str(user.id),
        title=title,
        body=body,
        notification_type=notification_type,
        issue_id=issue_id,
        fcm_token=getattr(user, "fcm_token", None),
        action_type=action_type,
    )


def _init_firebase() -> bool:
    """Initialize Firebase Admin SDK (singleton).

    Reads the service account JSON from the path in ``FIREBASE_CREDENTIALS_PATH``.
    Safe to call multiple times — only initializes once.

    Returns:
        True if Firebase is ready, False if credentials are missing or init failed.
    """
    global _firebase_initialized
    if _firebase_initialized:
        return True

    cred_path = Path(settings.FIREBASE_CREDENTIALS_PATH)
    if not cred_path.exists():
        logger.warning(f"Firebase credentials not found at '{cred_path}' — FCM push disabled")
        return False

    try:
        import firebase_admin
        from firebase_admin import credentials

        if not firebase_admin._apps:
            cred = credentials.Certificate(str(cred_path))
            firebase_admin.initialize_app(cred)
        _firebase_initialized = True
        logger.info("Firebase Admin SDK initialized successfully")
        return True
    except Exception as e:
        logger.error(f"Firebase Admin SDK initialization failed: {e}", exc_info=True)
        return False


def notify_ward_subscribers(
    db,
    issue,
    title: str,
    body: str,
) -> int:
    """Send push notifications to all citizens subscribed to the issue's ward.

    Called when a new issue is created in a ward. Citizens who have subscribed
    to that ward receive a push notification (but no DB notification record —
    only FCM push to avoid inbox noise).

    Args:
        db:    SQLAlchemy database session.
        issue: Issue ORM object (must have ``ward_id`` or ``ward`` set).
        title: Notification title.
        body:  Notification body.

    Returns:
        Number of push notifications attempted.
    """
    try:
        from app.models.user_model import User
        from app.models.ward_subscription_model import WardSubscription

        if not issue.ward_id:
            # No structured ward_id: nobody can have subscribed to it.
            return 0
        # One query for every subscriber; it used to load each one separately. The
        # reporter already knows about their own issue.
        tokens = db.scalars(
            select(User.fcm_token)
            .join(WardSubscription, WardSubscription.user_id == User.id)
            .where(
                WardSubscription.ward_id == issue.ward_id,
                User.is_active.is_(True),
                User.fcm_token.is_not(None),
                User.id != issue.reporter_id,
            )
            .distinct()
        ).all()
        for token in tokens:
            queue_push(
                db,
                token=token,
                title=title,
                body=body,
                data=build_push_data(issue_id=str(issue.id)),
                commit=False,
            )
        count = len(tokens)
        db.commit()

        if count:
            logger.info(
                f"Ward subscription push: {count} notifications for issue {issue.id} in ward {issue.ward_id}"
            )
        return count
    except Exception as e:
        logger.warning(f"Ward subscriber push failed (non-fatal): {e}")
        return 0


def deliver_push(token: str, title: str, body: str, data: Optional[dict] = None) -> bool:
    """Send a push notification via Firebase Cloud Messaging (FCM v1 API).

    Called only by the outbox drainer in the jobs process; requests queue pushes with
    ``outbox_service.queue_push``. With ``PUSH_BACKEND="console"``, only logs.
    Failure is logged and returned, and the outbox retries it. A token Firebase has
    retired raises ``PushTokenGoneError`` instead, which ends the retries.

    Args:
        token: Target device FCM registration token.
        title: Notification title.
        body:  Notification body text.
        data:  Optional key-value data payload (all values must be strings).

    Returns:
        True on success (or with the console backend), False on failure.
    """
    if settings.PUSH_BACKEND == "console":
        logger.info(f"[console] FCM push → '{title}': {body}")
        return True

    if not _init_firebase():
        return False

    try:
        from firebase_admin import messaging

        message = messaging.Message(
            notification=messaging.Notification(title=title, body=body),
            data=data or {},
            android=messaging.AndroidConfig(priority="high"),
            apns=messaging.APNSConfig(
                payload=messaging.APNSPayload(aps=messaging.Aps(sound="default"))
            ),
            token=token,
        )
        response = messaging.send(message)
        logger.info(f"FCM push sent successfully: {response}")
        return True
    except (messaging.UnregisteredError, messaging.SenderIdMismatchError) as gone:
        # Retrying a token Firebase has retired only fails again, every time.
        raise PushTokenGoneError(f"FCM token ...{token[-6:]} is no longer valid") from gone
    except Exception as e:
        logger.error(f"FCM push failed for token ...{token[-6:]}: {e}", exc_info=True)
        return False


# ── SMS Status Notifications ─────────────────────────────────────────────────


def queue_status_sms(
    db: Session,
    phone: Optional[str],
    lang: Optional[str],
    sms_key: str,
    *,
    issue_type: str,
    issue_id_short: str,
) -> bool:
    """Queue an SMS status update for key issue lifecycle events. Commits.

    Only keys with an update phrase are sent (assigned, in_progress, resolved). The jobs
    process delivers it through MSG91 (``deliver_sms``); requests never call MSG91. The message
    is queued with its template variables, because MSG91 sends DLT-registered templates, not
    free text; the rendered text is what the console backend logs.

    Returns:
        True if a message was queued; False when there is no phone, no such update, or no MSG91
        flow configured to send it (queuing it would only retry until it died).
    """
    if not phone:
        return False
    updates = STATUS_SMS_UPDATES.get(sms_key)
    if not updates:
        return False
    lang = lang if lang in STATUS_SMS_TEMPLATES else "en"
    if settings.SMS_BACKEND != "console":
        if not _status_flow_id(lang):
            lang = "en"
        if not _status_flow_id(lang):
            return False
    variables = {
        "issue_type": issue_type.replace("_", " "),
        "issue_number": issue_id_short,
        "update": updates[lang],
    }
    queue_sms(
        db,
        phone=phone,
        message=STATUS_SMS_TEMPLATES[lang].format(**variables),
        template={"lang": lang, "variables": variables},
    )
    return True


def deliver_sms(phone: str, message: str, template: Optional[dict[str, Any]] = None) -> bool:
    """Send one status text through MSG91's flow API. Called only by the outbox drainer.

    ``template`` holds the language and variables of a DLT-registered status template; a text
    queued without one cannot go through MSG91, which sends only registered templates.
    """
    if settings.SMS_BACKEND == "console":
        logger.info("[console] SMS → %s: %s", mask_phone(phone), message)
        return True

    # Not `return True`: an unconfigured MSG91 means the status update was never
    # delivered, and the outbox should record that and retry.
    if not settings.MSG91_API_KEY:
        logger.error("MSG91 is not configured — cannot send status SMS to %s", mask_phone(phone))
        return False
    if not template:
        logger.error(
            "A free-text SMS to %s cannot go through MSG91, which sends only DLT templates",
            mask_phone(phone),
        )
        return False
    flow_id = _status_flow_id(template["lang"])
    if not flow_id:
        logger.error(
            "No MSG91 status flow for language %s — cannot send status SMS to %s",
            template["lang"],
            mask_phone(phone),
        )
        return False

    import httpx

    headers = {
        "authkey": settings.MSG91_API_KEY,
        "accept": "application/json",
        "content-type": "application/json",
    }
    payload = {
        "template_id": flow_id,
        "short_url": "0",
        "recipients": [{"mobiles": phone.lstrip("+"), **template["variables"]}],
    }
    try:
        with httpx.Client(timeout=MSG91_TIMEOUT_SECONDS) as client:
            response = client.post(MSG91_FLOW_URL, json=payload, headers=headers)
        response_body = response.json()
    except httpx.HTTPError:
        logger.warning(
            "Could not reach MSG91 for a status SMS to %s", mask_phone(phone), exc_info=True
        )
        return False
    except ValueError:
        logger.warning(
            "MSG91 answered a status SMS to %s with a body that is not JSON", mask_phone(phone)
        )
        return False
    # MSG91 can answer 200 with {"type": "error"}: only "success" in the body means it went out.
    if response.status_code == 200 and response_body.get("type") == "success":
        logger.info("SMS status update sent to %s", mask_phone(phone))
        return True
    logger.warning(
        "MSG91 refused a status SMS to %s: status=%s, message=%s",
        mask_phone(phone),
        response.status_code,
        response_body.get("message"),
    )
    return False


# ── Bookmark Status Notifications ────────────────────────────────────────────


def notify_bookmarkers(db: Session, issue, new_status: str) -> int:
    """Notify all users who bookmarked an issue when its status changes.

    Args:
        db:         SQLAlchemy session.
        issue:      Issue ORM object.
        new_status: The new status string.

    Returns:
        Number of notifications sent.
    """
    try:
        from app.models.issue_bookmark_model import IssueBookmark
        from app.models.user_model import User

        bookmarks = db.query(IssueBookmark).filter(IssueBookmark.issue_id == issue.id).all()
        count = 0
        for bm in bookmarks:
            # Don't notify the reporter (they get their own notification)
            if str(bm.user_id) == str(issue.reporter_id):
                continue
            user = db.query(User).filter(User.id == bm.user_id, User.is_active == True).first()
            if user:
                notify_localized(
                    db=db,
                    user=user,
                    key="bookmark_update",
                    notification_type="status_update",
                    issue_id=str(issue.id),
                    action_type="open_issue",
                    issue_id_short=str(issue.id)[:8],
                    issue_type=build_issue_type_label(
                        issue.issue_type, issue.custom_issue_type_label
                    ),
                    ward=issue.ward or "your area",
                    new_status=new_status,
                )
                count += 1
        return count
    except Exception as e:
        logger.warning(f"Bookmark notification failed (non-fatal): {e}")
        return 0
