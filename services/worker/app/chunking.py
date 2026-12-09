"""Split page-tagged text into overlapping character chunks."""


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    if size <= 0:
        raise ValueError("size must be positive")
    if overlap < 0 or overlap >= size:
        raise ValueError("overlap must be in [0, size)")
    text = text.strip()
    if not text:
        return []
    step = size - overlap
    chunks = []
    for start in range(0, len(text), step):
        piece = text[start:start + size].strip()
        if piece:
            chunks.append(piece)
        if start + size >= len(text):
            break
    return chunks


def chunk_pages(pages: list[tuple[int | None, str]], size: int, overlap: int) -> list[tuple[str, int | None]]:
    """pages: [(page_number, text)] -> [(chunk, page_number)] (chunks never span pages)."""
    out = []
    for page, text in pages:
        for c in chunk_text(text, size, overlap):
            out.append((c, page))
    return out
