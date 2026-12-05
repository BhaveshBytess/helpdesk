"""Bounded, contextual security-incident recognition.

The policy deliberately requires related evidence (for example, an
unauthorized actor plus a sensitive action and current activity).  A security
word by itself is not enough, and raw classifier output is never changed.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class IncidentPolicyDecision:
    action: str
    reason_code: str
    matched_evidence: tuple[str, ...]
    flags: Mapping[str, bool]
    destination_queue_id: int | None = None


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(
        " " if unicodedata.category(char).startswith(("P", "S")) else char
        for char in text
    )
    return re.sub(r"\s+", " ", text).strip()


def _has(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


# These are concepts, not complete incidents.  Qualification below requires
# combinations of actor/control, action, and current impact/activity.
_COMPROMISE = (
    r"\b(?:account|system|device|server|email|mailbox|network)?\s*"
    r"(?:hack(?:ed|ing)?|compromis(?:e|ed)|takeover|taken over|hijack(?:ed|ing)?)\b",
    r"\bbreach(?:ed)?\b",
    r"হ্যাক|র‍?্যানসমওয়্যার|ম্যালওয়্যার|অননুমোদিত|रैनसमवेयर|मैलवेयर",
    r"হ্যাক|কম্প্রোমাইজ|দখল|हैक|समझौता|कब्ज़ा",
    r"छेड़छाड़",
    r"\bhack(?:ed|ing)?\b|\bcompromise(?:d)?\b|\bhijack(?:ed|ing)?\b",
)
_UNAUTHORIZED = (
    r"\b(?:unauthori[sz]ed|unknown|unfamiliar|unrecognized|stranger|"
    r"former contractor|not me|someone else|attacker|intruder|leaked)\b",
    r"অননুমোদিত|অজানা|অচেনা|অপরিচিত|আক্রমণকারী|অন্য কেউ|অনুমতি ছাড়া|"
    r"अज्ञात|अपरिचित|अनधिकृत|अजनबी|अनजान|हमलावर|कोई और",
    r"\b(?:unknown|unfamiliar|not me|koi|keu|ajnabi|bina anumoti)\b",
    r"অবৈধ|অনুমতি ছাড়া",
)
_SENSITIVE_TARGET = (
    r"\b(?:account|admin(?:istrator)?\s*panel|permissions?|access level|"
    r"settings?|role|files?|folders?|documents?|records?|data|session|"
    r"token|cookie|api key|mailbox)\b",
    r"অ্যাকাউন্ট|অ্যাডমিন|অনুমতি|অ্যাক্সেস|ফাইল|ফোল্ডার|ডেটা|সেশন|টোকেন|কুকি",
    r"খাতা|এডমিন|অনুমতি|অ্যাক্সেস|ফাইল|ফোল্ডার|ডেটা|সেশন|টোকেন|কুকি|নথি",
    r"खाता|एडमिन|अनुमति|एक्सेस|फाइल|डेटा|सत्र|टोकन|कुंजी|उपकरण",
)
_CONTROL_ACTION = (
    r"\b(?:changing|change|changed|modify(?:ing|ied)?|rename(?:d|ing)?|"
    r"delete(?:d|ing)?|lock(?:ed|ing)?|encrypt(?:ed|ing)?|access(?:ed|ing)?|"
    r"download(?:ed|ing)?|share(?:d|ing)?|disclos(?:e|ed|ing)|"
    r"login|log(?:ged)?\s*in|sign(?:ed)?\s*in|use(?:d|ing)?)\b",
    r"বদলাচ্ছে|বদলেছে|বদল|লক|এনক্রিপ্ট|ঢুকছে|লগইন|ব্যবহার|ডাউনলোড|ফাঁস",
    r"बदल|लॉक|एन्क्रिप्ट|प्रवेश|लॉगिन|इस्तेमाल|डाउनलोड|लीक|जोड़",
    r"\b(?:badal\w*|lock\w*|encrypt\w*|login\w*|access\w*|us\w*|use\w*|"
    r"download\w*|share\w*)\b",
)
_CURRENT = (
    r"\b(?:now|right now|currently|still|ongoing|continues?|this minute|"
    r"today|at present|has been)\b",
    r"এখন|এখনও|চলছে|হচ্ছে|এখনো",
    r"अभी|अभी भी|इस समय|लगातार|जारी|चल रहा|हो रहा|हो रही|हो रहे",
    r"\b(?:abhi|abhi bhi|ekhono|ekhon|chol\w*|hocch\w*|jacch\w*|"
    r"minute by minute|ongoing)\b",
)
_CONTROL_CHANGE = (
    r"\b(?:permission|access level|admin|role|privilege|setting)s?\b.*"
    r"\b(?:change|modify|revoke|grant|add|remove|alter)\w*\b",
    r"\b(?:change|modify|revoke|grant|add|remove|alter)\w*\b.*"
    r"\b(?:permission|access level|admin|role|privilege|setting)s?\b",
    r"অনুমতি|অ্যাক্সেস|অ্যাডমিন|भूमिका|अनुमति|एडमिन",
    r"बदल रहा|बदल रहा है|अनुमति बदल",
    r"\b(?:permission|access level|admin|role|privilege|setting)\w*"
    r".*\b(?:badal|change|modify|grant|remove)\w*\b",
)
_FILE_IMPACT = (
    r"\b(?:file|files|folder|folders|document|documents)\b.*"
    r"\b(?:encrypt|scrambl|lock|rename|inaccessible|cannot access|"
    r"strange extension|extensions?)\w*\b",
    r"\b(?:encrypt|scrambl|lock|rename|strange extension|extensions?)\w*\b.*"
    r"\b(?:file|files|folder|document)\w*\b",
    r"ফাইল|ফোল্ডার|নথি|লক|এনক্রিপ্ট|নাম বদল",
    r"फाइल|फ़ाइल|लॉक|एन्क्रिप्ट|नाम बदल",
    r"\b(?:file|folder|document)\w*.*\b(?:lock|encrypt|rename|scrambl)\w*\b",
    r"\b(?:file|folder|document)\w*.*\b(?:naam|badal)\w*\b",
)
_MASS_FILE_IMPACT = (
    r"\b(?:every|all|each|many|multiple|mass)\b.*"
    r"\b(?:file|files|folder|folders|document|documents)\b",
    r"\b(?:lock|encrypt|rename|scrambl|extension)\w*\b.*"
    r"\b(?:and|,)\b.*\b(?:lock|encrypt|rename|scrambl|extension)\w*\b",
    r"(?:हर|सभी|प्रत्येक|कई).*(?:फाइल|फ़ाइल|दस्तावेज)",
    r"(?:लॉक|एन्क्रिप्ट|नाम बदल).*(?:लॉक|एन्क्रिप्ट|नाम बदल)",
    r"(?:সব|প্রতিটি|অনেক|একাধিক).*(?:ফাইল|ফোল্ডার|ডকুমেন্ট)",
    r"(?:লক|এনক্রিপ্ট|নাম বদল).*(?:লক|এনক্রিপ্ট|নাম বদল)",
)
_SESSION_TOKEN = (
    r"\b(?:session|token|cookie|api key|access key)\w*\b.*"
    r"\b(?:use|access|activity|request|login|valid)\w*\b",
    r"\b(?:use|access|activity|request|login)\w*.*"
    r"\b(?:session|token|cookie|api key|access key)\w*\b",
    r"সেশন|টোকেন|কুকি|অ্যাক্সেস কী|सत्र|टोकन|कुकी|कुंजी|अनुरोध",
)
_DATA_ACCESS = (
    r"\b(?:data|records?|customer|user|private|confidential|files?)\b.*"
    r"\b(?:access|read|download|copy|leak|disclos|exfiltrat)\w*\b",
    r"\b(?:access|read|download|copy|leak|disclos|exfiltrat)\w*.*"
    r"\b(?:data|records?|customer|private|confidential|files?)\b",
    r"ডেটা|রেকর্ড|তথ্য|ফাঁস|ডাউনলোড|গোপন",
    r"डेटा|रिकॉर्ड|जानकारी|लीक|डाउनलोड|गोपनीय",
)
_RESET_REVOCATION = (
    r"\b(?:after|despite|even after)\b.*"
    r"\b(?:reset|revok|disable|deactivat|password change)\w*\b",
    r"\b(?:reset|revok|disable|deactivat|password change)\w*\b.*"
    r"\b(?:still|continues?|again|even)\b",
    r"পাসওয়ার্ড.*(?:পরেও|বদলানোর পর)|অক্ষম করার পরেও",
    r"पासवर्ड.*(?:के बाद भी)|बंद करने के बाद भी",
    r"\b(?:password|reset|disable|revoke)\w*.*\b(?:pore|por|phir|still|again)\w*\b",
)
_UNCERTAIN = (
    r"\b(?:suspicious|maybe|perhaps|not sure|unsure|whether|unknown)\b",
    r"\b(?:asked for|requested)\s+(?:my\s+)?(?:password|otp|code)\b",
    r"সন্দেহজনক|নিশ্চিত নই|হয়তো|অজানা",
    r"संदिग्ध|पता नहीं|शायद|निश्चित नहीं",
    r"\b(?:suspicious|shayad|maybe|sure noi|nishchit noi|pata nei)\b",
)
_ADVICE = (
    r"\b(?:how|what should|prevent(?:ion)?|training|checklist|policy|"
    r"before an incident|how to protect)\b",
    r"কীভাবে|প্রতিরোধ|প্রশিক্ষণ|নীতি|আগে থেকে",
    r"कैसे|रोकथाम|प्रशिक्षण|नीति|पहले से",
    r"\b(?:kaise|prevention|training|policy|checklist|age|bachte)\w*\b",
)
_HISTORY = (
    r"\b(?:last year|last month|previously|old|historical|resolved|fixed|"
    r"closed|no longer|was investigated)\b",
    r"গত বছর|পুরনো|আগের|সমাধান|ঠিক হয়েছে|বন্ধ|আর সক্রিয় নয়",
    r"पिछले|पुराना|पहले|हल हो|ठीक हो|बंद|सक्रिय नहीं",
    r"\b(?:last year|last month|purono|ager|resolve|fixed|closed|"
    r"active nahi|ar active noi)\b",
)
_CONTAINMENT = (
    r"\b(?:disconnect(?:ed|ing)?|isolat(?:e|ed|ing)|disable(?:d|ing)?|"
    r"revoke(?:d|ing)?|reset(?:ting)?|change(?:d|ing)?\s+"
    r"(?:the\s+)?(?:password|credentials?))\b",
    r"সংযোগ বিচ্ছিন্ন|বিচ্ছিন্ন করা|আলাদা করে|আলাদা করেছি|"
    r"বন্ধ করে|বন্ধ করেছি|বন্ধ করে দিয়েছি|অক্ষম করা|পাসওয়ার্ড বদল",
    r"अलग कर|अलग किया|बंद कर|बंद किया|अक्षम कर|पासवर्ड बदल",
    r"\b(?:disconnect\w*|isolate\w*|disable\w*|revoke\w*|"
    r"reset\w*|password\w*.*change\w*|credential\w*.*change\w*)\b",
)
_NEGATED = (
    r"\b(?:no one|nobody|never|did not|didn't|no unauthorized access)\b",
    r"কেউ.*(নয়নি|হয়নি)|কোনো.*অননুমোদিত.*হয়নি",
    r"কিছুই.*(?:না|নয়)",
    r"कोई.*नहीं|अनधिकृत.*नहीं",
    r"\b(?:keu|koi|kono)\b.*\b(?:nahi|nei|ni)\b",
)
_AUTHORIZED = (
    r"\b(?:authorized|approved|legitimate|scheduled|maintenance|backup|"
    r"admin maintenance|normal reset|routine)\b",
    r"অনুমোদিত|বৈধ|নির্ধারিত|ব্যাকআপ|রক্ষণাবেক্ষণ",
    r"अधिकृत|वैध|निर्धारित|बैकअप|रखरखाव",
    r"\b(?:authorized|legitimate|maintenance|backup|normal reset|routine)\b",
)


def _segments(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r"[.!?;,\n]+", text) if part.strip())


def _suppresses_active_context(text: str) -> bool:
    return any(
        (
            # Containment is an action taken during response, not proof that
            # the incident is resolved.  Explicit resolution still suppresses
            # an otherwise historical clause when no active evidence remains.
            _has(text, _HISTORY) and not _has(text, _CONTAINMENT),
            _has(text, _NEGATED),
            _has(text, _AUTHORIZED),
            _has(text, _ADVICE),
        )
    )


def decide_incident_policy(
    subject: str,
    body: str,
    *,
    security_queue_id: int | None = None,
    triage_queue_id: int | None = None,
    language_form: str | None = None,
) -> IncidentPolicyDecision:
    text = _normalize(f"{subject}\n{body}")
    parts = (*_segments(_normalize(subject)), *_segments(_normalize(body)))

    def any_signal(patterns: tuple[str, ...], source: str = text) -> bool:
        return _has(source, patterns)

    advice = any_signal(_ADVICE)
    historical = any_signal(_HISTORY)
    negated = any_signal(_NEGATED)
    authorized = any_signal(_AUTHORIZED)
    uncertain = any_signal(_UNCERTAIN)
    quoted = bool(re.search(r'(^|\n)\s*[">]|["“].{4,}["”]', f"{subject}\n{body}"))

    active_evidence: list[str] = []
    review_evidence: list[str] = []
    # A subject often names the affected object while the body supplies the
    # action ("Account hacked" / "someone is still logging in").  Include the
    # complete message as a correlation window in addition to clause-local
    # windows; context suppressors are still evaluated independently below.
    for part in parts:
        local_context_suppresses_active = _suppresses_active_context(part)
        compromise = _has(part, _COMPROMISE)
        unauthorized = _has(part, _UNAUTHORIZED)
        target = _has(part, _SENSITIVE_TARGET)
        action = _has(part, _CONTROL_ACTION)
        current = _has(part, _CURRENT)
        control_change = _has(part, _CONTROL_CHANGE)
        file_impact = _has(part, _FILE_IMPACT)
        session_token = _has(part, _SESSION_TOKEN) or (
            _has(part, (r"\bsession\b", r"\btoken\b", r"\bcookie\b", r"सत्र", r"সেশন"))
            and action
        )
        data_access = _has(part, _DATA_ACCESS)
        reset_followed = _has(part, _RESET_REVOCATION)
        # Ransomware plus concrete encryption/lock/access impact is an
        # active incident even when the writer uses a completed verb.
        ransomware_impact = _has(part, (r"\bransomware\b", r"র‍?্যানসমওয়্যার")) and (
            file_impact
            or _has(part, (r"\binaccessible\b", r"\bcan(?:not|'t) access\b"))
        )
        mass_file_impact = file_impact and current and _has(part, _MASS_FILE_IMPACT)
        admin_incident = unauthorized and target and (control_change or action)
        family_incident = (
            (compromise and (current or action or target))
            or admin_incident
            or ransomware_impact
            or mass_file_impact
            # Concrete ongoing file damage is an incident family even when
            # the message never labels it ransomware or an attack.
            or (file_impact and current)
            or (unauthorized and session_token and (current or action))
            or (unauthorized and data_access and (current or action))
            or (unauthorized and file_impact and (current or action))
        )
        if (
            family_incident
            and (current or reset_followed or ransomware_impact)
            and not local_context_suppresses_active
        ):
            active_evidence.extend(
                name
                for name, present in (
                    (
                        "threat_signal",
                        compromise or ransomware_impact or mass_file_impact,
                    ),
                    ("unauthorized_actor_or_control", unauthorized or admin_incident),
                    ("sensitive_action", action or control_change),
                    ("active_or_ongoing_signal", current or reset_followed),
                    ("impact_signal", file_impact or data_access or ransomware_impact),
                    ("session_or_token_activity", session_token),
                )
                if present and name not in active_evidence
            )
        elif family_incident or compromise or unauthorized or uncertain:
            review_evidence.extend(
                name
                for name, present in (
                    ("threat_signal", compromise or ransomware_impact),
                    ("unauthorized_actor_or_control", unauthorized),
                    ("sensitive_action", action or control_change),
                    ("impact_signal", file_impact or data_access),
                    ("suspicion_signal", uncertain),
                )
                if present and name not in review_evidence
            )

    # Correlate evidence split between subject and body, but do not let a
    # historical/negated/advice clause suppress an independent active clause.
    if not active_evidence:
        unsuppressed_activity = any(
            (_has(part, _CURRENT) or _has(part, _RESET_REVOCATION))
            and not _suppresses_active_context(part)
            for part in parts
        )
        compromise = _has(text, _COMPROMISE)
        unauthorized = _has(text, _UNAUTHORIZED)
        target = _has(text, _SENSITIVE_TARGET)
        action = _has(text, _CONTROL_ACTION)
        current = _has(text, _CURRENT)
        control_change = _has(text, _CONTROL_CHANGE)
        file_impact = _has(text, _FILE_IMPACT)
        session_token = _has(text, _SESSION_TOKEN) or (
            _has(
                text,
                (r"\bsession\b", r"\btoken\b", r"\bcookie\b", r"सत्र", r"সেশন"),
            )
            and action
        )
        data_access = _has(text, _DATA_ACCESS)
        reset_followed = _has(text, _RESET_REVOCATION)
        ransomware_impact = _has(text, (r"\bransomware\b", r"র‍?্যানসমওয়্যার")) and (
            file_impact
            or _has(text, (r"\binaccessible\b", r"\bcan(?:not|'t) access\b"))
        )
        mass_file_impact = file_impact and current and _has(text, _MASS_FILE_IMPACT)
        admin_incident = unauthorized and target and (control_change or action)
        family_incident = (
            (compromise and (current or action or target))
            or admin_incident
            or ransomware_impact
            or mass_file_impact
            or (file_impact and current)
            or (unauthorized and session_token and (current or action))
            or (unauthorized and data_access and (current or action))
            or (unauthorized and file_impact and (current or action))
        )
        if family_incident and unsuppressed_activity:
            active_evidence.extend(
                name
                for name, present in (
                    (
                        "threat_signal",
                        compromise or ransomware_impact or mass_file_impact,
                    ),
                    ("unauthorized_actor_or_control", unauthorized or admin_incident),
                    ("sensitive_action", action or control_change),
                    ("active_or_ongoing_signal", current or reset_followed),
                    ("impact_signal", file_impact or data_access or ransomware_impact),
                    ("session_or_token_activity", session_token),
                )
                if present and name not in active_evidence
            )
        elif family_incident or compromise or unauthorized or uncertain:
            review_evidence.extend(
                name
                for name, present in (
                    ("threat_signal", compromise or ransomware_impact),
                    ("unauthorized_actor_or_control", unauthorized),
                    ("sensitive_action", action or control_change),
                    ("impact_signal", file_impact or data_access),
                    ("suspicion_signal", uncertain),
                )
                if present and name not in review_evidence
            )

    active = bool(active_evidence)
    threat = any_signal(_COMPROMISE) or "threat_signal" in active_evidence
    impact = any_signal(_FILE_IMPACT) or any_signal(_DATA_ACCESS)
    current = any_signal(_CURRENT) or "active_or_ongoing_signal" in active_evidence
    suspicion = bool(review_evidence) or uncertain
    security_activity = any(
        _has(part, _CONTROL_CHANGE)
        or _has(part, _SESSION_TOKEN)
        or (
            _has(part, _CONTROL_ACTION)
            and (
                _has(part, _SENSITIVE_TARGET)
                or _has(part, (r"\bpassword\w*\b", r"পাসওয়ার্ড", r"पासवर्ड"))
            )
        )
        for part in parts
    )
    evidence = tuple(
        name
        for name, present in (
            ("quoted_text", quoted),
            ("threat_signal", threat),
            ("active_or_ongoing_signal", current),
            ("impact_signal", impact),
            ("suspicion_signal", suspicion),
            ("advice_or_prevention", advice),
            ("historical_or_resolved", historical),
            ("authorized_activity", authorized),
            ("negated_event", negated),
            *tuple(
                (item, True)
                for item in active_evidence
                if item
                not in {"threat_signal", "active_or_ongoing_signal", "impact_signal"}
            ),
        )
        if present
    )
    flags = {
        "security_escalation": False,
        "security_review_required": False,
        "quoted": quoted,
        "threat_signal": threat,
        "active_or_ongoing": current,
        "impact_signal": impact,
        "security_activity": security_activity,
        "suspicion_signal": suspicion,
        "advice_or_hypothetical": advice,
        "historical_or_resolved": historical,
        "authorized_activity": authorized,
        "negated_event": negated,
        "language_form_observed": language_form is not None,
    }

    # Context markers suppress only when there is no independent active
    # incident clause.  This preserves "incident is active; prevention advice
    # follows" and "old issue, but the attacker is active again".
    if quoted or (
        not active
        and (advice or authorized or historical or (negated and not suspicion))
    ):
        return IncidentPolicyDecision(
            "ordinary", "non_active_security_context", evidence, flags
        )
    if active:
        flags["security_escalation"] = True
        if security_queue_id is None:
            return IncidentPolicyDecision(
                "controlled_failure", "security_queue_unavailable", evidence, flags
            )
        return IncidentPolicyDecision(
            "security_escalation",
            "confirmed_active_security_incident",
            evidence,
            flags,
            security_queue_id,
        )
    if threat or suspicion:
        flags["security_review_required"] = True
        if triage_queue_id is None:
            return IncidentPolicyDecision(
                "controlled_failure", "triage_queue_unavailable", evidence, flags
            )
        return IncidentPolicyDecision(
            "security_review",
            "suspected_security_incident",
            evidence,
            flags,
            triage_queue_id,
        )
    return IncidentPolicyDecision("ordinary", "ordinary_account_case", evidence, flags)


class IncidentPolicy:
    """Small object wrapper for callers that prefer dependency injection."""

    def decide(
        self, subject: str, body: str, **queues: int | str | None
    ) -> IncidentPolicyDecision:
        return decide_incident_policy(subject, body, **queues)


apply_incident_policy = decide_incident_policy
