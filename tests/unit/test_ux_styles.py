from pathlib import Path

STYLESHEET = Path(__file__).parents[2] / "src" / "helpdesk" / "static" / "styles.css"


def test_mobile_table_override_is_scoped_to_inbox_cards():
    styles = STYLESHEET.read_text(encoding="utf-8")

    assert ".inbox-table-wrap {" in styles
    assert ".inbox-table-wrap {\n    overflow: visible;" in styles
    assert ".table-wrap {\n    overflow: visible;" not in styles


def test_model_badges_can_wrap_without_forcing_the_page_wider():
    styles = STYLESHEET.read_text(encoding="utf-8")

    assert ".model-badge {" in styles
    assert "max-width: 100%;" in styles
    assert "overflow-wrap: anywhere;" in styles
    assert "white-space: normal;" in styles
