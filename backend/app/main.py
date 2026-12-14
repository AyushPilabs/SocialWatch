"""socialwatch dashboard API (FastAPI).

Decoupled from the scraper: this package only imports socialwatch's existing modules
(config, db, dashboard, exports) and never duplicates their SQL or their rules. Run it
from the repo root so socialwatch's own config.toml-relative paths resolve correctly:

    cd /path/to/this/repo
    .venv/bin/python -m uvicorn backend.app.main:app --reload --port 8000   # Windows: .venv/Scripts/python
"""
import sys
from pathlib import Path

# Make `import socialwatch` work regardless of the process's current working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from socialwatch import config as sw_config
from socialwatch.db import DB

from .routers import export, jobs, media, records, stats, vault

app = FastAPI(title="socialwatch dashboard API", version="1.0")

# The Vite dev server proxies /api to this backend (see frontend/vite.config.js), so CORS
# normally isn't even exercised in dev -- kept here for a non-proxied/production setup.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    cfg = sw_config.load()
    db = DB(cfg.dsn)
    try:
        db.migrate()   # idempotent; also creates/keeps api_jobs (schema.sql)
    finally:
        db.conn.close()


@app.get("/api/health")
def health():
    return {"status": "ok"}


app.include_router(jobs.router, prefix="/api/jobs", tags=["jobs"])
app.include_router(records.router, prefix="/api/records", tags=["records"])
app.include_router(stats.router, prefix="/api/stats", tags=["stats"])
app.include_router(export.router, prefix="/api/export", tags=["export"])
app.include_router(media.router, prefix="/api/media", tags=["media"])
app.include_router(vault.router, prefix="/api", tags=["vault"])
