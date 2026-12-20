"""Offline Knowledge Library with incremental sync, FTS5 + embedding hybrid search,
and untrusted-data isolation.

Supports offline Wikipedia exports, technical documentation, cybersecurity resources,
reference manuals, and user documents stored under portable `knowledge_dir` without
requiring internet connectivity during normal operation.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

from . import documents, secure

COLLECTIONS = (
    "wikipedia",
    "technical_docs",
    "cybersecurity",
    "reference_manuals",
    "user_documents",
)
_SUPPORTED_EXTS = {".txt", ".md", ".rst", ".json", ".csv", ".py", ".pdf", ".docx"}
_CHUNK_CHARS = 1200
_CHUNK_OVERLAP = 150


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _chunk_text(text: str, size: int = _CHUNK_CHARS, overlap: int = _CHUNK_OVERLAP) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chunks = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + size)
        chunks.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = max(start + 1, end - overlap)
    return [c for c in chunks if c]


def _extract_file_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return documents._read_pdf(path, max_pages=40)
    if ext == ".docx":
        return documents._read_docx(path)
    return path.read_text(encoding="utf-8", errors="replace")[:200_000]


class OfflineKnowledgeLibrary:
    """SQLite FTS5 + local-embedding knowledge base for offline collections."""

    def __init__(self, db_path: str | Path, embed: Callable[[str], list[float] | None] | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embed = embed
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge_files (
                path TEXT PRIMARY KEY,
                collection TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                mtime REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_chunks (
                id INTEGER PRIMARY KEY,
                file_path TEXT NOT NULL,
                collection TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                embedding TEXT
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                content, title, collection UNINDEXED, content='knowledge_chunks', content_rowid='id'
            );
            """
        )
        self.db.commit()

    def close(self) -> None:
        with self._lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    def sync_directory(self, root_dir: str | Path, collection: str = "user_documents") -> dict:
        """Incrementally index new/changed files and prune deleted files offline."""
        if collection not in COLLECTIONS:
            raise ValueError(f"Unknown knowledge collection '{collection}'.")
        root = Path(root_dir)
        if not root.is_dir():
            return {"collection": collection, "indexed": 0, "skipped": 0, "removed": 0}

        disk_files: dict[str, Path] = {}
        for p in root.rglob("*"):
            if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTS:
                disk_files[str(p.resolve())] = p

        with self._lock:
            existing = {
                r[0]: (r[1], r[2])
                for r in self.db.execute(
                    "SELECT path, sha256, mtime FROM knowledge_files WHERE collection=?",
                    (collection,),
                ).fetchall()
            }

        removed = 0
        for old_path in list(existing):
            if old_path not in disk_files:
                self._delete_file(old_path)
                removed += 1

        indexed = 0
        skipped = 0
        for fpath, p in disk_files.items():
            stat = p.stat()
            prev = existing.get(fpath)
            if prev and abs(prev[1] - stat.st_mtime) < 1e-6:
                skipped += 1
                continue
            raw_bytes = p.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            if prev and prev[0] == digest:
                with self._lock, self.db:
                    self.db.execute("UPDATE knowledge_files SET mtime=? WHERE path=?", (stat.st_mtime, fpath))
                skipped += 1
                continue
            text = _extract_file_text(p)
            chunks = _chunk_text(text)
            self._delete_file(fpath)
            with self._lock, self.db:
                self.db.execute(
                    "INSERT INTO knowledge_files(path, collection, sha256, mtime, updated_at) VALUES (?,?,?,?,?)",
                    (fpath, collection, digest, stat.st_mtime, time.time()),
                )
                for idx, chunk in enumerate(chunks):
                    vec = self.embed(chunk) if self.embed else None
                    cur = self.db.execute(
                        "INSERT INTO knowledge_chunks(file_path, collection, chunk_index, title, content, embedding) VALUES (?,?,?,?,?,?)",
                        (fpath, collection, idx, p.name, chunk, json.dumps(vec) if vec else None),
                    )
                    self.db.execute(
                        "INSERT INTO knowledge_fts(rowid, content, title, collection) VALUES (?,?,?,?)",
                        (cur.lastrowid, chunk, p.name, collection),
                    )
            indexed += 1

        return {"collection": collection, "indexed": indexed, "skipped": skipped, "removed": removed}

    def _delete_file(self, fpath: str) -> None:
        with self._lock, self.db:
            rows = self.db.execute("SELECT id FROM knowledge_chunks WHERE file_path=?", (fpath,)).fetchall()
            for (cid,) in rows:
                self.db.execute("DELETE FROM knowledge_fts WHERE rowid=?", (cid,))
            self.db.execute("DELETE FROM knowledge_chunks WHERE file_path=?", (fpath,))
            self.db.execute("DELETE FROM knowledge_files WHERE path=?", (fpath,))

    def search(self, query: str, *, collection: str = "", k: int = 5, fenced: bool = True) -> list[dict]:
        """Hybrid FTS5 + local embedding search with untrusted-data isolation."""
        tokens = re.findall(r"[A-Za-z0-9_]+", query or "")
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
        with self._lock:
            if collection:
                fts_rows = self.db.execute(
                    """SELECT c.id, c.file_path, c.collection, c.title, c.content, c.embedding, bm25(knowledge_fts) AS rank
                       FROM knowledge_fts f JOIN knowledge_chunks c ON f.rowid = c.id
                       WHERE knowledge_fts MATCH ? AND c.collection=?
                       ORDER BY rank LIMIT ?""",
                    (fts_query, collection, max(k * 4, 20)),
                ).fetchall()
            else:
                fts_rows = self.db.execute(
                    """SELECT c.id, c.file_path, c.collection, c.title, c.content, c.embedding, bm25(knowledge_fts) AS rank
                       FROM knowledge_fts f JOIN knowledge_chunks c ON f.rowid = c.id
                       WHERE knowledge_fts MATCH ?
                       ORDER BY rank LIMIT ?""",
                    (fts_query, max(k * 4, 20)),
                ).fetchall()

        qvec = self.embed(query) if self.embed else None
        results = []
        for cid, fpath, coll, title, content, emb, bm25_rank in fts_rows:
            if secure.looks_like_injection(content):
                secure.audit("knowledge_injection_filtered", {"file": Path(fpath).name, "collection": coll})
                continue
            kw_score = 1.0 / (1.0 + max(0.0, float(bm25_rank or 0.0)))
            vec_score = _cosine(qvec, json.loads(emb)) if (qvec and emb) else 0.0
            score = round(kw_score * 0.5 + vec_score * 0.5, 4) if qvec else round(kw_score, 4)
            results.append({
                "id": cid,
                "collection": coll,
                "title": title,
                "source": fpath,
                "score": score,
                "content": f"{secure.UNTRUSTED_NOTE}{content}{secure.UNTRUSTED_END}" if fenced else content,
            })
        results.sort(key=lambda r: -r["score"])
        return results[:k]

    def stats(self) -> dict:
        with self._lock:
            files = self.db.execute("SELECT collection, COUNT(*) FROM knowledge_files GROUP BY collection").fetchall()
            chunks = self.db.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
        return {"files_by_collection": dict(files), "total_chunks": chunks}
