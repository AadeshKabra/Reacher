import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Optional, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel

# Every LLM call in Reacher goes through llm_invoke(), which sends it to one of two providers:
#
#     LLM_PROVIDER=groq        (default; what a deployed server uses)  Groq's API, model GROQ_MODEL
#     LLM_PROVIDER=claude_cli  (local development, the eval judge)     the Claude Code CLI on your own
#                                                                       subscription, which can't serve other users
#
# Settings are read on every call, not at import, because app.py runs load_dotenv() after importing
# this module. See "Phase 1b" in README.md.

T = TypeVar("T", bound=BaseModel)

PROVIDERS = ("groq", "claude_cli")


def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


def current_provider() -> str:
    provider = _env("LLM_PROVIDER", "groq").lower()
    if provider not in PROVIDERS:
        raise LLMUnavailableError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}, not {provider!r}.")
    return provider


def _cli_model() -> str:
    return _env("CLAUDE_CODE_MODEL", "claude-sonnet-5-5")


def _use_cli_for_agent() -> bool:
    return _env("USE_CLI_FOR_AGENT", "true").lower() == "true"


def _groq_model() -> str:
    return _env("GROQ_MODEL", "openai/gpt-oss-120b")


class LLMUnavailableError(RuntimeError):
    """The LLM could not answer: not installed, timed out, usage limit, or an error reply.

    `limit_reached` is True when the provider says the usage limit was hit,
    so the API can tell the user to wait instead of retrying right away.
    """

    def __init__(self, message: str, limit_reached: bool = False):
        super().__init__(message)
        self.limit_reached = limit_reached


def _looks_like_limit(text: str) -> bool:
    text = (text or "").lower()
    return "limit" in text and ("usage" in text or "rate" in text or "reached" in text)


# ---------------------------------------------------------------------------
# Pydantic models for structured output
# ---------------------------------------------------------------------------

class PlanStep(BaseModel):
    url: str
    goal: str

class PlanResponse(BaseModel):
    steps: list[PlanStep]

class RoutedPlan(BaseModel):
    """Classification and source tasks from one LLM call. tasks is empty for GENERAL.

    tasks stays loose (plain dicts) on purpose: sources.parse_tasks validates each one,
    so a single bad task is dropped instead of failing the whole plan.
    """
    mode: Literal["PERSON", "COMPANY", "GENERAL"]
    tasks: list[dict] = []
    role: str = ""                  # PERSON only: the job the query asks for ("software engineer")
    role_terms: list[str] = []      # how pages write that job ("SWE", "backend engineer"); role.py checks leads

class Lead(BaseModel):
    name: str
    title: str
    company: str
    email: Optional[str] = None
    source_url: str
    relevance: str
    domain: Optional[str] = None   # company's own website domain, e.g. "nvidia.com"; used for its logo
    evidence: str = ""             # short quote copied from the source page; checked by verify.py

class SynthesisResponse(BaseModel):
    leads: list[Lead]
    suggestions: str = ""
    summary: str = ""


# ---------------------------------------------------------------------------
# Claude Code CLI helpers
# ---------------------------------------------------------------------------

def _claude_code_command() -> str:
    command = shutil.which("claude.exe") or shutil.which("claude.cmd") or shutil.which("claude")
    if command is None:
        raise LLMUnavailableError("Claude Code is not installed or not on PATH (the 'claude' command).")
    return command


def _with_schema(user: str, schema: type[BaseModel] | None) -> str:
    if schema is None:
        return user
    json_schema = json.dumps(schema.model_json_schema())
    return f"{user}\n\nReply with only a JSON object matching this schema, and no other text:\n{json_schema}"


def _parse_reply(text: str, schema: type[T] | None) -> T | str:
    """Strip a ```json fence if the model added one, then validate against the schema."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip() if "\n" in text else ""
    if schema is None:
        return text
    return schema.model_validate_json(text)


def _claude_code(system: str, user: str, schema: type[T] | None = None) -> T | str:
    prompt = _with_schema(user, schema)
    timeout = float(_env("CLAUDE_CODE_TIMEOUT", "180"))
    effort = _env("CLAUDE_CODE_EFFORT", "medium")

    with tempfile.TemporaryDirectory() as work:
        system_file = Path(work) / "system.txt"
        system_file.write_text(system, encoding="utf-8")
        cmd = [
            _claude_code_command(), "-p",
            "--model", _cli_model(),
            "--output-format", "json",
            "--system-prompt-file", str(system_file),
            "--tools", "",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if effort:
            cmd.extend(["--effort", effort])
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        try:
            result = subprocess.run(
                cmd, input=prompt, cwd=work, capture_output=True, text=True,
                encoding="utf-8", timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            raise LLMUnavailableError(
                f"Claude Code took longer than {timeout:g}s; "
                "raise CLAUDE_CODE_TIMEOUT."
            ) from None

    if result.returncode != 0 and not result.stdout.strip():
        err = result.stderr.strip()
        raise LLMUnavailableError(f"Claude Code failed: {err}", limit_reached=_looks_like_limit(err))

    try:
        reply = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise LLMUnavailableError("Claude Code returned output that is not JSON.") from None
    if reply.get("is_error"):
        detail = str(reply.get("result") or reply.get("subtype"))
        raise LLMUnavailableError(f"Claude Code failed: {detail}", limit_reached=_looks_like_limit(detail))

    return _parse_reply(reply["result"], schema)


# ---------------------------------------------------------------------------
# Groq (OpenAI-compatible API) — the default, and what a deployed server uses
# ---------------------------------------------------------------------------

def _groq_error(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:300]
    return str(exc)[:300]


class _GroqBadJSON(ValueError):
    """Groq's JSON mode refused the model's reply (400 "Failed to validate JSON")."""


async def _groq_once(system: str, prompt: str, json_mode: bool) -> str:
    import groq

    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        raise LLMUnavailableError("GROQ_API_KEY is not set. Add it to Backend/.env, or set LLM_PROVIDER=claude_cli.")
    model = _groq_model()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "max_completion_tokens": int(_env("GROQ_MAX_TOKENS", "8192")),
    }
    effort = _env("GROQ_REASONING_EFFORT", "medium")
    if effort and "gpt-oss" in model:          # only reasoning models take this
        kwargs["reasoning_effort"] = effort
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    # A client per call: the eval and tests run several event loops, and an async client
    # can't move between loops. Setup is small next to the call itself.
    # max_retries: the SDK retries 429s and 5xx itself, waiting as Groq's retry-after header says.
    client = groq.AsyncGroq(api_key=key, timeout=float(_env("GROQ_TIMEOUT", "90")), max_retries=2)
    started = time.monotonic()
    try:
        resp = await client.chat.completions.create(**kwargs)
    except groq.RateLimitError as exc:
        raise LLMUnavailableError(f"Groq rate limit reached: {_groq_error(exc)}", limit_reached=True) from None
    except groq.BadRequestError as exc:
        if json_mode and "validate json" in _groq_error(exc).lower():
            raise _GroqBadJSON(_groq_error(exc)) from None     # JSON mode rejected the reply: retryable
        raise LLMUnavailableError(f"Groq failed (400): {_groq_error(exc)}") from None
    except groq.APIStatusError as exc:
        if exc.status_code == 413:         # prompt bigger than the plan's tokens-per-minute cap
            raise LLMUnavailableError(f"Prompt too large for this Groq plan: {_groq_error(exc)}") from None
        raise LLMUnavailableError(f"Groq failed ({exc.status_code}): {_groq_error(exc)}") from None
    except groq.APIError as exc:           # timeouts, connection errors
        raise LLMUnavailableError(f"Groq could not be reached: {_groq_error(exc)}") from None
    finally:
        await client.close()

    usage = getattr(resp, "usage", None)
    if usage is not None:                  # per-call token use, to plan around the free tier's limits
        print(f"INFO: llm groq {model}: in {usage.prompt_tokens}, out {usage.completion_tokens} tokens, "
              f"{time.monotonic() - started:.1f}s")
    choice = resp.choices[0]
    if choice.finish_reason == "length":
        raise LLMUnavailableError("Groq's reply was cut off; raise GROQ_MAX_TOKENS.")
    return choice.message.content or ""


async def _groq(system: str, user: str, schema: type[T] | None = None) -> T | str:
    prompt = _with_schema(user, schema)
    try:
        text = await _groq_once(system, prompt, json_mode=schema is not None)
        return _parse_reply(text, schema)
    except ValueError as exc:              # bad JSON, wrong shape (pydantic's ValidationError is a
                                           # ValueError) or Groq's JSON mode refusing the reply
        if schema is None:
            raise
        # One retry: open models slip on long schemas more often than Claude does.
        retry = f"{prompt}\n\nYour previous reply did not match the schema ({str(exc)[:300]}). Reply again."
        try:
            text = await _groq_once(system, retry, json_mode=True)
            return _parse_reply(text, schema)
        except ValueError:
            raise LLMUnavailableError("Groq's reply did not match the expected format twice.") from None


async def llm_invoke(system: str, user: str, schema: type[T] | None = None,
                     provider: str | None = None) -> T | str:
    """One LLM call, sent to LLM_PROVIDER (see the top of this file). `provider` overrides it:
    the eval judge passes "claude_cli" so scores stay comparable whatever the pipeline runs on."""
    if (provider or current_provider()) == "claude_cli":
        return await asyncio.to_thread(_claude_code, system, user, schema)
    return await _groq(system, user, schema)


# ---------------------------------------------------------------------------
# ChatClaudeCode — LangChain BaseChatModel backed by the CLI
# ---------------------------------------------------------------------------

TOOL_CALL_INSTRUCTIONS = """When you want to use a tool, respond with ONLY a JSON object in this exact format:
{"content": "your brief reasoning", "tool_calls": [{"name": "tool_name", "args": {"arg1": "value1"}}]}

When you do NOT need a tool, respond with plain text (no JSON wrapper)."""


class ChatClaudeCode(BaseChatModel):
    model: str = "claude-code"
    temperature: float = 0.4
    max_tokens: int = 4096

    @property
    def _llm_type(self) -> str:
        return "claude-code-cli"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        tools = kwargs.get("tools", [])
        tool_choice = kwargs.get("tool_choice")

        system_parts: list[str] = []
        conversation: list[BaseMessage] = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                system_parts.append(
                    msg.content if isinstance(msg.content, str) else str(msg.content)
                )
            else:
                conversation.append(msg)

        system_text = "\n\n".join(system_parts) if system_parts else ""

        if tools:
            tool_block = self._format_tools(tools, tool_choice)
            system_text = f"{system_text}\n\n{tool_block}" if system_text else tool_block

        user_text = self._format_conversation(conversation)

        raw = _claude_code(system_text, user_text)
        message = self._parse_response(raw, bool(tools))
        return ChatResult(generations=[ChatGeneration(message=message)])

    # ------------------------------------------------------------------
    # Tool formatting
    # ------------------------------------------------------------------

    @staticmethod
    def _format_tools(tools: list[dict], tool_choice: Any = None) -> str:
        lines = ["You have access to the following tools:\n"]
        for tool in tools:
            func = tool.get("function", tool)
            name = func.get("name", "unknown")
            desc = func.get("description", "")
            params = func.get("parameters", {})
            lines.append(f"### {name}")
            if desc:
                lines.append(desc)
            lines.append(f"Parameters: {json.dumps(params, indent=2)}")
            lines.append("")

        lines.append(TOOL_CALL_INSTRUCTIONS)

        if isinstance(tool_choice, dict):
            forced = tool_choice.get("function", {}).get("name", "")
            if forced:
                lines.append(f"\nYou MUST call the '{forced}' tool in your response.")
        elif tool_choice in ("required", "any"):
            lines.append("\nYou MUST call at least one tool in your response.")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Conversation serialization
    # ------------------------------------------------------------------

    @staticmethod
    def _format_conversation(messages: list[BaseMessage]) -> str:
        parts: list[str] = []
        for msg in messages:
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if isinstance(msg, HumanMessage):
                parts.append(f"Human: {content}")
            elif isinstance(msg, AIMessage):
                if msg.tool_calls:
                    tc_text = json.dumps(
                        [{"name": tc["name"], "args": tc["args"]} for tc in msg.tool_calls]
                    )
                    parts.append(f"Assistant: {content}\nTool calls: {tc_text}")
                else:
                    parts.append(f"Assistant: {content}")
            elif isinstance(msg, ToolMessage):
                tool_name = getattr(msg, "name", "tool")
                parts.append(f"Tool result ({tool_name}): {content}")
            else:
                parts.append(f"{msg.type}: {content}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_response(raw: str, has_tools: bool) -> AIMessage:
        if has_tools:
            try:
                data = json.loads(raw)
                if isinstance(data, dict) and "tool_calls" in data:
                    tool_calls = []
                    for tc in data["tool_calls"]:
                        tool_calls.append({
                            "name": tc["name"],
                            "args": tc.get("args", {}),
                            "id": f"call_{uuid.uuid4().hex[:12]}",
                        })
                    return AIMessage(
                        content=data.get("content", ""),
                        tool_calls=tool_calls,
                    )
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
        return AIMessage(content=raw)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_agent_llm(temperature: float = 0.4) -> BaseChatModel:
    """The chat model for the browser agent. Follows LLM_PROVIDER like everything else."""
    if current_provider() == "groq":
        from langchain_groq import ChatGroq
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            # app.py builds this at startup; a missing key should fail the agent's calls, not the server.
            print("WARNING: GROQ_API_KEY is not set; the browser agent's LLM calls will fail.")
        return ChatGroq(model=_groq_model(), temperature=temperature, max_tokens=4096, api_key=key or "missing")
    if _use_cli_for_agent():
        return ChatClaudeCode(temperature=temperature)
    from langchain_anthropic import ChatAnthropic
    return ChatAnthropic(
        model=_cli_model(),
        temperature=temperature,
        max_tokens=4096,
    )
