import numpy as np
import psycopg
from pgvector.psycopg import register_vector


def connect(url: str) -> psycopg.Connection:
    conn = psycopg.connect(url)
    register_vector(conn)
    return conn


def is_ready(conn, doc_key: str, etag: str) -> bool:
    row = conn.execute("SELECT 1 FROM documents WHERE doc_key=%s AND etag=%s AND status='ready'",
                       (doc_key, etag)).fetchone()
    conn.commit()
    return row is not None


def set_processing(conn, doc_key: str, etag: str) -> None:
    conn.execute(
        """INSERT INTO documents (doc_key, etag, status, chunk_count, updated_at)
           VALUES (%s, %s, 'processing', 0, now())
           ON CONFLICT (doc_key) DO UPDATE
           SET etag=EXCLUDED.etag, status='processing', updated_at=now()""",
        (doc_key, etag))
    conn.commit()


def set_failed(conn, doc_key: str, etag: str) -> None:
    conn.rollback()
    conn.execute(
        """INSERT INTO documents (doc_key, etag, status, updated_at) VALUES (%s, %s, 'failed', now())
           ON CONFLICT (doc_key) DO UPDATE SET etag=EXCLUDED.etag, status='failed', updated_at=now()""",
        (doc_key, etag))
    conn.commit()


def replace_chunks(conn, doc_key: str, chunks: list[tuple[str, int | None]], embeddings) -> None:
    """Delete old chunks, insert new ones and mark ready, all in one transaction."""
    with conn.transaction():
        conn.execute("DELETE FROM chunks WHERE doc_key=%s", (doc_key,))
        for idx, ((content, page), emb) in enumerate(zip(chunks, embeddings)):
            conn.execute(
                "INSERT INTO chunks (doc_key, chunk_idx, content, embedding, page) VALUES (%s,%s,%s,%s,%s)",
                (doc_key, idx, content, np.array(emb, dtype=np.float32), page))
        conn.execute("UPDATE documents SET status='ready', chunk_count=%s, updated_at=now() WHERE doc_key=%s",
                     (len(chunks), doc_key))
