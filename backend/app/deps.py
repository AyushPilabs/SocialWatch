"""Shared FastAPI dependencies: socialwatch's own Config and a per-request DB connection.

Loading config.toml and opening/closing a psycopg connection per request mirrors exactly
what socialwatch/dashboard.py already does -- this backend is a second, decoupled reader
of the same database, never a second source of truth.
"""
from socialwatch import config as sw_config
from socialwatch.db import DB

_cfg = None


def get_config():
    global _cfg
    if _cfg is None:
        _cfg = sw_config.load()
    return _cfg


def get_db():
    db = DB(get_config().dsn)
    try:
        yield db
    finally:
        db.conn.close()
