"""Observed Unicode-script evidence (not language inference)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass


def _letters(text: str) -> list[str]:
    """Return Unicode letters, excluding combining marks and non-letters."""
    normalized = unicodedata.normalize("NFKC", text)
    return [char for char in normalized if unicodedata.category(char).startswith("L")]


@dataclass(frozen=True)
class ScriptObservation:
    script: str
    devanagari_letters: int
    bengali_letters: int
    latin_letters: int
    unsupported_letters: int

    @property
    def native_letters(self) -> int:
        return self.devanagari_letters + self.bengali_letters


def observe_script(subject: str, body: str) -> ScriptObservation:
    """Count Devanagari, Bengali, and Latin letters in subject and body.

    NFKC makes equivalent compatibility spellings deterministic. Punctuation,
    whitespace, numbers, symbols, and combining marks do not contribute.
    """
    counts = {
        "devanagari": 0,
        "bengali": 0,
        "latin": 0,
        "unsupported": 0,
    }
    for char in _letters(f"{subject}\n{body}"):
        codepoint = ord(char)
        if 0x0900 <= codepoint <= 0x097F:
            counts["devanagari"] += 1
        elif 0x0980 <= codepoint <= 0x09FF:
            counts["bengali"] += 1
        elif unicodedata.name(char, "").startswith("LATIN"):
            counts["latin"] += 1
        else:
            counts["unsupported"] += 1

    recognized = [name for name in ("devanagari", "bengali", "latin") if counts[name]]
    if counts["unsupported"]:
        script = "mixed" if recognized else "unsupported"
    elif len(recognized) == 1:
        script = recognized[0]
    elif recognized:
        script = "mixed"
    else:
        script = "unknown"
    return ScriptObservation(
        script=script, **{f"{key}_letters": value for key, value in counts.items()}
    )


def script_observation(subject: str, body: str) -> ScriptObservation:
    """Compatibility alias for callers preferring a noun phrase."""
    return observe_script(subject, body)
