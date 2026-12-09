import io

import pytest
from pypdf import PdfWriter

from app.chunking import chunk_pages, chunk_text
from app.parsing import extract_pages


def test_chunk_overlap_and_coverage():
    text = "abcdefghij" * 10
    cs = chunk_text(text, 30, 10)
    assert all(len(c) <= 30 for c in cs)
    assert cs[0][-10:] == cs[1][:10]
    assert cs[-1].endswith(text[-5:])


def test_chunk_short_and_empty():
    assert chunk_text("hello", 800, 100) == ["hello"]
    assert chunk_text("   ", 800, 100) == []


def test_chunk_bad_params():
    with pytest.raises(ValueError):
        chunk_text("x", 10, 10)


def test_chunk_pages_tracks_page():
    out = chunk_pages([(1, "a" * 50), (2, "b" * 10)], 30, 5)
    assert {p for _, p in out} == {1, 2}
    assert all(c.startswith("b") for c, p in out if p == 2)


def test_parse_text():
    assert extract_pages("a/b.md", b"hi") == [(None, "hi")]


def test_parse_pdf_pages():
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.add_blank_page(100, 100)
    buf = io.BytesIO()
    w.write(buf)
    pages = extract_pages("x.pdf", buf.getvalue())
    assert [p for p, _ in pages] == [1, 2]


def test_parse_unsupported():
    with pytest.raises(ValueError):
        extract_pages("x.exe", b"")
