import pytest

from helpdesk.classification.language import (
    HybridLanguageClassifier,
    UnsupportedScriptError,
    classify_language_form,
)


def row(subject: str, body: str, language: str) -> dict[str, str]:
    return {"subject": subject, "body": body, "language": language}


def test_hybrid_uses_native_script_observation_and_derives_form() -> None:
    classifier = HybridLanguageClassifier().fit(
        [
            row("payment refund", "please refund the charge", "en"),
            row("mera account", "password reset karna hai", "hi"),
            row("আমার পেমেন্ট", "টাকা ফেরত চাই", "bn"),
        ]
    )

    prediction = classifier.predict("আমার চার্জ", "টাকা কাটা গেছে")

    assert prediction.language == "bn"
    assert prediction.language_confidence == 1.0
    assert classify_language_form(prediction.language, "bengali") == "bangla"
    assert classifier.model_version
    assert prediction.language_form == "bangla"
    assert prediction.script == "bengali"
    assert prediction.language_confidence == 1.0


def test_classifier_boundary_consumes_only_subject_and_body() -> None:
    classifier = HybridLanguageClassifier().fit(
        [
            row("English request", "please help", "en"),
            row("मदद चाहिए", "पासवर्ड भूल गया", "hi"),
            row("সাহায্য চাই", "পাসওয়ার্ড ভুলে গেছি", "bn"),
        ]
    )

    assert classifier.predict("please help", "with login").language == "en"


def test_unsupported_script_is_explicitly_rejected() -> None:
    classifier = HybridLanguageClassifier().fit(
        [
            row("English request", "please help", "en"),
            row("मदद चाहिए", "पासवर्ड भूल गया", "hi"),
            row("সাহায্য চাই", "পাসওয়ার্ড ভুলে গেছি", "bn"),
        ]
    )

    with pytest.raises(UnsupportedScriptError):
        classifier.predict("Καλημέρα", "χρειάζομαι βοήθεια")
