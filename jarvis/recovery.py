"""Atomic backups of the local SQLite data, with validated transactional restore."""
import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from . import config


def backup(memory):
    folder = config.APP_DIR / 'backups'
    folder.mkdir(parents=True, exist_ok=True)
    name = 'Jarvis ' + uuid.uuid4().hex + '.db'
    path = folder / name
    temporary = path.with_suffix('.partial')
    try:
        with memory._lock, closing(sqlite3.connect(temporary)) as destination:
            memory.db.backup(destination)
            destination.execute("PRAGMA journal_mode=DELETE")
        if os.name != 'nt':
            os.chmod(temporary, 0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return name


def _table(db, name):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
        return []
    cursor = db.execute(f'SELECT * FROM "{name}"')
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


_SAFETY_TABLES = ("scrooge_circuit_state", "scrooge_spending", "scrooge_spending_limits")


def _financial_safety(db):
    return {name: _table(db, name) for name in _SAFETY_TABLES}


def _keep_financial_safety(db, before):
    """An older backup must not end a freeze, free spent money, raise a limit, or bring back an approval."""
    from decimal import Decimal
    from . import scrooge_circuit_breaker
    for row in before["scrooge_circuit_state"]:
        restored = db.execute("SELECT state, kill_switch_active FROM scrooge_circuit_state WHERE id=1").fetchone()
        state, kill = restored or (row["state"], 0)
        db.execute("INSERT OR REPLACE INTO scrooge_circuit_state (id, state, kill_switch_active, incident_reason, updated_at)"
                   " VALUES (1,?,?,?,?)", (scrooge_circuit_breaker.stricter(row["state"], state),
                                           int(bool(row["kill_switch_active"] or kill)), row["incident_reason"], row["updated_at"]))
    for row in before["scrooge_spending"]:
        names = ", ".join(row)
        db.execute(f"INSERT OR REPLACE INTO scrooge_spending ({names}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
    for row in before["scrooge_spending_limits"]:
        restored = db.execute("SELECT limit_usd FROM scrooge_spending_limits WHERE category=?", (row["category"],)).fetchone()
        lower = min([row["limit_usd"]] + ([restored[0]] if restored else []), key=Decimal)
        db.execute("UPDATE scrooge_spending_limits SET limit_usd=? WHERE category=?", (lower, row["category"]))
    if _table(db, "scrooge_approvals"):
        db.execute("UPDATE scrooge_approvals SET status='revoked' WHERE status IN ('pending','approved')")


def restore(memory, name):
    if not isinstance(name, str) or Path(name).name != name or not name.startswith('Jarvis ') or not name.endswith('.db'):
        raise ValueError('Select a Jarvis backup from this PC.')
    path = (config.APP_DIR / 'backups' / name)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 100_000_000:
        raise ValueError('Backup is missing or exceeds the 100 MB restore limit.')
    # Read a copy to avoid a concurrent change to the backup during validation.
    raw = path.read_bytes()
    source = sqlite3.connect(':memory:')
    try:
        source.deserialize(raw)
        source.execute('PRAGMA trusted_schema=OFF')
        if source.execute('PRAGMA integrity_check').fetchone() != ('ok',):
            raise ValueError('Backup integrity check failed.')
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {'messages', 'facts', 'reminders', 'tasks', 'events', 'kv', 'contacts'}
        if not required <= tables:
            raise ValueError('This file is not a complete Jarvis backup.')
        if source.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError('Backups containing views or triggers cannot be restored.')
        # Require the current column definitions before restoring any rows.
        with memory._lock:
            names = sorted(tables)
            if not tables <= {row[0] for row in memory.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                raise ValueError('Backup schema differs from this Jarvis version.')
            contents = {}
            for table in names:
                if not table.replace('_','').isalnum():
                    raise ValueError('Invalid backup table.')
                columns = list(source.execute(f'PRAGMA table_info("{table}")'))
                if columns != list(memory.db.execute(f'PRAGMA table_info("{table}")')):
                    raise ValueError('Backup schema differs from this Jarvis version.')
                contents[table] = source.execute(f'SELECT * FROM "{table}"').fetchall()
        rescue = backup(memory)
        with memory._lock, memory.db:
            before = _financial_safety(memory.db)
            for table, rows in contents.items():
                memory.db.execute(f'DELETE FROM "{table}"')
                if rows:
                    placeholders = ','.join('?' for _ in rows[0])
                    memory.db.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows)
            _keep_financial_safety(memory.db, before)
        return rescue
    except sqlite3.DatabaseError as error:
        raise ValueError('The backup could not be read or restored.') from error
    finally:
        source.close()


def list_backups():
    folder = config.APP_DIR / 'backups'
    return sorted(p.name for p in folder.glob('Jarvis *.db') if p.is_file() and not p.is_symlink())

def prune_backups(keep=10):
    folder = config.APP_DIR / "backups"
    candidates = [p for p in folder.glob("Jarvis *.db") if p.is_file() and not p.is_symlink()]
    candidates.sort(key=lambda p:p.stat().st_mtime_ns, reverse=True)
    removed=[]
    for path in candidates[max(1, int(keep)):]:
        path.unlink()
        removed.append(path.name)
    return removed
