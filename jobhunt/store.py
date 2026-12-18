"""Mémoire SQLite : quelles offres ont déjà été vues, scorées, approuvées, envoyées."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from . import DATA
from .sources import Job

# Statuts : filtered (écartée par le pré-filtre), scored (scorée, CV pas adapté),
# pending (CV adapté, attend ton approbation), sent, rejected
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    uid TEXT PRIMARY KEY,
    source TEXT, title TEXT, company TEXT, url TEXT,
    status TEXT NOT NULL,
    score INTEGER,
    analysis TEXT,
    folder TEXT,
    first_seen TEXT,
    updated TEXT
)
"""
# Colonnes ajoutées après coup (migration douce des bases existantes)
EXTRA_COLS = {"location": "TEXT", "tags": "TEXT", "description": "TEXT", "posted": "TEXT",
              "work_mode": "TEXT",       # remote / hybrid / onsite / NULL (non précisé)
              "contract_type": "TEXT"}   # cdi / cdd / freelance / parttime / stage / interim / NULL


def connect() -> sqlite3.Connection:
    DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(DATA / "jobhunt.db")
    db.row_factory = sqlite3.Row
    db.execute(SCHEMA)
    have = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
    for col, typ in EXTRA_COLS.items():
        if col not in have:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
    return db


def known_uids(db) -> set[str]:
    return {r[0] for r in db.execute("SELECT uid FROM jobs")}


def _details(job: Job) -> tuple:
    return (job.location, json.dumps(job.tags, ensure_ascii=False), job.description,
            job.posted.isoformat() if job.posted else None)


def upsert(db, job: Job, status: str, score=None, analysis=None, folder=None):
    now = datetime.now().isoformat(timespec="seconds")
    # les offres écartées par le pré-filtre ne gardent pas leur description (inutile, volumineux)
    details = _details(job) if status != "filtered" else (job.location, None, None, None)
    db.execute(
        """INSERT INTO jobs (uid, source, title, company, url, status, score, analysis, folder,
                             first_seen, updated, location, tags, description, posted, work_mode, contract_type)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(uid) DO UPDATE SET status=excluded.status,
             score=COALESCE(excluded.score, score), analysis=COALESCE(excluded.analysis, analysis),
             folder=COALESCE(excluded.folder, folder), updated=excluded.updated,
             description=COALESCE(excluded.description, description),
             tags=COALESCE(excluded.tags, tags), posted=COALESCE(excluded.posted, posted),
             work_mode=COALESCE(excluded.work_mode, work_mode),
             contract_type=COALESCE(excluded.contract_type, contract_type)""",
        (job.uid, job.source, job.title, job.company, job.url, status, score,
         json.dumps(analysis, ensure_ascii=False) if analysis else None,
         str(folder) if folder else None, now, now, *details, job.work_mode or None, job.contract_type or None),
    )
    db.commit()


def backfill_details(db, jobs: list[Job]):
    """Complète la description des offres déjà connues qui n'en ont pas (anciennes versions),
    et le mode de travail quand l'ATS le donne (remote / hybride) et qu'on ne l'avait pas."""
    for j in jobs:
        if j.work_mode:
            db.execute("UPDATE jobs SET work_mode=? WHERE uid=? AND work_mode IS NULL", (j.work_mode, j.uid))
        if j.contract_type:
            db.execute("UPDATE jobs SET contract_type=? WHERE uid=? AND contract_type IS NULL", (j.contract_type, j.uid))
    missing = {r[0] for r in db.execute(
        "SELECT uid FROM jobs WHERE description IS NULL AND status != 'filtered'")}
    for j in jobs:
        if j.uid in missing:
            db.execute("UPDATE jobs SET location=?, tags=?, description=?, posted=? WHERE uid=?",
                       (*_details(j), j.uid))
    db.commit()


def set_status(db, uid: str, status: str):
    db.execute("UPDATE jobs SET status=?, updated=? WHERE uid=?",
               (status, datetime.now().isoformat(timespec="seconds"), uid))
    db.commit()


def pending(db) -> list[sqlite3.Row]:
    return list(db.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY score DESC"))


def by_id(db, rowid: int) -> sqlite3.Row | None:
    return db.execute("SELECT rowid AS id, * FROM jobs WHERE rowid=?", (rowid,)).fetchone()


def job_from_row(row) -> Job:
    posted = datetime.fromisoformat(row["posted"]) if row["posted"] else None
    return Job(uid=row["uid"], source=row["source"], title=row["title"], company=row["company"],
               url=row["url"], location=row["location"] or "",
               tags=json.loads(row["tags"]) if row["tags"] else [],
               description=row["description"] or "", posted=posted, work_mode=row["work_mode"] or "",
               contract_type=row["contract_type"] or "")
