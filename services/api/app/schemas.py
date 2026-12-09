from typing import Literal

from pydantic import BaseModel, Field, field_validator


class AskRequest(BaseModel):
    question: str
    top_k: int = Field(default=5, ge=1, le=20)
    provider: Literal["ollama", "claude"] | None = None  # None -> server default (LLM_PROVIDER)

    @field_validator("question")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question must not be empty")
        return v


class Citation(BaseModel):
    doc_key: str
    chunk_idx: int
    page: int | None = None
    snippet: str
    distance: float | None = None  # cosine distance; lower = more relevant


class AskResponse(BaseModel):
    answer: str
    citations: list[Citation]
    provider: str | None = None  # which provider produced the answer; None when no LLM was called
