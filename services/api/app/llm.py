"""Answer generation. Two interchangeable providers: local Ollama (default) and the Claude API.

Embeddings always stay on Ollama (see retrieval.py): Claude has no embeddings endpoint, and
keeping one embedding space means switching the answering model never requires re-indexing.
"""
import os
import time

import httpx
from opentelemetry.trace import Status, StatusCode

from . import telemetry

PROVIDERS = ("ollama", "claude")

SYSTEM = (
    "You answer questions using ONLY the provided context. "
    "If the context does not contain enough information, reply that you don't know "
    "based on the provided documents. Do not use outside knowledge."
)


class ProviderUnavailable(Exception):
    """The requested provider is unknown or not configured (e.g. Claude without an API key)."""


class LLMError(Exception):
    """The provider was reachable/configured but the call failed. `status` is the HTTP code to surface."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def available_providers() -> list[str]:
    out = ["ollama"]
    if os.environ.get("ANTHROPIC_API_KEY"):
        out.append("claude")
    return out


def default_provider() -> str:
    p = os.environ.get("LLM_PROVIDER", "ollama").strip().lower() or "ollama"
    return p if p in PROVIDERS else "ollama"


def resolve_provider(requested: str | None) -> str:
    provider = requested or default_provider()
    if provider not in PROVIDERS:
        raise ProviderUnavailable(f"unknown provider {provider!r}; choose one of {list(PROVIDERS)}")
    if provider not in available_providers():
        raise ProviderUnavailable(
            "provider 'claude' is not configured: set ANTHROPIC_API_KEY to enable it")
    return provider


def build_messages(question: str, chunks: list[dict]) -> list[dict]:
    ctx = "\n\n".join(
        f"[{i}] (source: {c['doc_key']}, chunk {c['chunk_idx']}"
        + (f", page {c['page']}" if c.get("page") is not None else "")
        + f")\n{c['content']}"
        for i, c in enumerate(chunks, 1)
    )
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Context:\n{ctx}\n\nQuestion: {question}"},
    ]


def chat(messages: list[dict], provider: str | None = None) -> str:
    provider = resolve_provider(provider)
    return _chat_claude(messages) if provider == "claude" else _chat_ollama(messages)


def _observed(provider: str, model: str, call):
    """Run `call() -> (result, input_tokens, output_tokens)` inside an `llm.chat` span, recording metrics."""
    start = time.perf_counter()
    with telemetry.tracer().start_as_current_span("llm.chat") as span:
        span.set_attribute("gen_ai.system", "anthropic" if provider == "claude" else "ollama")
        span.set_attribute("gen_ai.request.model", model)
        span.set_attribute("gen_ai.operation.name", "chat")
        try:
            result, tin, tout = call()
        except Exception as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            telemetry.record_llm(provider, model, "chat", "error", time.perf_counter() - start)
            raise
        span.set_attribute("gen_ai.usage.input_tokens", tin)
        span.set_attribute("gen_ai.usage.output_tokens", tout)
        telemetry.record_llm(provider, model, "chat", "ok", time.perf_counter() - start, tin, tout)
        return result


def _chat_ollama(messages: list[dict]) -> str:
    model = os.environ.get("LLM_MODEL", "llama3.2")

    def call():
        r = httpx.post(
            f"{os.environ.get('OLLAMA_URL', 'http://ollama:11434')}/api/chat",
            json={"model": model, "messages": messages, "stream": False},
            timeout=300,
        )
        r.raise_for_status()
        body = r.json()
        tin, tout = telemetry.ollama_tokens(body)
        return body["message"]["content"], tin, tout

    return _observed("ollama", model, call)


def _chat_claude(messages: list[dict]) -> str:
    model = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
    return _observed("claude", model, lambda: _claude_call(messages, model))


def _claude_call(messages: list[dict], model: str):
    import anthropic

    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    convo = [m for m in messages if m["role"] != "system"]
    client = anthropic.Anthropic(timeout=120, max_retries=2)  # key from ANTHROPIC_API_KEY
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=4096,
            system=system,
            messages=convo,
        )
    except anthropic.AuthenticationError as e:
        raise LLMError("Claude API rejected the API key (401); check ANTHROPIC_API_KEY") from e
    except anthropic.PermissionDeniedError as e:
        raise LLMError(f"Claude API denied the request (403): {e.message}") from e
    except anthropic.NotFoundError as e:
        raise LLMError(f"Claude model not found or not available to this key: {e.message}") from e
    except anthropic.RateLimitError as e:
        raise LLMError("Claude API rate limit hit (429); retry shortly", status=429) from e
    except anthropic.APIConnectionError as e:
        raise LLMError(f"could not reach the Claude API: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"Claude API error ({e.status_code}): {e.message}") from e
    if resp.stop_reason == "refusal":
        text = "The model declined to answer this request."
    else:
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
    tin, tout = telemetry.claude_tokens(getattr(resp, "usage", None))
    return text, tin, tout
