import os

import psycopg
from pgvector.psycopg import register_vector


def connect() -> psycopg.Connection:
    conn = psycopg.connect(os.environ["DATABASE_URL"])
    register_vector(conn)
    return conn


def list_documents() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT doc_key, status, chunk_count, updated_at FROM documents ORDER BY updated_at DESC"
        ).fetchall()
    return [
        {"doc_key": r[0], "status": r[1], "chunk_count": r[2], "updated_at": r[3].isoformat()}
        for r in rows
    ]
