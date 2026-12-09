import pytest
from fastapi.testclient import TestClient

from app import db, llm, main, retrieval, storage

client = TestClient(main.app)

CHUNKS = [
    {"doc_key": "a.pdf", "chunk_idx": 0, "content": "x" * 500, "page": 2},
    {"doc_key": "b.txt", "chunk_idx": 3, "content": "hello", "page": None},
]


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_upload(monkeypatch):
    seen = {}
    monkeypatch.setattr(storage, "upload", lambda k, f, ct=None: seen.update(key=k, data=f.read()))
    r = client.post("/documents", files={"file": ("../dir/r.txt", b"abc", "text/plain")})
    assert r.status_code == 200 and r.json() == {"doc_key": "r.txt"}
    assert seen == {"key": "r.txt", "data": b"abc"}


def test_list(monkeypatch):
    rows = [{"doc_key": "a", "status": "ready", "chunk_count": 3, "updated_at": "t"}]
    monkeypatch.setattr(db, "list_documents", lambda: rows)
    assert client.get("/documents").json() == rows


def test_ask(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve", lambda q, k: CHUNKS[:k])
    monkeypatch.setattr(llm, "chat", lambda m, p=None: "answer!")
    r = client.post("/ask", json={"question": "hi", "top_k": 2})
    body = r.json()
    assert r.status_code == 200 and body["answer"] == "answer!"
    assert body["citations"][0]["page"] == 2 and len(body["citations"][0]["snippet"]) == 300
    assert body["citations"][1]["page"] is None


def test_ask_no_chunks(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve", lambda q, k: [])
    r = client.post("/ask", json={"question": "hi"})
    assert r.json()["citations"] == [] and "don't know" in r.json()["answer"]


@pytest.mark.parametrize("body", [
    {"question": ""}, {"question": "   "}, {"question": "q", "top_k": 0}, {"question": "q", "top_k": 21}, {},
])
def test_ask_validation(body):
    assert client.post("/ask", json=body).status_code == 422


def test_prompt_is_grounded():
    msgs = llm.build_messages("Q?", CHUNKS)
    assert "ONLY" in msgs[0]["content"] and "don't know" in msgs[0]["content"]
    assert "a.pdf" in msgs[1]["content"] and "page 2" in msgs[1]["content"] and "Q?" in msgs[1]["content"]


def test_providers_endpoint(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert client.get("/providers").json() == {"default": "ollama", "available": ["ollama"]}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert client.get("/providers").json()["available"] == ["ollama", "claude"]


def test_claude_without_key_is_400(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieval, "retrieve", lambda q, k: CHUNKS)
    r = client.post("/ask", json={"question": "hi", "provider": "claude"})
    assert r.status_code == 400 and "ANTHROPIC_API_KEY" in r.json()["detail"]


def test_unknown_provider_is_422():
    assert client.post("/ask", json={"question": "hi", "provider": "gpt"}).status_code == 422


def test_default_provider_falls_back_to_ollama(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "nonsense")
    assert llm.default_provider() == "ollama"
