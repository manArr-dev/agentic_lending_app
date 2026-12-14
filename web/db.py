"""SQLite storage for user accounts and loan applications (stdlib only).

The full SSN is stored because the credit bureau needs it, but no API
response ever includes more than the last 4 digits.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.getenv("LENDER_DB", Path(__file__).resolve().parent.parent / "lender.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name     TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('user', 'admin')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS applications (
    id               TEXT PRIMARY KEY,              -- e.g. APP-3F9A21C4
    user_id          INTEGER NOT NULL REFERENCES users(id),
    application_json TEXT NOT NULL,                 -- applicant details incl. full SSN
    ssn_last4        TEXT NOT NULL,
    loan_amount      REAL NOT NULL,
    term_months      INTEGER NOT NULL,
    purpose          TEXT NOT NULL,
    submitted_at     TEXT NOT NULL,
    status           TEXT NOT NULL,                 -- see STATUSES below
    decision         TEXT,                          -- final APPROVED | DENIED, set by an admin
    credit_score     INTEGER,
    error            TEXT,
    updated_at       TEXT,
    ai_decision      TEXT,                          -- pipeline recommendation (admin-only)
    case_json        TEXT,                          -- full pipeline case file (admin-only)
    reasons          TEXT,                          -- JSON list shown to the applicant once decided
    reviewed_by      INTEGER REFERENCES users(id),
    reviewed_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_applications_user ON applications(user_id);
"""

# SUBMITTED -> PROCESSING -> AWAITING_REVIEW | MANUAL_REVIEW | ERROR -> APPROVED | DENIED (admin)
STATUSES = ("SUBMITTED", "PROCESSING", "AWAITING_REVIEW", "MANUAL_REVIEW", "ERROR", "APPROVED", "DENIED")

# Columns added after the first release, for databases created before them.
_ADDED_COLUMNS = {
    "ai_decision": "TEXT", "case_json": "TEXT", "reasons": "TEXT",
    "reviewed_by": "INTEGER REFERENCES users(id)", "reviewed_at": "TEXT",
}
DECISIONS_DIR = Path(__file__).resolve().parent.parent / "decisions"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(applications)")}
    missing = {c: t for c, t in _ADDED_COLUMNS.items() if c not in existing}
    if not missing:
        return
    for col, typ in missing.items():
        conn.execute(f"ALTER TABLE applications ADD COLUMN {col} {typ}")
    # Before admin review existed, `decision` held the pipeline's output and was final.
    # It is now only a recommendation until an admin decides.
    conn.execute("""UPDATE applications SET ai_decision = decision, decision = NULL,
                    status = 'AWAITING_REVIEW' WHERE status = 'DECIDED'""")
    for row in conn.execute("SELECT id FROM applications WHERE case_json IS NULL").fetchall():
        f = DECISIONS_DIR / f"{row['id']}.json"
        if f.exists():
            conn.execute("UPDATE applications SET case_json = ? WHERE id = ?", (f.read_text(), row["id"]))


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
def create_user(email: str, full_name: str, password_hash: str, role: str = "user") -> dict:
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO users (email, full_name, password_hash, role) VALUES (?, ?, ?, ?)",
            (email.strip(), full_name.strip(), password_hash, role))
        return get_user(cur.lastrowid, conn)


def get_user(user_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    if conn is None:
        with db() as c:
            return get_user(user_id, c)
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
def create_application(app_id: str, user_id: int, application: dict, loan_amount: float,
                       term_months: int, purpose: str, submitted_at: str) -> None:
    with db() as conn:
        conn.execute(
            """INSERT INTO applications (id, user_id, application_json, ssn_last4, loan_amount,
                   term_months, purpose, submitted_at, status, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SUBMITTED', ?)""",
            (app_id, user_id, json.dumps(application), application["applicant"]["ssn"][-4:],
             loan_amount, term_months, purpose, submitted_at, submitted_at))


def update_application(app_id: str, **fields) -> None:
    allowed = {"status", "decision", "credit_score", "error", "updated_at", "ai_decision",
               "case_json", "reasons", "reviewed_by", "reviewed_at"}
    if not fields or set(fields) - allowed:
        raise ValueError(f"Bad fields: {set(fields) - allowed}")
    cols = ", ".join(f"{k} = ?" for k in fields)
    with db() as conn:
        conn.execute(f"UPDATE applications SET {cols} WHERE id = ?", (*fields.values(), app_id))


def get_application_payload(app_id: str) -> dict:
    """Full applicant details for the underwriting pipeline (server-side only)."""
    with db() as conn:
        row = conn.execute("SELECT application_json FROM applications WHERE id = ?", (app_id,)).fetchone()
        return json.loads(row["application_json"])


_LIST_SQL = """
SELECT a.id, a.ssn_last4, a.credit_score, a.loan_amount, a.term_months, a.purpose,
       a.submitted_at, a.status, a.decision, a.error, a.updated_at, a.ai_decision,
       a.reasons, a.reviewed_at, r.full_name AS reviewed_by,
       u.id AS user_id, u.full_name, u.email
FROM applications a
JOIN users u ON u.id = a.user_id
LEFT JOIN users r ON r.id = a.reviewed_by
"""


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["reasons"] = json.loads(d["reasons"]) if d.get("reasons") else []
    return d


def list_applications(user_id: int | None = None) -> list[dict]:
    """All applications (admin) or one user's applications, newest first."""
    with db() as conn:
        if user_id is None:
            rows = conn.execute(_LIST_SQL + " ORDER BY a.submitted_at DESC").fetchall()
        else:
            rows = conn.execute(_LIST_SQL + " WHERE a.user_id = ? ORDER BY a.submitted_at DESC",
                                (user_id,)).fetchall()
        return [_row(r) for r in rows]


def get_application(app_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute(_LIST_SQL + " WHERE a.id = ?", (app_id,)).fetchone()
        return _row(row) if row else None


def get_case_detail(app_id: str) -> tuple[dict, dict | None]:
    """(applicant details incl. full SSN, pipeline case file) for the admin review page."""
    with db() as conn:
        row = conn.execute("SELECT application_json, case_json FROM applications WHERE id = ?",
                           (app_id,)).fetchone()
        return json.loads(row["application_json"]), (json.loads(row["case_json"]) if row["case_json"] else None)
