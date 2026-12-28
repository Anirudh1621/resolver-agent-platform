"""The setup commands a new user runs first explain problems in one line instead of a traceback."""
import httpx
import pytest

from resolver import cli
from resolver.llm.base import LLMError, LLMNotConfigured


def _raise(exc):
    def f(*_a, **_k):
        raise exc
    return f


@pytest.mark.parametrize("exc, expected", [
    (LLMNotConfigured("Set GEMINI_API_KEY in .env"), "Not configured: Set GEMINI_API_KEY"),
    (LLMError("401 API key not valid"), "The provider rejected the request: 401 API key not valid"),
    (httpx.ConnectError("refused"), "Could not reach the provider (ConnectError: refused)"),
])
def test_check_explains_setup_problems_without_a_traceback(monkeypatch, capsys, exc, expected):
    monkeypatch.setattr("resolver.llm.get_llm", _raise(exc))
    with pytest.raises(SystemExit) as e:
        cli.check()
    assert str(e.value).startswith(expected)
    assert "key=" in capsys.readouterr().out  # the configuration line is still printed first


def test_models_explains_an_http_error(monkeypatch):
    req = httpx.Request("GET", "https://example.invalid/v1/models")
    err = httpx.HTTPStatusError("forbidden", request=req, response=httpx.Response(403, request=req))
    monkeypatch.setattr("resolver.llm.openai_compat.OpenAICompatClient.shared", _raise(err))
    with pytest.raises(SystemExit) as e:
        cli.models()
    assert "HTTP 403" in str(e.value)
