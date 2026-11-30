from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from .config import ROOT, settings
from .crypto import hash_password


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS departments(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, demo INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS employees(id INTEGER PRIMARY KEY, department_id INTEGER NOT NULL REFERENCES departments(id), username TEXT NOT NULL UNIQUE, password_hash TEXT, official_name TEXT NOT NULL, designation TEXT NOT NULL, demo INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS citizen_sessions(id TEXT PRIMARY KEY, display_name TEXT NOT NULL, language TEXT NOT NULL CHECK(language IN ('hi','en')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS forms(id INTEGER PRIMARY KEY, department_id INTEGER NOT NULL REFERENCES departments(id), title TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'General', current_version_id INTEGER, status TEXT NOT NULL CHECK(status IN ('draft','published','archived')), source_path TEXT, source_name TEXT, source_mime TEXT, extracted_text TEXT, demo INTEGER NOT NULL DEFAULT 0, created_by INTEGER REFERENCES employees(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS form_versions(id INTEGER PRIMARY KEY, form_id INTEGER NOT NULL REFERENCES forms(id), version INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('draft','published','archived')), purpose_hi TEXT, purpose_en TEXT, eligibility TEXT, fees_deadlines TEXT, supporting_documents TEXT NOT NULL DEFAULT '[]', reviewed_by INTEGER REFERENCES employees(id), reviewed_at TEXT, published_at TEXT, immutable INTEGER NOT NULL DEFAULT 0, UNIQUE(form_id,version));
CREATE TABLE IF NOT EXISTS fields(id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL REFERENCES form_versions(id) ON DELETE CASCADE, position INTEGER NOT NULL, original_label TEXT NOT NULL, field_type TEXT NOT NULL, required INTEGER, explanation_hi TEXT, explanation_en TEXT, example TEXT, where_to_find TEXT, choices TEXT NOT NULL DEFAULT '[]', source_page INTEGER, source_excerpt TEXT, needs_review INTEGER NOT NULL DEFAULT 1, sensitive INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS fill_sessions(id TEXT PRIMARY KEY, citizen_id TEXT NOT NULL REFERENCES citizen_sessions(id) ON DELETE CASCADE, form_id INTEGER NOT NULL REFERENCES forms(id), version_id INTEGER NOT NULL REFERENCES form_versions(id), status TEXT NOT NULL CHECK(status IN ('draft','completed')), current_position INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT);
CREATE TABLE IF NOT EXISTS answers(id INTEGER PRIMARY KEY, fill_session_id TEXT NOT NULL REFERENCES fill_sessions(id) ON DELETE CASCADE, field_id INTEGER NOT NULL REFERENCES fields(id), value TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(fill_session_id,field_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, fill_session_id TEXT NOT NULL REFERENCES fill_sessions(id) ON DELETE CASCADE, field_id INTEGER REFERENCES fields(id), role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inquiries(id INTEGER PRIMARY KEY, fill_session_id TEXT NOT NULL REFERENCES fill_sessions(id) ON DELETE CASCADE, field_id INTEGER REFERENCES fields(id), question TEXT NOT NULL, answer TEXT, status TEXT NOT NULL DEFAULT 'resolved', needs_staff_review INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS complaints(id INTEGER PRIMARY KEY, reference TEXT NOT NULL UNIQUE, citizen_id TEXT NOT NULL REFERENCES citizen_sessions(id) ON DELETE CASCADE, department_id INTEGER NOT NULL REFERENCES departments(id), form_id INTEGER REFERENCES forms(id), field_id INTEGER REFERENCES fields(id), category TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('raised','in_review','resolved','auto_resolved')), assigned_to INTEGER REFERENCES employees(id), employee_response TEXT, internal_note TEXT, resolution_type TEXT, resolved_by INTEGER REFERENCES employees(id), resolved_at TEXT, demo INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS complaint_events(id INTEGER PRIMARY KEY, complaint_id INTEGER NOT NULL REFERENCES complaints(id) ON DELETE CASCADE, actor_role TEXT NOT NULL, actor_id TEXT, event_type TEXT NOT NULL, note TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, role TEXT NOT NULL, employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE, citizen_id TEXT REFERENCES citizen_sessions(id) ON DELETE CASCADE, department_id INTEGER REFERENCES departments(id), kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT, link TEXT, read_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tts_cache(id INTEGER PRIMARY KEY, cache_key TEXT NOT NULL UNIQUE, text_hash TEXT NOT NULL, language TEXT NOT NULL, voice TEXT NOT NULL, model_revision TEXT NOT NULL, file_path TEXT, status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY, actor_role TEXT NOT NULL, actor_id TEXT, action TEXT NOT NULL, object_type TEXT, object_id TEXT, detail TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_forms_department ON forms(department_id,status);
CREATE INDEX IF NOT EXISTS idx_fill_owner ON fill_sessions(citizen_id,status);
CREATE INDEX IF NOT EXISTS idx_complaints_scope ON complaints(department_id,status);
CREATE INDEX IF NOT EXISTS idx_notifications_employee ON notifications(employee_id,read_at);
CREATE INDEX IF NOT EXISTS idx_notifications_citizen ON notifications(citizen_id,read_at);
"""


def now() -> str:
    return datetime.now(UTC).isoformat()


def connect() -> sqlite3.Connection:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    found = conn.execute(sql, params).fetchone()
    return dict(found) if found else None


SEED_FORMS = [
    {
        "title": "Practice Senior Pension Assistance Form",
        "category": "Social welfare",
        "source": "practice-pension.pdf",
        "purpose_en": "A practice form for learning how to prepare a senior pension assistance request.",
        "purpose_hi": "वरिष्ठ पेंशन सहायता अनुरोध तैयार करना सीखने के लिए एक अभ्यास फॉर्म।",
        "docs": ["Proof of age", "Proof of address"],
        "fields": [
            ("Applicant's full name", "text", 1, "आवेदक का पूरा नाम लिखें, जैसा पहचान दस्तावेज़ पर है।", "Enter the applicant's full name as shown on an identity document.", "उदाहरण: सीमा देवी", "पहचान दस्तावेज़ पर देखें", 1, 0),
            ("Date of birth", "date", 1, "जन्म तारीख DD-MM-YYYY में लिखें।", "Enter the date of birth in DD-MM-YYYY format.", "उदाहरण: 15-08-1952", "जन्म प्रमाण या पहचान दस्तावेज़ पर देखें", 1, 0),
            ("Residential address", "textarea", 1, "वह पूरा पता लिखें जहाँ आवेदक अभी रहते हैं।", "Enter the complete address where the applicant currently lives.", "उदाहरण: मकान 12, शांति नगर, जयपुर", "पते के प्रमाण पर देखें", 1, 0),
            ("Bank account number", "identifier", 1, "खाता संख्या निजी रूप से टाइप करें। इसे बोलकर न भरें।", "Type the bank account number privately. Do not dictate it.", "Illustrative: enter privately", "बैंक पासबुक पर देखें", 2, 1),
        ],
    },
    {
        "title": "Practice Ration Card Update Form",
        "category": "Food and supplies",
        "source": "practice-ration-card.pdf",
        "purpose_en": "A practice form for preparing a household ration card detail update.",
        "purpose_hi": "परिवार के राशन कार्ड विवरण में बदलाव तैयार करने के लिए अभ्यास फॉर्म।",
        "docs": ["Existing ration card copy", "Address proof when address changes"],
        "fields": [
            ("Head of household name", "text", 1, "परिवार के मुखिया का पूरा नाम लिखें।", "Enter the full name of the head of household.", "उदाहरण: राजेश कुमार", "मौजूदा राशन कार्ड पर देखें", 1, 0),
            ("Ration card number", "identifier", 1, "राशन कार्ड नंबर निजी रूप से टाइप करें।", "Type the ration card number privately.", "Illustrative: enter privately", "मौजूदा राशन कार्ड पर देखें", 1, 1),
            ("Update requested", "choice", 1, "बताइए कि किस जानकारी में बदलाव चाहिए।", "Choose which information needs to be updated.", "उदाहरण: पता", "अपनी जरूरत के अनुसार चुनें", 1, 0, ["Address", "Family member", "Name correction"]),
            ("Reason for update", "textarea", 0, "बदलाव का छोटा कारण लिखें।", "Briefly explain the reason for the update.", "उदाहरण: नया पता", "अपने दस्तावेज़ के अनुसार लिखें", 2, 0),
        ],
    },
]


def initialize() -> None:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    with transaction() as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(1,?)", (now(),))
        conn.execute("INSERT OR IGNORE INTO departments(name,demo) VALUES(?,1)", ("Citizen Services Demo Department",))
        dept_id = conn.execute("SELECT id FROM departments WHERE name=?", ("Citizen Services Demo Department",)).fetchone()[0]
        conn.execute(
            "INSERT OR IGNORE INTO employees(department_id,username,password_hash,official_name,designation,demo,created_at) VALUES(?,?,?,?,?,1,?)",
            (dept_id, "demo-official", None, "Ananya Sharma", "Service Facilitation Officer", now()),
        )
        if settings.employee_username and settings.employee_password:
            existing = conn.execute("SELECT id FROM employees WHERE username=?", (settings.employee_username,)).fetchone()
            password_hash = hash_password(settings.employee_password)
            if existing:
                conn.execute("UPDATE employees SET password_hash=?,active=1 WHERE id=?", (password_hash, existing[0]))
            else:
                conn.execute(
                    "INSERT INTO employees(department_id,username,password_hash,official_name,designation,demo,created_at) VALUES(?,?,?,?,?,0,?)",
                    (dept_id, settings.employee_username, password_hash, settings.employee_username, "Authorized Official", now()),
                )
        if conn.execute("SELECT COUNT(*) FROM forms WHERE demo=1").fetchone()[0] == 0:
            for sample in SEED_FORMS:
                cur = conn.execute(
                    "INSERT INTO forms(department_id,title,category,status,source_path,source_name,source_mime,demo,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (dept_id, sample["title"], sample["category"], "published", str(ROOT / "assets" / sample["source"]), sample["source"], "application/pdf", 1, now(), now()),
                )
                form_id = cur.lastrowid
                employee_id = conn.execute("SELECT id FROM employees WHERE username='demo-official'").fetchone()[0]
                version = conn.execute(
                    "INSERT INTO form_versions(form_id,version,status,purpose_hi,purpose_en,supporting_documents,reviewed_by,reviewed_at,published_at,immutable) VALUES(?,1,'published',?,?,?,?,?,?,1)",
                    (form_id, sample["purpose_hi"], sample["purpose_en"], json.dumps(sample["docs"], ensure_ascii=False), employee_id, now(), now()),
                ).lastrowid
                conn.execute("UPDATE forms SET current_version_id=? WHERE id=?", (version, form_id))
                for position, item in enumerate(sample["fields"], 1):
                    label, field_type, required, hi, en, example, where, page, sensitive, *choice = item
                    conn.execute(
                        "INSERT INTO fields(version_id,position,original_label,field_type,required,explanation_hi,explanation_en,example,where_to_find,choices,source_page,source_excerpt,needs_review,sensitive) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
                        (version, position, label, field_type, required, hi, en, example, where, json.dumps(choice[0] if choice else []), page, label, sensitive),
                    )


def audit(conn: sqlite3.Connection, role: str, actor_id: str, action: str, object_type: str = "", object_id: str = "", detail: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_events(actor_role,actor_id,action,object_type,object_id,detail,created_at) VALUES(?,?,?,?,?,?,?)",
        (role, actor_id, action, object_type, object_id, detail[:1000], now()),
    )
