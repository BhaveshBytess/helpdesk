import pytest
from pydantic import ValidationError

from helpdesk.models import IntakeSource
from helpdesk.tickets import TicketCreateInput


def valid_input(**overrides):
    values = {
        "customer_name": "  Ada Lovelace  ",
        "customer_email": "ada@example.com",
        "subject": "  A question  ",
        "body": "  Hello\n\n世界  ",
        "source": IntakeSource.WEB,
    }
    values.update(overrides)
    return values


def test_valid_input_trims_only_outer_text_and_forbids_privileged_fields():
    result = TicketCreateInput.model_validate(valid_input())

    assert result.customer_name == "Ada Lovelace"
    assert result.subject == "A question"
    assert result.body == "Hello\n\n世界"
    assert result.source is IntakeSource.WEB

    with pytest.raises(ValidationError):
        TicketCreateInput.model_validate(valid_input(ticket_number="HD-SECRET"))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("customer_name", " \n"),
        ("subject", "\t"),
        ("body", " \n\t"),
        ("customer_name", "a" * 121),
        ("subject", "a" * 201),
        ("body", "a" * 10001),
        ("customer_email", "not-an-email"),
        ("customer_email", f"{'a' * 245}@example.com"),
    ],
)
def test_invalid_input_is_rejected(field, value):
    with pytest.raises(ValidationError):
        TicketCreateInput.model_validate(valid_input(**{field: value}))


def test_unknown_source_is_rejected():
    with pytest.raises(ValidationError):
        TicketCreateInput.model_validate(valid_input(source="email"))
