from pathlib import Path

from sqlalchemy import select

from helpdesk.classification.service import RawClassification
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    Category,
    Message,
    Prediction,
    Queue,
    RoutingRule,
    Ticket,
    Urgency,
)
from helpdesk.tickets import TicketCreateInput, TicketCreationService


class FakeClassifier:
    def __init__(self, prediction: RawClassification) -> None:
        self.prediction = prediction

    def predict(self, subject: str, body: str) -> RawClassification:
        assert subject
        assert body
        return self.prediction


class FailingClassifier:
    def predict(self, subject: str, body: str) -> RawClassification:
        raise RuntimeError("model unavailable")


def _input(subject: str, body: str) -> TicketCreateInput:
    return TicketCreateInput(
        customer_name="Customer",
        customer_email="customer@example.com",
        subject=subject,
        body=body,
        source="web",
    )


def _prediction(
    **overrides: str | float | tuple[tuple[str, float], ...],
) -> RawClassification:
    values: dict[str, str | float | tuple[tuple[str, float], ...]] = {
        "language": "en",
        "language_form": "english",
        "script": "latin",
        "category": "account",
        "urgency": "normal",
        "language_confidence": 0.95,
        "category_confidence": 0.95,
        "urgency_confidence": 0.95,
        "model_version": "test-classifier-v1",
        "urgency_scores": (),
    }
    values.update(overrides)
    return RawClassification(**values)  # type: ignore[arg-type]


def _factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "live-classification.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queues = {
            slug: Queue(slug=slug, name=slug.title(), is_active=True)
            for slug in ("triage", "billing", "technical", "security", "account")
        }
        session.add_all(queues.values())
        session.flush()
        session.add(
            RoutingRule(
                name="account rule",
                priority=10,
                enabled=True,
                conditions={"category": ["account"]},
                queue_id=queues["account"].id,
            )
        )
    return engine, factory


def test_live_creation_persists_raw_prediction_and_immutable_initial_route(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory, classifier=FakeClassifier(_prediction())
        ).create(_input("Password reset", "I forgot my password."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            prediction = session.scalar(select(Prediction))
            assert ticket is not None
            assert ticket.queue.slug == "account"
            assert ticket.initial_route_queue_id == ticket.queue_id
            assert ticket.initial_routing_rule_id == 1
            assert ticket.initial_decision_reason_code == "matched_rule"
            assert ticket.automatic_classification_succeeded is True
            assert prediction is not None
            assert prediction.category is Category.ACCOUNT
            assert prediction.model_version == "test-classifier-v1"
            assert prediction.urgency_scores is None
            assert session.scalar(select(Message)) is not None
    finally:
        engine.dispose()


def test_live_creation_persists_provisional_operational_priority(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="account",
                    urgency="normal",
                    urgency_confidence=0.84,
                    urgency_scores=(
                        ("low", 0.05),
                        ("normal", 0.84),
                        ("high", 0.08),
                        ("urgent", 0.03),
                    ),
                )
            ),
        ).create(_input("Account access", "The account is slow to open."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            prediction = session.scalar(select(Prediction))
            assert ticket is not None
            assert ticket.queue.slug == "account"
            assert ticket.urgency is Urgency.NORMAL
            assert ticket.operational_priority == "urgent"
            assert ticket.operational_priority_provisional is True
            assert ticket.severity_review_status == "pending"
            assert prediction is not None
            assert prediction.urgency is Urgency.NORMAL
            assert prediction.urgency_scores == {
                "low": 0.05,
                "normal": 0.84,
                "high": 0.08,
                "urgent": 0.03,
            }
    finally:
        engine.dispose()


def test_triage_route_does_not_gain_redundant_severity_review(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="other",
                    urgency="normal",
                    urgency_confidence=0.84,
                    urgency_scores=(
                        ("low", 0.05),
                        ("normal", 0.84),
                        ("high", 0.08),
                        ("urgent", 0.03),
                    ),
                )
            ),
        ).create(_input("Unmatched request", "Please route this request."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.operational_priority == "normal"
            assert ticket.operational_priority_provisional is False
            assert ticket.severity_review_status == "not_required"
    finally:
        engine.dispose()


def test_confirmed_security_policy_precedes_confidence_and_rules(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        with session_scope(factory) as session:
            session.query(Queue).filter(Queue.slug == "triage").delete()
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="account",
                    urgency="normal",
                    language_confidence=0.4,
                    category_confidence=0.2,
                    urgency_confidence=0.4,
                )
            ),
        ).create(
            _input(
                "Account hacked",
                "Someone took over my account and is still logging in.",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "security"
            assert ticket.category is Category.SECURITY
            assert ticket.urgency is Urgency.URGENT
            assert ticket.security_escalation is True
            assert ticket.security_review_required is False
            assert ticket.initial_routing_rule_id is None
            assert ticket.initial_decision_reason_code == (
                "confirmed_active_security_incident"
            )
    finally:
        engine.dispose()


def test_mixed_script_negated_security_text_abstains_to_triage(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    language="bn",
                    language_form="bangla",
                    script="mixed",
                    category="security",
                    urgency="urgent",
                )
            ),
        ).create(
            _input(
                "খাতা হ্যাক",
                "হয়েছে কিন্তু এখন কিছুই চলছে না; कृपया ব্যাখ্যা করুন।",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.initial_decision_reason_code == "suspected_security_incident"
            assert ticket.security_escalation is False
            assert ticket.security_review_required is True
            assert ticket.automatic_classification_succeeded is True
    finally:
        engine.dispose()


def test_confidence_abstention_keeps_evidence_but_routes_to_triage(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    language_confidence=0.4,
                    category_confidence=0.2,
                    urgency_confidence=0.4,
                )
            ),
        ).create(_input("Routine question", "Please explain this setting."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.category is Category.ACCOUNT
            assert ticket.automatic_classification_succeeded is False
            assert ticket.initial_decision_reason_code == "confidence_below_threshold"
            assert len(ticket.predictions) == 1
    finally:
        engine.dispose()


def test_uncertain_urgency_routes_by_category_with_review_evidence(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="technical",
                    urgency="normal",
                    language_confidence=0.9,
                    category_confidence=0.9,
                    urgency_confidence=0.4,
                )
            ),
        ).create(_input("Password reset", "I forgot my password."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.urgency is Urgency.NORMAL
            assert ticket.initial_decision_reason_code == "urgency_requires_review"
            assert (
                ticket.initial_decision_reason
                == "Destination was selected without an urgency-sensitive rule; "
                "urgency remains below its review threshold."
            )
            assert ticket.automatic_classification_succeeded is True
            assert ticket.security_review_required is False
    finally:
        engine.dispose()


def test_urgency_sensitive_rule_abstains_to_triage(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        with session_scope(factory) as session:
            security = session.scalar(select(Queue).where(Queue.slug == "security"))
            assert security is not None
            session.add(
                RoutingRule(
                    name="urgent account review",
                    priority=1,
                    enabled=True,
                    conditions={"category": ["account"], "urgency": ["urgent"]},
                    queue_id=security.id,
                )
            )

        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="account",
                    urgency="normal",
                    language_confidence=0.9,
                    category_confidence=0.9,
                    urgency_confidence=0.4,
                )
            ),
        ).create(_input("Password reset", "I forgot my password."))

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.initial_decision_reason_code == "urgency_routing_uncertain"
            assert (
                ticket.initial_decision_reason
                == "Urgency is below its routing threshold; automatic "
                "assignment abstained to triage."
            )
            assert ticket.automatic_classification_succeeded is False
    finally:
        engine.dispose()


def test_material_category_and_language_uncertainty_route_to_triage(tmp_path):
    for index, overrides in enumerate(
        (
            {"category_confidence": 0.2},
            {"language_confidence": 0.4},
        )
    ):
        database_dir = tmp_path / f"live-{index}"
        database_dir.mkdir()
        engine, factory = _factory(database_dir)
        try:
            prediction_values = {
                "category": "account",
                "language_confidence": 0.9,
                "category_confidence": 0.9,
                "urgency_confidence": 0.9,
                **overrides,
            }
            result = TicketCreationService(
                factory,
                classifier=FakeClassifier(_prediction(**prediction_values)),
            ).create(_input("Password reset", "I forgot my password."))

            with session_scope(factory) as session:
                ticket = session.get(Ticket, result.ticket_id)
                assert ticket is not None
                assert ticket.queue.slug == "triage"
                assert ticket.initial_decision_reason_code == (
                    "confidence_below_threshold"
                )
                assert ticket.automatic_classification_succeeded is False
        finally:
            engine.dispose()


def test_suspected_security_incident_retains_review_evidence(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(_prediction()),
        ).create(
            _input(
                "Suspicious email",
                "A message asked for my password; I did not click it.",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.security_review_required is True
            assert ticket.severity_review_status == "pending"
            assert ticket.operational_priority == "high"
            assert ticket.severity_review_deadline is not None
            assert ticket.initial_decision_reason_code == (
                "suspected_security_incident"
            )
    finally:
        engine.dispose()


def test_confirmed_api_key_activity_escalates_before_confidence_gating(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="technical",
                    urgency="urgent",
                    language_confidence=0.95,
                    category_confidence=0.95,
                    urgency_confidence=0.95,
                )
            ),
        ).create(
            _input(
                "चोरी की कुंजी से प्रवेश जारी",
                "एक API कुंजी गलती से बाहर चली गई और अनजान सर्वर से अनुरोध अभी भी आ रहे हैं।",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "security"
            assert ticket.initial_decision_reason_code == (
                "confirmed_active_security_incident"
            )
            assert ticket.security_escalation is True
            assert ticket.security_review_required is False
            assert ticket.urgency is Urgency.URGENT
    finally:
        engine.dispose()


def test_unconfirmed_activity_signal_stays_in_review_triage(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="technical",
                    urgency="urgent",
                    language_confidence=0.95,
                    category_confidence=0.95,
                    urgency_confidence=0.95,
                )
            ),
        ).create(
            _input(
                "Password update",
                "I am changing my password now.",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.initial_decision_reason_code == (
                "security_signal_requires_review"
            )
            assert ticket.security_escalation is False
            assert ticket.security_review_required is True
    finally:
        engine.dispose()


def test_authorized_file_operation_remains_ordinary_automatic(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(
            factory,
            classifier=FakeClassifier(
                _prediction(
                    category="account",
                    urgency="normal",
                    language_confidence=0.95,
                    category_confidence=0.95,
                    urgency_confidence=0.95,
                )
            ),
        ).create(
            _input(
                "Scheduled backup",
                "The authorized backup job is encrypting all files as planned.",
            )
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "account"
            assert ticket.initial_decision_reason_code == "matched_rule"
            assert ticket.security_review_required is False
    finally:
        engine.dispose()


def test_classifier_failure_preserves_unclassified_submission_on_triage(tmp_path):
    engine, factory = _factory(tmp_path)
    try:
        result = TicketCreationService(factory, classifier=FailingClassifier()).create(
            _input("Question", "Please help.")
        )

        with session_scope(factory) as session:
            ticket = session.get(Ticket, result.ticket_id)
            assert ticket is not None
            assert ticket.queue.slug == "triage"
            assert ticket.language is None
            assert ticket.category is None
            assert ticket.urgency is None
            assert ticket.initial_decision_reason_code == "classification_failed"
            assert ticket.automatic_classification_succeeded is False
            assert not session.scalars(select(Prediction)).all()
    finally:
        engine.dispose()
