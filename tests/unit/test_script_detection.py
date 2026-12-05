from helpdesk.classification.script import observe_script


def test_script_counts_letters_only_and_handles_mixed_text() -> None:
    observation = observe_script("नमस्ते, 123!", "বাংলা + hello…")

    assert observation.script == "mixed"
    assert observation.devanagari_letters == 4
    assert observation.bengali_letters == 2
    assert observation.latin_letters == 5


def test_latin_punctuation_numbers_and_combining_marks_do_not_become_script() -> None:
    observation = observe_script("Cafe\u0301 42!!!", "plain")

    assert observation.script == "latin"
    assert observation.devanagari_letters == 0
    assert observation.bengali_letters == 0
    assert observation.latin_letters == 9


def test_unicode_latin_letters_are_counted_and_unsupported_letters_are_reported() -> (
    None
):
    latin = observe_script("Café", "")
    unsupported = observe_script("Καλημέρα", "")

    assert latin.script == "latin"
    assert latin.latin_letters == 4
    assert unsupported.script == "unsupported"
    assert unsupported.unsupported_letters == 8
