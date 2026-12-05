from helpdesk.evaluation_records import DurableEvaluationStore, EvaluationRecord


def record(
    status: str,
    *,
    attempt: int = 1,
    failure: dict[str, object] | None = None,
) -> EvaluationRecord:
    return EvaluationRecord(
        case_id="case-1",
        phase="initial",
        arm="semantic",
        status=status,
        observed_at="2026-12-02T00:00:00+00:00",
        attempt=attempt,
        failure=failure,
    )


def test_store_preserves_interruption_and_resumes_without_duplicate_terminal(tmp_path):
    store = DurableEvaluationStore(tmp_path / "evaluation-records.jsonl")
    assert store.append_if_incomplete(record("resource_gate_interruption"))
    assert store.append_if_incomplete(record("success", attempt=2))
    assert not store.append_if_incomplete(record("success", attempt=3))
    assert [row["status"] for row in store.records()] == [
        "resource_gate_interruption",
        "success",
    ]
    assert store.terminal(("case-1", "initial", "semantic"))["status"] == "success"


def test_store_rejects_unknown_status(tmp_path):
    try:
        EvaluationRecord(
            case_id="case-1",
            phase="initial",
            arm="semantic",
            status="unknown",
            observed_at="2026-12-02T00:00:00+00:00",
        )
    except ValueError as error:
        assert "unsupported evaluation status" in str(error)
    else:
        raise AssertionError("unknown status was accepted")


def test_retryable_provider_failure_is_resumable_without_erasing_record(tmp_path):
    store = DurableEvaluationStore(tmp_path / "evaluation-records.jsonl")
    failure = {
        "code": "connection_failure",
        "message": "provider unavailable",
        "retryable": True,
    }

    assert store.append_if_incomplete(record("provider_failure", failure=failure))
    assert store.terminal(("case-1", "initial", "semantic")) is None
    assert store.append_if_incomplete(record("success", attempt=2))
    assert [row["status"] for row in store.records()] == [
        "provider_failure",
        "success",
    ]


def test_timeout_is_resumable_without_erasing_record(tmp_path):
    store = DurableEvaluationStore(tmp_path / "evaluation-records.jsonl")

    assert store.append_if_incomplete(record("timeout", attempt=1))
    assert store.terminal(("case-1", "initial", "semantic")) is None
    assert store.append_if_incomplete(record("success", attempt=2))
    assert [row["status"] for row in store.records()] == ["timeout", "success"]
