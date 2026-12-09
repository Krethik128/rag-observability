"""Extract text from documents, keeping page numbers for PDFs."""
import io
import os


def extract_pages(key: str, data: bytes) -> list[tuple[int | None, str]]:
    ext = os.path.splitext(key)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        return [(i, p.extract_text() or "") for i, p in enumerate(reader.pages, start=1)]
    if ext in (".txt", ".md", ".markdown", ""):
        return [(None, data.decode("utf-8", errors="replace"))]
    raise ValueError(f"unsupported file type: {ext}")
