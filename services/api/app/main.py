import logging
import posixpath

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile

from . import db, llm, retrieval, storage, telemetry
from .schemas import AskRequest, AskResponse, Citation

telemetry.setup()  # before the app is created so FastAPI instrumentation applies

log = logging.getLogger("api")
app = FastAPI(title="Document Intelligence API")

NO_CONTEXT = "I don't know; no relevant documents were found."


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/documents")
def upload_document(file: UploadFile = File(...)):
    name = posixpath.basename((file.filename or "").replace("\\", "/")).strip()
    if not name:
        raise HTTPException(400, "file must have a filename")
    try:
        storage.upload(name, file.file, file.content_type)
    except Exception as e:
        log.exception("upload failed")
        raise HTTPException(502, f"storage error: {e}") from e
    return {"doc_key": name}


@app.get("/documents")
def list_documents():
    return db.list_documents()


@app.get("/providers")
def providers():
    return {"default": llm.default_provider(), "available": llm.available_providers()}


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest):
    try:
        provider = llm.resolve_provider(req.provider)  # fail fast, before any embedding work
        chunks = retrieval.retrieve(req.question, req.top_k)
        if not chunks:
            telemetry.I.abstentions.add(1)
            return AskResponse(answer=NO_CONTEXT, citations=[])
        answer = llm.chat(llm.build_messages(req.question, chunks), provider)
    except llm.ProviderUnavailable as e:
        raise HTTPException(400, str(e)) from e
    except llm.LLMError as e:
        raise HTTPException(e.status, str(e)) from e
    except httpx.HTTPError as e:
        raise HTTPException(502, f"ollama error: {e}") from e
    return AskResponse(
        answer=answer,
        provider=provider,
        citations=[
            Citation(doc_key=c["doc_key"], chunk_idx=c["chunk_idx"], page=c["page"],
                     snippet=c["content"][:300], distance=c.get("distance"))
            for c in chunks
        ],
    )
