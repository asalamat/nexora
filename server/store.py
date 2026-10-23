"""Our own state: one SQLite database every module writes through.

Hermes' files are never mixed into this; see the contract in prompt 8.
"""
import getpass
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import company

# An env override exists so a fresh clone can be tested without writing into
# the original checkout's data folder (the default is an absolute path).
# LEGACY_DATA is the first company's folder; DATA follows whichever company the request is in.
LEGACY_DATA = Path(os.environ.get("NEXORA_DATA", Path.home() / "nexora" / "data"))
DATA = company.LazyPath("data")
DB_PATH = DATA / "nexora.db"

_local = threading.local()
# RLock, not Lock: ensure() -> con() -> core schema must never wait on itself.
# The obvious non-reentrant version deadlocks on the first request and looks
# like a hang rather than an error.
_lock = threading.RLock()
_applied = set()   # (database path, schema name)
_schemas = {}      # schema name -> sql, so a company opened later gets every table

_CORE = """
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT);
"""


def con():
    """One connection per thread per company database."""
    path = str(DB_PATH)
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    c = conns.get(path)
    if c is None:
        DATA.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        # Core tables are applied directly on this connection, not via ensure().
        c.executescript(_CORE)
        conns[path] = c
        # A database opened for the first time gets every table the modules have declared so far.
        for name, sql in list(_schemas.items()):
            c.executescript(sql)
            _applied.add((path, name))
    return c


def ensure(schema_sql, name):
    """Apply a CREATE TABLE IF NOT EXISTS block once per process, per company database."""
    _schemas[name] = schema_sql
    c = con()
    key = (str(DB_PATH), name)
    if key in _applied:
        return
    with _lock:
        if key in _applied:
            return
        c.executescript(schema_sql)
        _applied.add(key)


def query(sql, args=()):
    return [dict(r) for r in con().execute(sql, args).fetchall()]


def one(sql, args=()):
    r = con().execute(sql, args).fetchone()
    return dict(r) if r else None


def execute(sql, args=()):
    """Commit and return (lastrowid, rowcount). lastrowid is stale after an
    UPDATE or DELETE, so callers wanting a row id must use it on INSERT only."""
    c = con()
    cur = c.execute(sql, args)
    c.commit()
    return cur.lastrowid, cur.rowcount


# -- settings ---------------------------------------------------------------
def _defaults():
    return {"display_name": "", "operator_name": getpass.getuser(),
            "timezone": "UTC", "voice_engine": "local", "auto_approve_missions": "0"}


def settings():
    out = _defaults()
    for r in query("SELECT key, value FROM settings"):
        if r["key"] in out:
            out[r["key"]] = r["value"]
    return out


def save_settings(changes):
    now = time.time()
    c = con()
    for k, v in changes.items():
        c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (k, str(v), now))
    c.commit()


# -- audit ------------------------------------------------------------------
def audit(actor, action, detail=None):
    execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
            (time.time(), actor, action, json.dumps(detail or {})))


def recent_audit(limit=50):
    rows = query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (int(limit),))
    for r in rows:
        try:
            r["detail"] = json.loads(r["detail"] or "{}")
        except ValueError:
            pass
    return rows
