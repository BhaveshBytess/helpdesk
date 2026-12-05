"""Candidate language classifiers for the frozen Day 2 corpus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import FeatureUnion, Pipeline

from .script import observe_script

LANGUAGES = ("en", "hi", "bn")
LANGUAGE_FORMS = ("english", "hindi", "hinglish", "bangla", "banglish")
SUPPORTED_SCRIPTS = ("latin", "devanagari", "bengali", "mixed")


class UnsupportedScriptError(ValueError):
    """Raised when language inference has no supported script evidence."""


@dataclass(frozen=True)
class LanguagePrediction:
    language: str
    language_form: str
    script: str
    language_confidence: float
    model_version: str

    def __post_init__(self) -> None:
        if self.language not in LANGUAGES:
            raise ValueError(f"invalid language: {self.language}")
        if self.language_form not in LANGUAGE_FORMS:
            raise ValueError(f"invalid language form: {self.language_form}")
        if self.script not in SUPPORTED_SCRIPTS:
            raise ValueError(f"invalid supported script: {self.script}")
        expected_form = classify_language_form(self.language, self.script)
        if self.language_form != expected_form:
            raise ValueError(
                f"language_form {self.language_form!r} does not match "
                f"{self.language!r}/{self.script!r}"
            )
        if not 0 <= self.language_confidence <= 1:
            raise ValueError("language_confidence must be in [0, 1]")
        if not self.model_version.strip():
            raise ValueError("model_version must be nonempty")


def _text(record: dict[str, object]) -> str:
    return f"{record['subject']}\n{record['body']}"


def classify_language_form(language: str, script: str) -> str:
    if language == "en":
        return "english"
    if language == "hi":
        return "hindi" if script in {"devanagari", "mixed"} else "hinglish"
    if language == "bn":
        return "bangla" if script in {"bengali", "mixed"} else "banglish"
    raise ValueError(f"unsupported language: {language}")


@dataclass
class LanguageClassifier:
    """Statistical classifier fitted only on records supplied to fit()."""

    feature_mode: str = "char"
    model_version: str = "d2-char-tfidf-logreg-v1"

    def __post_init__(self) -> None:
        if self.feature_mode == "char":
            self.model_version = "d2-char-tfidf-logreg-v1"
            vectorizer = TfidfVectorizer(
                analyzer="char", ngram_range=(2, 5), min_df=1, sublinear_tf=True
            )
        elif self.feature_mode == "char_word":
            self.model_version = "d2-char-word-tfidf-logreg-v1"
            vectorizer = FeatureUnion(
                [
                    (
                        "char",
                        TfidfVectorizer(
                            analyzer="char",
                            ngram_range=(2, 5),
                            min_df=1,
                            sublinear_tf=True,
                        ),
                    ),
                    (
                        "word",
                        TfidfVectorizer(
                            analyzer="word",
                            ngram_range=(1, 2),
                            min_df=1,
                            sublinear_tf=True,
                        ),
                    ),
                ]
            )
        else:
            raise ValueError("feature_mode must be char or char_word")
        self.pipeline = Pipeline(
            [
                ("features", vectorizer),
                ("model", LogisticRegression(max_iter=1000, random_state=0)),
            ]
        )

    def fit(self, records: Iterable[dict[str, object]]) -> "LanguageClassifier":
        rows = list(records)
        self.pipeline.fit(
            [_text(row) for row in rows], [row["language"] for row in rows]
        )
        return self

    def predict(self, subject: str, body: str) -> LanguagePrediction:
        probabilities = self.pipeline.predict_proba([f"{subject}\n{body}"])[0]
        index = int(probabilities.argmax())
        language = str(self.pipeline.classes_[index])
        observation = observe_script(subject, body)
        if observation.script in {"unknown", "unsupported"} or (
            observation.unsupported_letters > 0
        ):
            raise UnsupportedScriptError(
                f"unsupported or absent script evidence: {observation.script}"
            )
        return LanguagePrediction(
            language=language,
            language_form=classify_language_form(language, observation.script),
            script=observation.script,
            language_confidence=float(probabilities[index]),
            model_version=self.model_version,
        )

    def predict_records(self, records: Iterable[dict[str, object]]) -> list[str]:
        return [
            self.predict(str(row["subject"]), str(row["body"])).language
            for row in records
        ]


class MajorityLanguageClassifier:
    """Train-majority baseline with deterministic language tie-breaking."""

    model_version = "d2-language-majority-v1"

    def fit(self, records: Iterable[dict[str, object]]) -> "MajorityLanguageClassifier":
        labels = [str(row["language"]) for row in records]
        if not labels:
            raise ValueError("at least one training record is required")
        self.label = min(
            LANGUAGES, key=lambda item: (-labels.count(item), LANGUAGES.index(item))
        )
        self.confidence = labels.count(self.label) / len(labels)
        return self

    def predict(self, subject: str, body: str) -> LanguagePrediction:
        del subject, body
        if not hasattr(self, "label"):
            raise RuntimeError("classifier has not been fitted")
        return LanguagePrediction(
            language=self.label,
            language_form=classify_language_form(self.label, "latin"),
            script="latin",
            language_confidence=self.confidence,
            model_version=self.model_version,
        )


class HybridLanguageClassifier(LanguageClassifier):
    """Use native Unicode evidence, statistical classification for Latin text."""

    model_version = "d2-hybrid-native-plus-latin-v1"

    def __post_init__(self) -> None:
        super().__post_init__()
        self.model_version = "d2-hybrid-native-plus-latin-v1"

    def predict(self, subject: str, body: str) -> LanguagePrediction:
        observation = observe_script(subject, body)
        if observation.unsupported_letters > 0:
            raise UnsupportedScriptError(
                f"unsupported script evidence: {observation.unsupported_letters}"
            )
        if observation.devanagari_letters and observation.bengali_letters:
            language = (
                "hi"
                if observation.devanagari_letters >= observation.bengali_letters
                else "bn"
            )
            native_total = observation.devanagari_letters + observation.bengali_letters
            confidence = (
                max(observation.devanagari_letters, observation.bengali_letters)
                / native_total
            )
            return LanguagePrediction(
                language=language,
                language_form=classify_language_form(language, "mixed"),
                script="mixed",
                language_confidence=confidence,
                model_version=self.model_version,
            )
        if observation.devanagari_letters:
            return LanguagePrediction(
                language="hi",
                language_form="hindi",
                script=observation.script,
                language_confidence=1.0,
                model_version=self.model_version,
            )
        if observation.bengali_letters:
            return LanguagePrediction(
                language="bn",
                language_form="bangla",
                script=observation.script,
                language_confidence=1.0,
                model_version=self.model_version,
            )
        return super().predict(subject, body)
