"""Local scoped lexical search with optional local embedding reranking."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from . import documents, secure

COLLECTIONS = ("wikipedia", "technical_docs", "cybersecurity", "reference_manuals", "user_documents", "collective_memory")
_SUPPORTED_EXTS = {".txt", ".md", ".rst", ".json", ".csv", ".py", ".pdf", ".docx"}
_CHUNK_CHARS = 1200
_CHUNK_OVERLAP = 150
MAX_FILE = 16 * 1024 * 1024
MAX_SCAN = 128 * 1024 * 1024
MAX_FILES = 10000
MAX_INDEX_TEXT = 16 * 1024 * 1024


def _vector(v):
    return v if isinstance(v, list) and 0 < len(v) <= 8192 and all(
        type(x) in (float, int) and math.isfinite(x) for x in v) else None


def _cosine(a, b) -> float:
    a, b = _vector(a), _vector(b)
    if not a or not b or len(a) != len(b):
        return 0.0
    na, nb = math.hypot(*a), math.hypot(*b)
    return sum((x / na) * (y / nb) for x, y in zip(a, b)) if na and nb else 0.0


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


def _extract(raw, suffix):
    if suffix in (".pdf", ".docx"):
        # Parse an immutable, bounded local copy rather than reopening the input path.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ("document" + suffix)
            path.write_bytes(raw)
            text = documents._read_pdf(path, max_pages=40) if suffix == ".pdf" else documents._read_docx(path)
            return text[:200000]
    return raw.decode("utf-8", errors="replace")[:200000]


def _scope(value):
    if not isinstance(value, str) or len(value) > 60 or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid knowledge scope.")
    return value


def _read_bounded(path, root):
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("Knowledge source contains a symlink or path outside the selected root.")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            raise ValueError("Knowledge source is not a bounded ordinary file.")
        raw = stream.read(MAX_FILE + 1)
        after = os.fstat(stream.fileno())
        if len(raw) > MAX_FILE or (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Knowledge source changed during the scan.")
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("Knowledge source changed during the scan.")
    return raw, info.st_mtime


class OfflineKnowledgeLibrary:
    """SQLite FTS5 with an explicit collection and project namespace.

    Legacy index tables are retained but not queried; explicitly reindex the approved
    folders in the correct scopes. Original source documents are never changed.
    """

    def __init__(self, db_path: str | Path, embed: Callable[[str], list[float] | None] | None = None,
                 embedding_id: str = "unspecified-local"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embed = embed
        self.embedding_id = embedding_id if embed else ""
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS knowledge_files_v2 (
                scope TEXT NOT NULL, collection TEXT NOT NULL, path TEXT NOT NULL,
                sha256 TEXT NOT NULL, mtime REAL NOT NULL, updated_at REAL NOT NULL,
                embedding_id TEXT NOT NULL, PRIMARY KEY(scope, collection, path));
            CREATE TABLE IF NOT EXISTS knowledge_chunks_v2 (
                id INTEGER PRIMARY KEY, scope TEXT NOT NULL, collection TEXT NOT NULL,
                file_path TEXT NOT NULL, chunk_index INTEGER NOT NULL, title TEXT NOT NULL,
                content TEXT NOT NULL, embedding TEXT, embedding_id TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS knowledge_scope_v2 ON knowledge_chunks_v2(scope, collection, file_path);
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts_v2 USING fts5(content, title);
        """)
        self.db.commit()

    def close(self):
        with self._lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    def sync_directory(self, root_dir, collection="user_documents", *, scope=""):
        if collection not in COLLECTIONS:
            raise ValueError("Unknown knowledge collection.")
        scope = _scope(scope)
        root = Path(root_dir).expanduser()
        result = {"collection": collection, "scope": scope, "indexed": 0, "skipped": 0, "removed": 0}
        if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
            raise ValueError("Knowledge root must not be a symlink.")
        if not root.is_dir():
            return {**result, "unavailable": True}
        root = root.resolve()
        def walk_error(error):
            raise error
        with self._lock:
            existing = {r[0]: (r[1], r[2]) for r in self.db.execute(
                "SELECT path, sha256, embedding_id FROM knowledge_files_v2 WHERE scope=? AND collection=?",
                (scope, collection))}
            disk = set()
            staged = []
            scanned = 0
            staged_text = 0
            for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
                if any((Path(directory) / name).is_symlink() or getattr(Path(directory) / name, "is_junction", lambda: False)() for name in dirs):
                    raise ValueError("Symlinked knowledge folders are not indexed.")
                for name in sorted(files):
                    path = Path(directory) / name
                    if path.suffix.lower() not in _SUPPORTED_EXTS:
                        continue
                    raw, mtime = _read_bounded(path, root)
                    scanned += len(raw)
                    if scanned > MAX_SCAN or len(disk) >= MAX_FILES:
                        raise ValueError("Knowledge scan exceeded configured bounds; choose a smaller root.")
                    key = str(path)
                    disk.add(key)
                    digest = hashlib.sha256(raw).hexdigest()
                    if existing.get(key) == (digest, self.embedding_id):
                        result["skipped"] += 1
                        continue
                    chunks = _chunk_text(_extract(raw, path.suffix.lower()))
                    staged_text += sum(len(c.encode("utf-8")) for c in chunks)
                    if staged_text > MAX_INDEX_TEXT:
                        raise ValueError("Too much changed text for one atomic scan; select a smaller root.")
                    vectors = [_vector(self.embed(c)) if self.embed else None for c in chunks]
                    staged.append((key, digest, mtime, path.name, chunks, vectors))
            # One transaction: scan/read/embedding failure does not discard prior index.
            with self.db:
                for old in set(existing) - disk:
                    self._delete_file(old, scope, collection)
                    result["removed"] += 1
                for key, digest, mtime, title, chunks, vectors in staged:
                    self._delete_file(key, scope, collection)
                    self.db.execute("INSERT INTO knowledge_files_v2 VALUES (?,?,?,?,?,?,?)",
                                    (scope, collection, key, digest, mtime, time.time(), self.embedding_id))
                    for idx, (chunk, vec) in enumerate(zip(chunks, vectors)):
                        cur = self.db.execute(
                            "INSERT INTO knowledge_chunks_v2(scope,collection,file_path,chunk_index,title,content,embedding,embedding_id) VALUES (?,?,?,?,?,?,?,?)",
                            (scope, collection, key, idx, title, chunk, json.dumps(vec) if vec else None, self.embedding_id))
                        self.db.execute("INSERT INTO knowledge_fts_v2(rowid,content,title) VALUES (?,?,?)",
                                        (cur.lastrowid, chunk, title))
                    result["indexed"] += 1
        return result

    def _delete_file(self, path, scope, collection):
        keys = (scope, collection, path)
        rows = self.db.execute("SELECT id FROM knowledge_chunks_v2 WHERE scope=? AND collection=? AND file_path=?", keys)
        for (cid,) in rows.fetchall():
            self.db.execute("DELETE FROM knowledge_fts_v2 WHERE rowid=?", (cid,))
        self.db.execute("DELETE FROM knowledge_chunks_v2 WHERE scope=? AND collection=? AND file_path=?", keys)
        self.db.execute("DELETE FROM knowledge_files_v2 WHERE scope=? AND collection=? AND path=?", keys)

    def _check_collective_ready(self, collection, scope):
        if collection != "collective_memory":
            return
        if not scope.strip():
            raise ValueError("Collective memory requires a named project scope.")
        parent = self.db_path.parent / "collective-memory"
        root = parent / hashlib.sha256(scope.encode("utf-8")).hexdigest()
        if (parent.is_symlink() or root.is_symlink() or not root.is_dir() or
                getattr(parent, "is_junction", lambda: False)() or
                getattr(root, "is_junction", lambda: False)() or
                any((root / marker).exists() or (root / marker).is_symlink()
                    for marker in (".stale", ".mutation.lock"))):
            raise ValueError("Collective memory index is unavailable or stale; review and reindex.")

    def search(self, query, *, collection="user_documents", scope="", k=5, fenced=True):
        if collection not in COLLECTIONS:
            raise ValueError("Select an explicit knowledge collection.")
        scope = _scope(scope)
        self._check_collective_ready(collection, scope)
        k = max(1, min(int(k), 20))
        tokens = re.findall(r"[A-Za-z0-9_]+", query or "")
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
        with self._lock:
            rows = self.db.execute("""
                SELECT c.id,c.file_path,c.title,c.content,c.embedding,c.embedding_id,f.sha256,f.updated_at
                FROM knowledge_fts_v2 JOIN knowledge_chunks_v2 c ON knowledge_fts_v2.rowid=c.id
                JOIN knowledge_files_v2 f ON f.scope=c.scope AND f.collection=c.collection AND f.path=c.file_path
                WHERE knowledge_fts_v2 MATCH ? AND c.scope=? AND c.collection=?
                ORDER BY bm25(knowledge_fts_v2), c.id LIMIT ?
                """, (fts_query, scope, collection, max(k * 4, 20))).fetchall()
        qvec = _vector(self.embed(query)) if self.embed else None
        results = []
        for index, (cid, path, title, content, emb, embed_id, digest, indexed_at) in enumerate(rows):
            if secure.looks_like_injection(content):
                # Do not include private filename or retrieved text in shared audit logs.
                secure.audit("knowledge_injection_filtered", {"collection": collection})
                continue
            keyword_score = 1 / (index + 1)
            try:
                vec = _vector(json.loads(emb)) if emb and embed_id == self.embedding_id else None
            except (TypeError, ValueError):
                vec = None
            score = (keyword_score + _cosine(qvec, vec)) / 2 if qvec and vec and len(qvec) == len(vec) else keyword_score
            results.append({"id": cid, "collection": collection, "scope": scope, "title": title,
                            "source": path, "sha256": digest, "indexed_at": indexed_at,
                            "score": round(score, 4),
                            "content": f"{secure.UNTRUSTED_NOTE}{content}{secure.UNTRUSTED_END}" if fenced else content})
        results.sort(key=lambda r: (-r["score"], r["id"]))
        self._check_collective_ready(collection, scope)
        return results[:k]

    def stats(self, *, scope=""):
        scope = _scope(scope)
        with self._lock:
            files = self.db.execute("SELECT collection, COUNT(*) FROM knowledge_files_v2 WHERE scope=? GROUP BY collection", (scope,)).fetchall()
            chunks = self.db.execute("SELECT COUNT(*) FROM knowledge_chunks_v2 WHERE scope=?", (scope,)).fetchone()[0]
        return {"files_by_collection": dict(files), "total_chunks": chunks}


def cli(argv):
    """Explicit offline indexing/search for a selected project and collection."""
    import argparse
    from . import config
    parser = argparse.ArgumentParser(prog="jarvis knowledge")
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("index", "search", "status"):
        p = sub.add_parser(name)
        p.add_argument("--scope", default="")
        if name != "status":
            p.add_argument("--collection", choices=COLLECTIONS, required=True)
            p.add_argument("value")
    args = parser.parse_args(argv)
    if args.operation == "index" and args.collection == "collective_memory":
        print("Use the collective-memory review and approval workflow for this reserved collection.")
        return 1
    if args.operation == "index" and config.load().get("lockdown"):
        print("Knowledge operation blocked: turn off Lockdown before modifying the index.")
        return 1
    library = OfflineKnowledgeLibrary(config.APP_DIR / "knowledge.db")
    try:
        if args.operation == "index":
            result = library.sync_directory(args.value, args.collection, scope=args.scope)
        elif args.operation == "search":
            result = library.search(args.value, collection=args.collection, scope=args.scope, k=4)
        else:
            result = library.stats(scope=args.scope)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 1 if isinstance(result, dict) and result.get("unavailable") else 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Knowledge operation blocked: {exc}")
        return 1
    finally:
        library.close()
