import json

import pytest

from helpdesk.reply_provider import (
    ConversationTurn,
    GenerationParameters,
    HttpResponse,
    OpenAICompatibleReplyProvider,
    ProviderConfigurationError,
    ReplyGenerationRequest,
    ReplyProviderConfig,
)


class FakeTransport:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def post_json(self, endpoint, headers, payload, *, timeout, max_response_bytes):
        self.calls.append(
            {
                "endpoint": endpoint,
                "headers": headers,
                "payload": payload,
                "timeout": timeout,
                "max_response_bytes": max_response_bytes,
            }
        )
        if self.error is not None:
            raise self.error
        return self.response


def request(*, max_tokens=None) -> ReplyGenerationRequest:
    return ReplyGenerationRequest(
        trusted_instructions="Draft a concise, helpful reply.",
        customer_language="hi",
        language_form="hinglish",
        subject="Payment failed",
        conversation_history=(
            ConversationTurn("customer", "Mera payment fail ho gaya."),
            ConversationTurn("agent", "I am checking this for you."),
            ConversationTurn(
                "agent",
                "Internal escalation: do not disclose this.",
                message_type="internal_note",
                customer_visible=False,
            ),
        ),
        category="billing",
        urgency="normal",
        generation=GenerationParameters(max_tokens=max_tokens),
    )


def config(**overrides) -> ReplyProviderConfig:
    values = {
        "endpoint": "http://localhost:9000/v1/chat/completions",
        "model": "local-test-model",
        "timeout_seconds": 2.5,
        "max_response_bytes": 4096,
        "max_output_chars": 200,
        "max_tokens": 64,
    }
    values.update(overrides)
    return ReplyProviderConfig(**values)


def test_success_returns_draft_metadata_and_excludes_internal_notes() -> None:
    transport = FakeTransport(
        HttpResponse(
            200,
            json.dumps(
                {
                    "model": "served-model",
                    "choices": [
                        {
                            "message": {
                                "content": "Payment retry karne ki koshish karein."
                            }
                        }
                    ],
                },
                ensure_ascii=False,
            ).encode(),
        )
    )
    result = OpenAICompatibleReplyProvider(config(), transport=transport).generate(
        request(max_tokens=100)
    )

    assert result.draft_text == "Payment retry karne ki koshish karein."
    assert result.provider_id == "openai-compatible"
    assert result.model_id == "local-test-model"
    assert result.latency_ms >= 0
    assert result.failure is None
    sent = transport.calls[0]
    assert sent["payload"]["model"] == "local-test-model"
    assert sent["payload"]["max_tokens"] == 64
    assert sent["max_response_bytes"] == 4096
    serialized = json.dumps(sent["payload"], ensure_ascii=False)
    assert "Internal escalation" not in serialized
    assert "Mera payment fail ho gaya." in serialized


def test_length_finish_reason_is_rejected_and_usage_is_captured() -> None:
    usage = {"prompt_tokens": 18, "completion_tokens": 64, "total_tokens": 82}
    transport = FakeTransport(
        HttpResponse(
            200,
            json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"content": "Incomplete draft"},
                        }
                    ],
                    "usage": usage,
                }
            ).encode(),
        )
    )

    result = OpenAICompatibleReplyProvider(config(), transport=transport).generate(
        request()
    )

    assert result.draft_text is None
    assert result.failure is not None
    assert result.failure.code == "truncated_response"
    assert result.failure.retryable is False
    assert result.finish_reason == "length"
    assert result.token_usage == usage


def test_config_from_environment_requires_endpoint_and_model() -> None:
    with pytest.raises(ProviderConfigurationError) as error:
        ReplyProviderConfig.from_env({})

    assert error.value.code == "missing_configuration"
    assert "credential-value" not in str(error.value)


def test_config_reads_optional_credential_without_requiring_it() -> None:
    provider_config = ReplyProviderConfig.from_env(
        {
            "REPLY_PROVIDER_ENDPOINT": "http://localhost:9000/v1/chat/completions",
            "REPLY_PROVIDER_MODEL": "test-model",
            "REPLY_PROVIDER_API_KEY": "credential-value",
            "REPLY_PROVIDER_TIMEOUT_SECONDS": "3",
            "REPLY_PROVIDER_MAX_RESPONSE_BYTES": "2048",
            "REPLY_PROVIDER_MAX_OUTPUT_CHARS": "120",
            "REPLY_PROVIDER_MAX_TOKENS": "32",
        }
    )

    assert provider_config.api_key == "credential-value"
    assert provider_config.timeout_seconds == 3
    assert provider_config.max_response_bytes == 2048
    assert provider_config.max_output_chars == 120
    assert provider_config.max_tokens == 32


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"{not-json", "invalid_response"),
        (b'{"choices":[]}', "invalid_response"),
        (b'{"choices":[{"message":{"content":"   "}}]}', "empty_response"),
    ],
)
def test_invalid_or_empty_provider_response_is_controlled(body, code) -> None:
    transport = FakeTransport(HttpResponse(200, body))

    result = OpenAICompatibleReplyProvider(config(), transport=transport).generate(
        request()
    )

    assert result.draft_text is None
    assert result.failure is not None
    assert result.failure.code == code
    assert result.failure.retryable is False


def test_connection_failure_is_controlled_without_provider_details() -> None:
    credential = "credential-value"
    transport = FakeTransport(error=ConnectionError(credential))

    result = OpenAICompatibleReplyProvider(
        config(api_key=credential), transport=transport
    ).generate(request())

    assert result.draft_text is None
    assert result.failure is not None
    assert result.failure.code == "connection_failure"
    assert credential not in result.failure.message


def test_timeout_is_controlled_and_retryable() -> None:
    transport = FakeTransport(error=TimeoutError("timed out"))

    result = OpenAICompatibleReplyProvider(config(), transport=transport).generate(
        request()
    )

    assert result.failure is not None
    assert result.failure.code == "timeout"
    assert result.failure.retryable is True


@pytest.mark.parametrize("status", [400, 401, 429, 503])
def test_http_error_is_controlled_without_response_body(status) -> None:
    credential = "credential-value"
    transport = FakeTransport(
        HttpResponse(status, f"provider body {credential}".encode())
    )

    result = OpenAICompatibleReplyProvider(
        config(api_key=credential), transport=transport
    ).generate(request())

    assert result.draft_text is None
    assert result.failure is not None
    assert result.failure.code == "http_error"
    assert result.failure.status_code == status
    assert result.failure.retryable is (status in {429, 503})
    assert credential not in result.failure.message


def test_oversized_generated_text_fails_with_a_bounded_output_result() -> None:
    transport = FakeTransport(
        HttpResponse(
            200,
            json.dumps({"choices": [{"message": {"content": "x" * 21}}]}).encode(),
        )
    )

    result = OpenAICompatibleReplyProvider(
        config(max_output_chars=20), transport=transport
    ).generate(request())

    assert result.draft_text is None
    assert result.failure is not None
    assert result.failure.code == "output_too_large"


def test_oversized_http_body_is_rejected_before_json_parsing() -> None:
    transport = FakeTransport(HttpResponse(200, b"x" * 11))

    result = OpenAICompatibleReplyProvider(
        config(max_response_bytes=10), transport=transport
    ).generate(request())

    assert result.failure is not None
    assert result.failure.code == "response_too_large"
