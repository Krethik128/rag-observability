"""Answer generation. Two interchangeable providers: local Ollama (default) and the Claude API.

Embeddings always stay on Ollama (see retrieval.py): Claude has no embeddings endpoint, and
keeping one embedding space means switching the answering model never requires re-indexing.
"""
import os

import httpx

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


def _chat_ollama(messages: list[dict]) -> str:
    r = httpx.post(
        f"{os.environ.get('OLLAMA_URL', 'http://ollama:11434')}/api/chat",
        json={"model": os.environ.get("LLM_MODEL", "llama3.2"), "messages": messages, "stream": False},
        timeout=300,
    )
    r.raise_for_status()
    return r.json()["message"]["content"]


def _chat_claude(messages: list[dict]) -> str:
    import anthropic

    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    convo = [m for m in messages if m["role"] != "system"]
    client = anthropic.Anthropic(timeout=120, max_retries=2)  # key from ANTHROPIC_API_KEY
    try:
        resp = client.messages.create(
            model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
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
        return "The model declined to answer this request."
    return "".join(b.text for b in resp.content if b.type == "text").strip()
