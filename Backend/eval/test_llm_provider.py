"""Tests for the LLM backend switch in llm_provider.py (LLM_PROVIDER=groq | claude_cli).
No network, no LLM: Groq's client and the Claude Code CLI call are replaced with fakes.
"""
import asyncio
import contextlib
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import groq
import httpx
from pydantic import BaseModel

import llm_provider
from llm_provider import LLMUnavailableError, llm_invoke, current_provider


class Pick(BaseModel):
    name: str
    score: int


@contextlib.contextmanager
def env(**values):
    """Set (or, with None, remove) env vars for the duration of a test."""
    old = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _reply(text, finish="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=text))])


@contextlib.contextmanager
def fake_groq(*outcomes):
    """Replace groq.AsyncGroq. Each call takes the next outcome: a reply text, or an exception to raise."""
    queue = list(outcomes)
    calls = []

    class FakeClient:
        def __init__(self, **kw):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            calls.append(kwargs)
            out = queue.pop(0)
            if isinstance(out, Exception):
                raise out
            return out if isinstance(out, SimpleNamespace) else _reply(out)

        async def close(self):
            pass

    original = groq.AsyncGroq
    groq.AsyncGroq = FakeClient
    try:
        yield calls
    finally:
        groq.AsyncGroq = original


def _status_error(cls, code, message):
    response = httpx.Response(code, request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"))
    return cls(message, response=response, body={"error": {"message": message}})


def test_provider_defaults_to_groq_and_accepts_claude_cli():
    with env(LLM_PROVIDER=None):
        assert current_provider() == "groq"
    with env(LLM_PROVIDER=" Claude_CLI "):
        assert current_provider() == "claude_cli"
    with env(LLM_PROVIDER="openai"):
        try:
            current_provider()
            assert False, "an unknown backend should be refused"
        except LLMUnavailableError as exc:
            assert "groq" in str(exc) and "claude_cli" in str(exc)


def test_claude_cli_provider_calls_claude_code():
    seen = []
    original = llm_provider._claude_code
    llm_provider._claude_code = lambda system, user, schema=None: seen.append((system, user, schema)) or "from cli"
    try:
        with env(LLM_PROVIDER="claude_cli"), fake_groq() as calls:
            assert asyncio.run(llm_invoke("sys", "hi")) == "from cli"
            assert calls == []                               # Groq is not touched
        assert seen == [("sys", "hi", None)]
    finally:
        llm_provider._claude_code = original


def test_groq_plain_text_and_settings():
    with env(LLM_PROVIDER=None, GROQ_API_KEY="k", GROQ_MODEL=None, GROQ_REASONING_EFFORT="low"), \
            fake_groq("  hello  ") as calls:
        assert asyncio.run(llm_invoke("sys", "hi")) == "hello"
    sent = calls[0]
    assert sent["model"] == "openai/gpt-oss-120b"
    assert sent["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert sent["reasoning_effort"] == "low"
    assert "response_format" not in sent                     # JSON mode only when a schema is asked for


def test_groq_schema_uses_json_mode_and_strips_fences():
    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq('```json\n{"name": "Ada", "score": 3}\n```') as calls:
        result = asyncio.run(llm_invoke("sys", "pick one", schema=Pick))
    assert result == Pick(name="Ada", score=3)
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert '"score"' in calls[0]["messages"][1]["content"]  # the schema goes into the prompt


def test_groq_retries_once_on_a_bad_shape_then_gives_up():
    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq('{"name": "Ada"}', '{"name": "Ada", "score": 1}') as calls:
        assert asyncio.run(llm_invoke("s", "u", schema=Pick)) == Pick(name="Ada", score=1)
    assert len(calls) == 2 and "did not match the schema" in calls[1]["messages"][1]["content"]

    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq("not json", "still not json"):
        try:
            asyncio.run(llm_invoke("s", "u", schema=Pick))
            assert False, "two bad replies should raise"
        except LLMUnavailableError as exc:
            assert "twice" in str(exc)


def test_groq_errors_become_llm_unavailable():
    cases = [
        (_status_error(groq.RateLimitError, 429, "Rate limit reached for requests per day"), True, "rate limit"),
        (_status_error(groq.APIStatusError, 413, "Request too large: tokens per minute"), False, "too large"),
        (_status_error(groq.InternalServerError, 500, "boom"), False, "500"),
        (_reply("partial", finish="length"), False, "GROQ_MAX_TOKENS"),
    ]
    for outcome, limit, words in cases:
        with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq(outcome):
            try:
                asyncio.run(llm_invoke("s", "u"))
                assert False, f"expected an error for {words}"
            except LLMUnavailableError as exc:
                assert exc.limit_reached is limit, words
                assert words.lower() in str(exc).lower(), (words, str(exc))


def test_groq_without_a_key_says_what_to_do():
    with env(LLM_PROVIDER="groq", GROQ_API_KEY=None), fake_groq() as calls:
        try:
            asyncio.run(llm_invoke("s", "u"))
            assert False
        except LLMUnavailableError as exc:
            assert "GROQ_API_KEY" in str(exc) and "LLM_PROVIDER=claude_cli" in str(exc)
    assert calls == []


def test_agent_llm_follows_the_provider():
    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k", GROQ_MODEL="openai/gpt-oss-20b"):
        llm = llm_provider.get_agent_llm()
        assert type(llm).__name__ == "ChatGroq" and llm.model_name == "openai/gpt-oss-20b"
    with env(LLM_PROVIDER="claude_cli", USE_CLI_FOR_AGENT="true"):
        assert type(llm_provider.get_agent_llm()).__name__ == "ChatClaudeCode"


def test_provider_argument_overrides_the_setting():
    """The eval judge passes provider="claude_cli" and must reach Claude even when the app runs on Groq."""
    seen = []
    original = llm_provider._claude_code
    llm_provider._claude_code = lambda system, user, schema=None: seen.append(user) or "judge"
    try:
        with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq() as calls:
            assert asyncio.run(llm_invoke("s", "score these", provider="claude_cli")) == "judge"
        assert seen == ["score these"] and calls == []
    finally:
        llm_provider._claude_code = original


def test_groq_json_mode_refusal_is_retried():
    """Groq answers 400 "Failed to validate JSON" when JSON mode rejects the reply; that gets the one retry."""
    bad = _status_error(groq.BadRequestError, 400, "Failed to validate JSON. Please adjust your prompt.")
    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq(bad, '{"name": "Ada", "score": 2}') as calls:
        assert asyncio.run(llm_invoke("s", "u", schema=Pick)) == Pick(name="Ada", score=2)
    assert len(calls) == 2

    other = _status_error(groq.BadRequestError, 400, "model not found")
    with env(LLM_PROVIDER="groq", GROQ_API_KEY="k"), fake_groq(other):
        try:
            asyncio.run(llm_invoke("s", "u", schema=Pick))
            assert False
        except LLMUnavailableError as exc:
            assert "400" in str(exc) and "model not found" in str(exc)
