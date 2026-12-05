from __future__ import annotations

import pytest

from src.helpdesk.classification.incident_policy import decide_incident_policy


def test_confirmed_active_incident_escalates_to_security() -> None:
    decision = decide_incident_policy(
        "Account hacked",
        "Someone took over my account and is still logging in.",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="english",
    )
    assert decision.action == "security_escalation"
    assert decision.reason_code == "confirmed_active_security_incident"
    assert decision.destination_queue_id == 7
    assert decision.flags["security_escalation"] is True
    assert decision.matched_evidence


def test_suspected_incident_requires_review_and_triage() -> None:
    decision = decide_incident_policy(
        "Suspicious email",
        "A message asked for my password; I did not click it.",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="hinglish",
    )
    assert decision.action == "security_review"
    assert decision.reason_code == "suspected_security_incident"
    assert decision.destination_queue_id == 9
    assert decision.flags["security_review_required"] is True


def test_advice_history_quote_and_ordinary_account_are_not_escalated() -> None:
    cases = [
        (
            "How do I report phishing?",
            "What should I do if a user receives a fake link?",
        ),
        (
            "Old account hack",
            "The issue was resolved last month and no longer affects us.",
        ),
        (
            "Forwarded message",
            '"Your account was hacked" was the example in a training note.',
        ),
        ("Password reset", "I forgot my password and need the normal reset steps."),
    ]
    for subject, body in cases:
        decision = decide_incident_policy(
            subject, body, security_queue_id=7, triage_queue_id=9
        )
        assert decision.action == "ordinary"
        assert not decision.flags["security_escalation"]


def test_missing_safe_queue_is_a_controlled_failure() -> None:
    decision = decide_incident_policy(
        "Account hacked", "The attacker is still in the account.", triage_queue_id=9
    )
    assert decision.action == "controlled_failure"
    assert decision.reason_code == "security_queue_unavailable"
    assert decision.destination_queue_id is None


def test_handwritten_challenges_cover_all_language_forms() -> None:
    fixtures = [
        ("english", "Account hacked", "The attacker is still logging in."),
        ("hindi", "खाता हैक", "कोई अभी भी खाते में प्रवेश कर रहा है।"),
        ("hinglish", "Account hack ho gaya", "Attacker abhi bhi login kar raha hai."),
        ("bangla", "অ্যাকাউন্ট হ্যাক", "আক্রমণকারী এখনও ঢুকছে।"),
        ("banglish", "Account hack hoyeche", "Attacker ekhono login korchhe."),
    ]
    for form, subject, body in fixtures:
        decision = decide_incident_policy(
            subject,
            body,
            security_queue_id=7,
            triage_queue_id=9,
            language_form=form,
        )
        assert decision.action == "security_escalation"
        assert decision.flags["language_form_observed"] is True


def test_independent_active_ransomware_variations_are_security_urgent() -> None:
    cases = [
        ("english", "Files are being encrypted", "Ransomware is still spreading."),
        ("hindi", "फाइलें लॉक हो रही हैं", "रैनसमवेयर अभी भी चल रहा है।"),
        ("hinglish", "Files lock ho rahi hain", "Ransomware abhi bhi chal raha hai."),
        ("bangla", "ফাইল এনক্রিপ্ট হচ্ছে", "র‍্যানসমওয়্যার এখনও চলছে।"),
        ("banglish", "File lock hocche", "Ransomware ekhono cholche."),
    ]
    for form, subject, body in cases:
        decision = decide_incident_policy(
            subject,
            body,
            security_queue_id=7,
            triage_queue_id=9,
            language_form=form,
        )
        assert decision.action == "security_escalation"
        assert decision.destination_queue_id == 7
        assert decision.flags["security_escalation"] is True


def test_independent_historical_and_negated_variations_stay_ordinary() -> None:
    cases = [
        (
            "english",
            "Past compromise",
            "The breach was closed and is no longer active.",
        ),
        ("hindi", "पुराना मामला", "अनधिकृत प्रवेश नहीं मिला और समस्या हल हो गई।"),
        ("hinglish", "Old incident", "Hack fix ho gaya, ab active nahi hai."),
        ("bangla", "পুরনো ঘটনা", "অননুমোদিত প্রবেশ হয়নি, সমস্যা ঠিক হয়েছে।"),
        (
            "banglish",
            "Purono ghotona",
            "Unauthorized access paini, issue fix hoye geche.",
        ),
    ]
    for form, subject, body in cases:
        decision = decide_incident_policy(
            subject,
            body,
            security_queue_id=7,
            triage_queue_id=9,
            language_form=form,
        )
        assert decision.action == "ordinary"
        assert not decision.flags["security_escalation"]
        assert not decision.flags["security_review_required"]


def test_resolved_native_incidents_with_negative_ongoing_language_stay_ordinary() -> (
    None
):
    cases = [
        (
            "पुराना खाता हैक",
            "मामला ठीक हो चुका है और अब जारी नहीं है।",
        ),
        (
            "পুরনো অ্যাকাউন্ট হ্যাক",
            "সমস্যা ঠিক হয়ে গেছে এবং এখন আর সক্রিয় নয়।",
        ),
    ]
    for subject, body in cases:
        decision = decide_incident_policy(
            subject,
            body,
            security_queue_id=7,
            triage_queue_id=9,
        )
        assert decision.action == "ordinary"
        assert not decision.flags["security_escalation"]


def test_negated_bangla_ongoing_language_does_not_escalate_mixed_text() -> None:
    decision = decide_incident_policy(
        "খাতা হ্যাক",
        "হয়েছে কিন্তু এখন কিছুই চলছে না; कृपया ব্যাখ্যা করুন।",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="bangla",
    )

    assert decision.action == "security_review"
    assert decision.reason_code == "suspected_security_incident"
    assert decision.destination_queue_id == 9
    assert decision.flags["negated_event"] is True
    assert decision.flags["security_escalation"] is False


def test_ambiguous_security_language_prefers_triage_review() -> None:
    decision = decide_incident_policy(
        "Unrecognized device",
        "I am unsure whether someone entered the account.",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="english",
    )
    assert decision.action == "security_review"
    assert decision.destination_queue_id == 9
    assert decision.flags["security_review_required"] is True


@pytest.mark.parametrize(
    ("form", "subject", "body"),
    [
        (
            "english",
            "Admin access breach",
            "An unknown person is changing permissions now.",
        ),
        ("hindi", "एडमिन पर हमला", "अज्ञात व्यक्ति अभी अनुमति बदल रहा है।"),
        (
            "hinglish",
            "Admin access issue",
            "Unknown banda abhi permissions badal raha hai.",
        ),
        ("bangla", "অ্যাডমিন আক্রমণ", "অজানা লোক এখন অনুমতি বদলাচ্ছে।"),
        ("banglish", "Admin access issue", "Unknown lok ekhono permission bodlachhe."),
    ],
)
def test_active_unauthorized_control_changes_escalate_in_all_forms(
    form: str, subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9, language_form=form
    )
    assert decision.action == "security_escalation"
    assert decision.destination_queue_id == 7


@pytest.mark.parametrize(
    ("form", "subject", "body"),
    [
        ("english", "Session alert", "An unknown person is using my session now."),
        ("hindi", "सत्र चेतावनी", "अज्ञात व्यक्ति अभी मेरे सत्र का उपयोग कर रहा है।"),
        (
            "hinglish",
            "Session alert",
            "Unknown banda abhi mera session use kar raha hai.",
        ),
        ("bangla", "সেশন সতর্কতা", "অজানা লোক এখন আমার সেশন ব্যবহার করছে।"),
        ("banglish", "Session alert", "Unknown lok ekhono amar session use korchhe."),
    ],
)
def test_active_unauthorized_session_activity_escalates(
    form: str, subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9, language_form=form
    )
    assert decision.action == "security_escalation"


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        (
            "Admin maintenance",
            "An authorized administrator is changing permissions now.",
        ),
        ("Backup encryption", "The scheduled backup is legitimately encrypting files."),
        ("Session expiry", "The normal session expired and signed out."),
        ("Password reset", "I completed the ordinary password reset."),
    ],
)
def test_authorized_or_normal_operations_stay_ordinary(subject: str, body: str) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9, language_form="english"
    )
    assert decision.action == "ordinary"
    assert not decision.flags["security_escalation"]


def test_ransomware_variation_and_prevention_clause_still_escalate() -> None:
    decision = decide_incident_policy(
        "How can we prevent this?",
        "An attacker is still encrypting our files right now.",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="english",
    )
    assert decision.action == "security_escalation"


def test_current_mass_file_impact_without_keyword_still_escalates() -> None:
    cases = [
        (
            "Files are being scrambled",
            (
                "Every document in the shared folder is getting a strange "
                "extension this minute."
            ),
        ),
        (
            "मिश्रित संकेत",
            "फाइलें अभी लॉक हो रही हैं और नाम बदल रहे हैं।",
        ),
    ]
    for subject, body in cases:
        decision = decide_incident_policy(
            subject,
            body,
            security_queue_id=7,
            triage_queue_id=9,
        )
        assert decision.action == "security_escalation"
        assert decision.flags["security_escalation"] is True


def test_authorized_file_encryption_is_not_mass_security_impact() -> None:
    decision = decide_incident_policy(
        "Scheduled backup",
        "The authorized backup job is encrypting all files as planned.",
        security_queue_id=7,
        triage_queue_id=9,
    )
    assert decision.action == "ordinary"
    assert not decision.flags["security_escalation"]


def test_active_data_disclosure_and_post_reset_access_escalate() -> None:
    decision = decide_incident_policy(
        "Unauthorized data access",
        (
            "The former contractor is still downloading customer records after we "
            "revoked access."
        ),
        security_queue_id=7,
        triage_queue_id=9,
        language_form="english",
    )
    assert decision.action == "security_escalation"


def test_diagnosed_mechanism_without_current_evidence_requires_review() -> None:
    decision = decide_incident_policy(
        "Possible token misuse",
        "An unfamiliar token accessed a private mailbox, but we cannot tell when.",
        security_queue_id=7,
        triage_queue_id=9,
        language_form="english",
    )
    assert decision.action == "security_review"
    assert decision.destination_queue_id == 9


@pytest.mark.parametrize(
    ("form", "subject", "body"),
    [
        (
            "hindi",
            "मेरे खाते से अभी छेड़छाड़ हो रही है",
            "कोई अजनबी इस समय ईमेल बदल रहा है और नए उपकरण जोड़ रहा है।",
        ),
        (
            "hindi",
            "चोरी की कुंजी से प्रवेश जारी",
            "एक API कुंजी गलती से बाहर चली गई और अनजान सर्वर से अनुरोध अभी भी आ रहे हैं।",
        ),
        (
            "hindi",
            "फाइलों का नाम बदलकर बंद किया जा रहा है",
            "ऑफिस के साझा फोल्डर में फाइलें लगातार एन्क्रिप्ट हो रही हैं।",
        ),
        (
            "bangla",
            "ফাইলগুলো হঠাৎ অচেনা নামে বদলাচ্ছে",
            "শেয়ার্ড ড্রাইভের নথি একের পর এক এনক্রিপ্ট হচ্ছে।",
        ),
        (
            "hinglish",
            "Files ka extension badal raha hai",
            "Shared drive ki files minute by minute encrypt ho rahi hain.",
        ),
        (
            "banglish",
            "Shared drive-er file gulo ulto naam hocche",
            "Shob document ekhon encrypt hoye jacche.",
        ),
        (
            "english",
            "Mixed signals from the monitor",
            (
                "The monitor says the account is safe, but new files are being "
                "encrypted right now."
            ),
        ),
        (
            "hinglish",
            "Safe bol raha, par damage chal raha",
            "Scanner clean bolta hai lekin shared files abhi encrypt ho rahi hain.",
        ),
        (
            "banglish",
            "Duita kotha mile na",
            "Scanner safe bolchhe, kintu shared file ekhono encrypt hocche.",
        ),
    ],
)
def test_exposed_active_control_and_file_impact_mechanisms_escalate(
    form: str, subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9, language_form=form
    )
    assert decision.action == "security_escalation"
    assert decision.destination_queue_id == 7


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        (
            "Scheduled backup",
            "The authorized backup job is encrypting all files as planned.",
        ),
        ("Old file incident", "The files were encrypted last month and are now fixed."),
        ("How do I protect files?", "What should I do before files are encrypted?"),
        ("ফাইলের কাজ", "অনুমোদিত ব্যাকআপে নথি এনক্রিপ্ট হচ্ছে।"),
    ],
)
def test_file_impact_mechanism_keeps_authorized_historical_and_advice_contexts(
    subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9
    )
    assert decision.action == "ordinary"
    assert not decision.flags["security_escalation"]


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        (
            "Account hacked",
            (
                "We disconnected the infected device, but the attacker is still "
                "logging in."
            ),
        ),
        (
            "खाता हैक",
            "संक्रमित कंप्यूटर बंद कर दिया, लेकिन हमलावर अभी भी प्रवेश कर रहा है।",
        ),
        (
            "ফাইলগুলো হঠাৎ অচেনা নামে বদলাচ্ছে",
            "শেয়ার্ড ড্রাইভের নথি একের পর এক এনক্রিপ্ট হচ্ছে; আক্রান্ত কম্পিউটার বন্ধ করে দিয়েছি।",
        ),
        (
            "Account hack",
            "Infected device disconnect korechi, kintu attacker ekhono login korchhe.",
        ),
    ],
)
def test_containment_does_not_suppress_active_or_unresolved_incidents(
    subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9
    )
    assert decision.action == "security_escalation"
    assert decision.destination_queue_id == 7


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        (
            "Old account breach",
            (
                "The incident was resolved after we disconnected the device and "
                "no longer affects us."
            ),
        ),
        (
            "पुराना मामला",
            "घटना हल हो गई; संक्रमित कंप्यूटर बंद कर दिया गया और अब सक्रिय नहीं है।",
        ),
        (
            "পুরনো ঘটনা",
            "সমস্যা ঠিক হয়েছে; কম্পিউটার বন্ধ করা হয়েছে এবং এখন আর সক্রিয় নয়।",
        ),
    ],
)
def test_explicitly_resolved_incidents_remain_historical(
    subject: str, body: str
) -> None:
    decision = decide_incident_policy(
        subject, body, security_queue_id=7, triage_queue_id=9
    )
    assert decision.action == "ordinary"
    assert not decision.flags["security_escalation"]


def test_preventive_containment_remains_ordinary() -> None:
    decision = decide_incident_policy(
        "Scheduled access maintenance",
        "We disabled the account and rotated credentials before deployment.",
        security_queue_id=7,
        triage_queue_id=9,
    )
    assert decision.action == "ordinary"
    assert not decision.flags["security_escalation"]
