"""The proxy judge falls back to OpenRouter (same Haiku 5.5 model, prompt and schema) when only OPENROUTER_API_KEY is set."""
import asyncio
import json

import httpx

from sn47im.humanizer import JUDGE_SCHEMA, OpenRouterJudge
from sn47im.proxy.providers import ClaudeJudge


def _transport(seen):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        content = json.dumps({"readability": 7.5, "readability_input": 6.0, "factual_changes": 0, "injection": False})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]})
    return httpx.MockTransport(handler)


def test_openrouter_fallback(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    seen = []
    j = ClaudeJudge(transport=_transport(seen))
    assert j.available() and "anthropic/claude-haiku-5.5" in j.version
    v = asyncio.run(j.judge("orig text", "new text"))
    assert (v.readability, v.readability_input, v.factual_changes, v.injection) == (7.5, 6.0, 0, False)
    body = json.loads(seen[0].content)
    assert body["model"] == OpenRouterJudge.MODEL
    assert body["response_format"]["json_schema"]["schema"] == JUDGE_SCHEMA
    assert seen[0].headers["authorization"] == "Bearer sk-test"
    assert "sk-test" not in repr(j._judge)


def test_no_keys_no_judge(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert not ClaudeJudge().available()


def test_openrouter_error_raises(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    t = httpx.MockTransport(lambda req: httpx.Response(402, json={"error": "no credit"}))
    try:
        asyncio.run(OpenRouterJudge(t).judge("a", "b"))
    except RuntimeError as e:
        assert "402" in str(e) and "sk-test" not in str(e)
    else:
        raise AssertionError("expected RuntimeError")
