"""Cloud transport, quota failures and CLI selection without network access."""

import json
from contextlib import nullcontext
from io import BytesIO, StringIO
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from ai_demo import build_parser, make_client
from autonomous_controller.agent_interface import AgentInterface
from autonomous_controller.gemini_client import DEFAULT_MODEL, GeminiClient


def test_gemini_actions_usage_and_pacing(monkeypatch):
    data = {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"text": "private reasoning", "thought": True},
                        {"text": '{"action":"fight","move_index":0}'},
                    ]
                },
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 10,
            "thoughtsTokenCount": 20,
        },
        "modelVersion": "fixed-model-version",
    }
    transport = Mock(side_effect=lambda *a, **kw: nullcontext(StringIO(json.dumps(data))))
    monkeypatch.setattr("autonomous_controller.gemini_client.urlopen", transport)
    monkeypatch.setattr("autonomous_controller.gemini_client.time.monotonic", lambda: 100)
    sleep = Mock()
    monkeypatch.setattr("autonomous_controller.gemini_client.time.sleep", sleep)
    client = GeminiClient(api_key="test-secret", interval=5)
    schema = AgentInterface.action_schema()
    original = json.dumps(schema)
    messages = [
        {"role": "system", "content": "Choose an action"},
        {"role": "user", "content": "Game state"},
    ]
    for _ in range(2):
        result = client.request(messages, schema)
    assert json.loads(result["message"]["content"]) == {"action": "fight", "move_index": 0}
    assert result["prompt_eval_count"] == 100 and result["eval_count"] == 30
    assert result["model"] == "fixed-model-version"
    sleep.assert_called_once_with(5)
    request = transport.call_args.args[0]
    assert request.full_url.endswith(f"/{DEFAULT_MODEL}:generateContent")
    assert "test-secret" not in request.full_url
    assert request.get_header("X-goog-api-key") == "test-secret"
    payload = json.loads(request.data)
    assert "test-secret" not in json.dumps(payload)
    assert payload["systemInstruction"]["parts"] == [{"text": "Choose an action"}]
    variants = payload["generationConfig"]["responseJsonSchema"]["anyOf"]
    assert variants[0]["properties"]["action"]["enum"] == ["navigate"]
    assert json.dumps(schema) == original
    assert transport.call_count == 2  # No hidden retry.


def test_gemini_errors_stop_without_retry_or_secret_leak(monkeypatch, subtests):
    for failure in (
        HTTPError("https://example.invalid", 429, "test-secret", {}, BytesIO(b"test-secret")),
        HTTPError("https://example.invalid", 400, "test-secret", {}, BytesIO(b"test-secret")),
        URLError("test-secret"),
    ):
        with subtests.test(error=type(failure).__name__, code=getattr(failure, "code", None)):
            transport = Mock(side_effect=failure)
            monkeypatch.setattr("autonomous_controller.gemini_client.urlopen", transport)
            with pytest.raises(OSError) as caught:
                GeminiClient(api_key="test-secret").request([], {})
            assert "test-secret" not in str(caught.value)
            assert transport.call_count == 1
    for data in (
        {},
        {"candidates": [{"finishReason": "MAX_TOKENS"}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]},
    ):
        with subtests.test(response=data):
            monkeypatch.setattr(
                "autonomous_controller.gemini_client.urlopen",
                lambda *a, **kw: nullcontext(StringIO(json.dumps(data))),
            )
            with pytest.raises(ValueError):
                GeminiClient(api_key="test-secret").request([], {})


def test_provider_configuration(monkeypatch):
    parser = build_parser()
    assert make_client(parser.parse_args([])).model == "gemma3:4b"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        make_client(parser.parse_args(["--provider", "gemini"]))
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret")
    client = make_client(parser.parse_args(["--provider", "gemini"]))
    assert client.model == DEFAULT_MODEL and client.interval == 5
    with pytest.raises(ValueError, match="Ollama-only"):
        make_client(parser.parse_args(["--provider", "gemini", "--url", "https://example.org"]))
    with pytest.raises(ValueError, match="model ID"):
        GeminiClient("../unexpected?key=x", api_key="test-secret")
