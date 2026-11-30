from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import ROOT, settings
from .db import audit, connect, initialize, now, row, rows, transaction
from .domain import cache_key, command_intent, is_sensitive, looks_like_prompt_injection, mask_value, validate_value
from .extraction import extract_text, heuristic_extract, magic_mime
from .llm import LLMUnavailable, llm
from .schemas import (
    AnswerRequest,
    CitizenStart,
    ComplaintCreate,
    ComplaintUpdate,
    ConfirmRequest,
    LanguageUpdate,
    LoginRequest,
    PublishRequest,
    QuestionRequest,
    ReviewUpdate,
)
from .security import limiter, new_csrf, require_csrf, verify_password


app = FastAPI(title="FormSaathi", docs_url="/api/docs", redoc_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret,
    session_cookie="formsaathi_session",
    same_site="lax",
    https_only=settings.secure_cookies,
    max_age=60 * 60 * 24 * 30,
)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


@app.on_event("startup")
async def startup() -> None:
    initialize()


def error(message: str, status: int = 400, code: str = "request_error") -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
    return error(detail, exc.status_code, "http_error")


def employee(request: Request) -> dict[str, Any]:
    if request.session.get("role") != "employee":
        raise HTTPException(401, "Employee sign-in required")
    with connect() as conn:
        found = row(
            conn,
            "SELECT e.*,d.name department FROM employees e JOIN departments d ON d.id=e.department_id WHERE e.id=? AND e.active=1",
            (request.session.get("employee_id"),),
        )
    if not found:
        request.session.clear()
        raise HTTPException(401, "Employee session expired")
    return found


def citizen(request: Request) -> dict[str, Any]:
    if request.session.get("role") != "citizen":
        raise HTTPException(401, "Citizen session required")
    with connect() as conn:
        found = row(conn, "SELECT * FROM citizen_sessions WHERE id=? AND active=1", (request.session.get("citizen_id"),))
    if not found:
        request.session.clear()
        raise HTTPException(401, "Citizen session expired")
    return found


def session_payload(request: Request) -> dict[str, Any]:
    role = request.session.get("role")
    payload: dict[str, Any] = {"authenticated": bool(role), "role": role, "csrf": request.session.get("csrf")}
    if role == "employee":
        try:
            who = employee(request)
            payload["profile"] = {k: who[k] for k in ("id", "official_name", "designation", "department", "demo")}
        except HTTPException:
            payload = {"authenticated": False, "role": None, "csrf": None}
    elif role == "citizen":
        try:
            who = citizen(request)
            payload["profile"] = {k: who[k] for k in ("id", "display_name", "language")}
        except HTTPException:
            payload = {"authenticated": False, "role": None, "csrf": None}
    return payload


def serialize_form(form: dict[str, Any]) -> dict[str, Any]:
    for key in ("supporting_documents", "choices"):
        if key in form and isinstance(form[key], str):
            try:
                form[key] = json.loads(form[key])
            except json.JSONDecodeError:
                form[key] = []
    return form


def complaint_reference(complaint_id: int) -> str:
    return f"FS-{datetime.now().year}-{complaint_id:05d}"


def notify_employee(conn: sqlite3.Connection, department_id: int, kind: str, title: str, body: str, link: str) -> None:
    for emp in conn.execute("SELECT id FROM employees WHERE department_id=? AND active=1", (department_id,)).fetchall():
        conn.execute(
            "INSERT INTO notifications(role,employee_id,department_id,kind,title,body,link,created_at) VALUES('employee',?,?,?,?,?,?,?)",
            (emp[0], department_id, kind, title, body, link, now()),
        )


def notify_citizen(conn: sqlite3.Connection, citizen_id: str, kind: str, title: str, body: str, link: str) -> None:
    conn.execute(
        "INSERT INTO notifications(role,citizen_id,kind,title,body,link,created_at) VALUES('citizen',?,?,?,?,?,?)",
        (citizen_id, kind, title, body, link, now()),
    )


@app.get("/health")
def health() -> dict[str, Any]:
    db_ok = False
    try:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()
            db_ok = True
    except sqlite3.Error:
        pass
    return {"status": "ok" if db_ok else "degraded", "database": db_ok, "llm_configured": settings.llm_ready}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    tts: dict[str, Any] = {"status": "unavailable", "detail": "Maya service is not ready"}
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            response = await client.get(f"{settings.tts_url}/health")
            if response.status_code == 200:
                tts = response.json()
    except (httpx.HTTPError, ValueError):
        pass
    return {
        "app": "ready",
        "llm": {"configured": settings.llm_ready, "notice": None if settings.llm_ready else "AI API key needed — add your key to enable AI assistance."},
        "tts": tts,
        "demo_mode": settings.demo_mode,
    }


@app.get("/api/session")
def get_session(request: Request) -> dict[str, Any]:
    return session_payload(request)


@app.post("/api/citizen/start")
def citizen_start(data: CitizenStart, request: Request) -> dict[str, Any]:
    limiter.check(f"start:{request.client.host if request.client else 'local'}", 20, 60)
    citizen_id = str(uuid.uuid4())
    with transaction() as conn:
        conn.execute(
            "INSERT INTO citizen_sessions(id,display_name,language,created_at,updated_at) VALUES(?,?,?,?,?)",
            (citizen_id, data.name, data.language, now(), now()),
        )
        audit(conn, "citizen", citizen_id, "session_started")
    request.session.clear()
    request.session.update({"role": "citizen", "citizen_id": citizen_id, "csrf": new_csrf()})
    return session_payload(request)


@app.post("/api/employee/login")
def employee_login(data: LoginRequest, request: Request) -> dict[str, Any]:
    limiter.check(f"login:{request.client.host if request.client else 'local'}", 8, 300)
    with connect() as conn:
        if data.demo:
            if not settings.demo_mode:
                raise HTTPException(403, "Demo sign-in is disabled")
            found = row(conn, "SELECT * FROM employees WHERE username='demo-official' AND demo=1 AND active=1")
        else:
            found = row(conn, "SELECT * FROM employees WHERE username=? AND demo=0 AND active=1", (data.username,))
            if not found or not found.get("password_hash") or not verify_password(data.password, found["password_hash"]):
                raise HTTPException(401, "Username or password is incorrect")
    if not found:
        raise HTTPException(401, "Sign-in unavailable")
    request.session.clear()
    request.session.update({"role": "employee", "employee_id": found["id"], "csrf": new_csrf()})
    return session_payload(request)


@app.post("/api/logout")
def logout(request: Request) -> dict[str, bool]:
    require_csrf(request)
    if request.session.get("role") == "citizen" and request.session.get("citizen_id"):
        with transaction() as conn:
            conn.execute("UPDATE citizen_sessions SET updated_at=? WHERE id=?", (now(), request.session["citizen_id"]))
    request.session.clear()
    return {"ok": True}


@app.put("/api/citizen/language")
def update_citizen_language(data: LanguageUpdate, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, str]:
    require_csrf(request)
    with transaction() as conn:
        conn.execute("UPDATE citizen_sessions SET language=?,updated_at=? WHERE id=?", (data.language, now(), who["id"]))
        audit(conn, "citizen", who["id"], "language_changed", detail=data.language)
    return {"language": data.language}


@app.get("/api/employee/dashboard")
def employee_dashboard(request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    seven_days = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    with connect() as conn:
        form_counts = row(conn, "SELECT COUNT(*) total,SUM(status='draft') drafts,SUM(status='published') published FROM forms WHERE department_id=?", (who["department_id"],))
        completed = conn.execute("SELECT COUNT(*) FROM fill_sessions fs JOIN forms f ON f.id=fs.form_id WHERE f.department_id=? AND fs.completed_at>=?", (who["department_id"], seven_days)).fetchone()[0]
        inquiries = conn.execute("SELECT COUNT(*) FROM inquiries i JOIN fill_sessions fs ON fs.id=i.fill_session_id JOIN forms f ON f.id=fs.form_id WHERE f.department_id=? AND i.status='open'", (who["department_id"],)).fetchone()[0]
        complaint_counts = row(conn, "SELECT COUNT(*) raised,SUM(status IN ('raised','in_review')) open,SUM(status IN ('resolved','auto_resolved')) resolved,SUM(status='auto_resolved') automatic,SUM(status='resolved') manual FROM complaints WHERE department_id=?", (who["department_id"],))
        recent_forms = rows(conn, "SELECT f.id,f.title,d.name department,f.status,f.updated_at,f.demo,(SELECT COUNT(*) FROM fields x WHERE x.version_id=f.current_version_id) fields_count,(SELECT COUNT(*) FROM fill_sessions fs WHERE fs.form_id=f.id AND fs.completed_at>=?) completed_7d,(SELECT COUNT(*) FROM tts_cache tc JOIN fields x ON tc.text_hash=CAST(x.id AS TEXT) WHERE x.version_id=f.current_version_id AND tc.status='ready') audio_ready FROM forms f JOIN departments d ON d.id=f.department_id WHERE f.department_id=? ORDER BY f.updated_at DESC LIMIT 6", (seven_days, who["department_id"]))
        recent_complaints = rows(conn, "SELECT c.id,c.reference,c.category,c.status,c.created_at,c.demo,f.title form_title FROM complaints c LEFT JOIN forms f ON f.id=c.form_id WHERE c.department_id=? ORDER BY c.updated_at DESC LIMIT 6", (who["department_id"],))
    safe_profile = {key: who[key] for key in ("id", "official_name", "designation", "department", "department_id", "demo")}
    return {"profile": safe_profile, "date": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %B %Y"), "metrics": {**(form_counts or {}), "completed_7d": completed, "open_inquiries": inquiries, **(complaint_counts or {})}, "forms": recent_forms, "complaints": recent_complaints}


@app.get("/api/employee/forms")
def employee_forms(request: Request, status_filter: str = "", q: str = "", updated_after: str = "", who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    clauses = ["f.department_id=?"]
    params: list[Any] = [who["department_id"]]
    if status_filter in {"draft", "published", "archived"}:
        clauses.append("f.status=?")
        params.append(status_filter)
    if q:
        clauses.append("f.title LIKE ?")
        params.append(f"%{q[:100]}%")
    if updated_after:
        try:
            parsed_date = datetime.strptime(updated_after, "%Y-%m-%d").replace(tzinfo=UTC).isoformat()
        except ValueError:
            raise HTTPException(422, "Update date must use YYYY-MM-DD")
        clauses.append("f.updated_at>=?")
        params.append(parsed_date)
    sql = f"""SELECT f.id,f.title,d.name department,f.status,f.updated_at,f.demo,v.version,
      (SELECT COUNT(*) FROM fields x WHERE x.version_id=f.current_version_id) fields_count,
      (SELECT COUNT(*) FROM fill_sessions s WHERE s.form_id=f.id AND s.status='completed') completed_count,
      (SELECT COUNT(*) FROM fields x WHERE x.version_id=f.current_version_id) audio_total,
      (SELECT COUNT(*) FROM tts_cache t WHERE t.text_hash IN (SELECT CAST(x.id AS TEXT) FROM fields x WHERE x.version_id=f.current_version_id) AND t.status='ready') audio_ready
      FROM forms f JOIN departments d ON d.id=f.department_id LEFT JOIN form_versions v ON v.id=f.current_version_id
      WHERE {' AND '.join(clauses)} ORDER BY f.updated_at DESC"""
    with connect() as conn:
        found = rows(conn, sql, tuple(params))
    return {"forms": found}


@app.post("/api/employee/forms/upload")
async def upload_form(
    request: Request,
    title: str = Form(..., min_length=2, max_length=240),
    category: str = Form("General", max_length=100),
    file: UploadFile = File(...),
    who: dict[str, Any] = Depends(employee),
) -> dict[str, Any]:
    require_csrf(request)
    limiter.check(f"upload:{who['id']}", 6, 300)
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, "File exceeds the 15 MB limit")
    mime = magic_mime(data, file.filename or "")
    if not mime:
        raise HTTPException(415, "Use a valid PDF, JPG, PNG or DOCX file")
    safe_name = f"{uuid.uuid4().hex}{Path(file.filename or '').suffix.lower()}"
    path = (settings.upload_dir / safe_name).resolve()
    if settings.upload_dir.resolve() not in path.parents:
        raise HTTPException(400, "Invalid file path")
    path.write_bytes(data)
    try:
        text, _ = await asyncio.to_thread(extract_text, path, mime)
    except Exception as exc:
        with transaction() as conn:
            notify_employee(conn, who["department_id"], "extraction_failed", "Form extraction failed", title, "/employee/forms/new")
        path.unlink(missing_ok=True)
        raise HTTPException(422, f"Could not extract this file: {str(exc)[:160]}")
    extracted = heuristic_extract(text, title, who["department"])
    extraction_mode = "local_review_draft"
    if settings.llm_ready and text.strip():
        try:
            extracted = await llm.extract(text, who["department"])
            extraction_mode = "ai_assisted_review_required"
        except LLMUnavailable:
            extraction_mode = "local_fallback_after_ai_error"
    with transaction() as conn:
        cur = conn.execute("INSERT INTO forms(department_id,title,category,status,source_path,source_name,source_mime,extracted_text,created_by,created_at,updated_at) VALUES(?,?,?,'draft',?,?,?,?,?,?,?)", (who["department_id"], title, category, str(path), Path(file.filename or safe_name).name, mime, text[:200000], who["id"], now(), now()))
        form_id = cur.lastrowid
        version_id = conn.execute("INSERT INTO form_versions(form_id,version,status,purpose_hi,purpose_en,supporting_documents) VALUES(?,1,'draft',?,?,?)", (form_id, extracted.purpose_hi, extracted.purpose_en, json.dumps(extracted.supporting_documents, ensure_ascii=False))).lastrowid
        conn.execute("UPDATE forms SET current_version_id=? WHERE id=?", (version_id, form_id))
        for pos, field in enumerate(extracted.fields, 1):
            sensitive = 1 if field.field_type == "identifier" or any(x in field.original_label.lower() for x in ("aadhaar", "account", "password", "otp")) else 0
            conn.execute("INSERT INTO fields(version_id,position,original_label,field_type,required,explanation_hi,explanation_en,example,where_to_find,choices,source_page,source_excerpt,needs_review,sensitive) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (version_id, pos, field.original_label, field.field_type if field.field_type in {"text","date","number","choice","email","phone","identifier","textarea"} else "text", field.required, field.explanation_hi, field.explanation_en, field.example, field.where_to_find, json.dumps(field.choices, ensure_ascii=False), field.source_page, field.source_excerpt, 1, sensitive))
        audit(conn, "employee", str(who["id"]), "form_uploaded", "form", str(form_id), extraction_mode)
    return {"id": form_id, "extraction_mode": extraction_mode, "review_url": f"/employee/forms/{form_id}/review"}


def _employee_form(conn: sqlite3.Connection, form_id: int, department_id: int) -> dict[str, Any]:
    found = row(conn, "SELECT f.*,d.name department,v.version,v.purpose_hi,v.purpose_en,v.eligibility,v.fees_deadlines,v.supporting_documents,v.reviewed_at,v.published_at,e.official_name reviewer FROM forms f JOIN departments d ON d.id=f.department_id JOIN form_versions v ON v.id=f.current_version_id LEFT JOIN employees e ON e.id=v.reviewed_by WHERE f.id=? AND f.department_id=?", (form_id, department_id))
    if not found:
        raise HTTPException(404, "Form not found")
    return serialize_form(found)


@app.get("/api/employee/forms/{form_id}")
def employee_form_detail(form_id: int, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    with connect() as conn:
        found = _employee_form(conn, form_id, who["department_id"])
        found["fields"] = [serialize_form(x) for x in rows(conn, "SELECT * FROM fields WHERE version_id=? ORDER BY position", (found["current_version_id"],))]
    found.pop("source_path", None)
    found.pop("extracted_text", None)
    found["source_url"] = f"/api/employee/forms/{form_id}/source"
    return found


@app.get("/api/employee/forms/{form_id}/source")
def employee_form_source(form_id: int, request: Request, who: dict[str, Any] = Depends(employee)) -> Response:
    with connect() as conn:
        found = _employee_form(conn, form_id, who["department_id"])
    path = Path(found["source_path"] or "").resolve()
    allowed = {settings.upload_dir.resolve(), (ROOT / "assets").resolve()}
    if not path.exists() or not any(base == path.parent or base in path.parents for base in allowed):
        raise HTTPException(404, "Source file unavailable")
    if found["source_mime"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return Response(found.get("extracted_text") or "Source text unavailable", media_type="text/plain; charset=utf-8")
    return FileResponse(path, media_type=found["source_mime"], filename=found["source_name"], content_disposition_type="inline")


@app.put("/api/employee/forms/{form_id}/review")
def update_review(form_id: int, data: ReviewUpdate, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, bool]:
    require_csrf(request)
    with transaction() as conn:
        found = _employee_form(conn, form_id, who["department_id"])
        if found["status"] != "draft":
            raise HTTPException(409, "Published versions are immutable")
        conn.execute("UPDATE forms SET title=?,category=?,updated_at=? WHERE id=?", (data.title, data.category, now(), form_id))
        conn.execute("UPDATE form_versions SET purpose_hi=?,purpose_en=?,supporting_documents=? WHERE id=?", (data.purpose_hi, data.purpose_en, json.dumps(data.supporting_documents, ensure_ascii=False), found["current_version_id"]))
        conn.execute("DELETE FROM fields WHERE version_id=?", (found["current_version_id"],))
        for pos, field in enumerate(data.fields, 1):
            sensitive = field.field_type == "identifier" or any(x in field.original_label.lower() for x in ("aadhaar", "account", "password", "otp"))
            conn.execute("INSERT INTO fields(version_id,position,original_label,field_type,required,explanation_hi,explanation_en,example,where_to_find,choices,source_page,source_excerpt,needs_review,sensitive) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (found["current_version_id"], pos, field.original_label, field.field_type, field.required, field.explanation_hi, field.explanation_en, field.example, field.where_to_find, json.dumps(field.choices, ensure_ascii=False), field.source_page, field.source_excerpt, field.needs_review, sensitive))
        audit(conn, "employee", str(who["id"]), "review_saved", "form", str(form_id))
    return {"ok": True}


async def pre_generate_audio(form_id: int, version_id: int, department_id: int) -> None:
    with connect() as conn:
        fields = rows(conn, "SELECT id,explanation_hi,explanation_en FROM fields WHERE version_id=?", (version_id,))
    failures = 0
    for field in fields:
        for language, text in (("hi", field["explanation_hi"]), ("en", field["explanation_en"])):
            if not text:
                continue
            key = cache_key(text, language, settings.tts_voice, "maya2-gguf-afbf9e5")
            try:
                async with httpx.AsyncClient(timeout=90) as client:
                    response = await client.post(f"{settings.tts_url}/synthesize", json={"text": text, "language": language, "voice": settings.tts_voice})
                    response.raise_for_status()
                output = settings.audio_dir / f"{key}.wav"
                output.write_bytes(response.content)
                state, err = "ready", None
            except httpx.HTTPError as exc:
                state, err, failures = "failed", type(exc).__name__, failures + 1
                output = None
            with transaction() as conn:
                conn.execute("INSERT INTO tts_cache(cache_key,text_hash,language,voice,model_revision,file_path,status,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET file_path=excluded.file_path,status=excluded.status,error=excluded.error,updated_at=excluded.updated_at", (key, str(field["id"]), language, settings.tts_voice, "maya2-gguf-afbf9e5", str(output) if output else None, state, err, now(), now()))
    with transaction() as conn:
        notify_employee(conn, department_id, "audio_preparation", "Audio preparation completed" if failures == 0 else "Audio preparation needs retry", f"{len(fields)*2-failures} ready, {failures} failed", f"/employee/forms/{form_id}/review")


@app.post("/api/employee/forms/{form_id}/publish")
async def publish_form(form_id: int, data: PublishRequest, background: BackgroundTasks, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    require_csrf(request)
    if not data.confirmed:
        raise HTTPException(400, "Confirm that the explanations match the source")
    with transaction() as conn:
        found = _employee_form(conn, form_id, who["department_id"])
        if found["status"] != "draft":
            raise HTTPException(409, "Only a reviewed draft can be published")
        count = conn.execute("SELECT COUNT(*) FROM fields WHERE version_id=?", (found["current_version_id"],)).fetchone()[0]
        if not count:
            raise HTTPException(422, "Add at least one reviewed field")
        unresolved = conn.execute("SELECT COUNT(*) FROM fields WHERE version_id=? AND needs_review=1", (found["current_version_id"],)).fetchone()[0]
        if unresolved:
            raise HTTPException(422, "Clear every field review flag before publishing")
        timestamp = now()
        conn.execute("UPDATE form_versions SET status='published',reviewed_by=?,reviewed_at=?,published_at=?,immutable=1 WHERE id=?", (who["id"], timestamp, timestamp, found["current_version_id"]))
        conn.execute("UPDATE forms SET status='published',updated_at=? WHERE id=?", (timestamp, form_id))
        notify_employee(conn, who["department_id"], "form_published", "Form published", found["title"], f"/employee/forms/{form_id}/review")
        audit(conn, "employee", str(who["id"]), "form_published", "form", str(form_id))
        version_id = found["current_version_id"]
    background.add_task(pre_generate_audio, form_id, version_id, who["department_id"])
    return {"ok": True, "audio": "queued"}


@app.post("/api/employee/forms/{form_id}/archive")
def archive_form(form_id: int, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, bool]:
    require_csrf(request)
    with transaction() as conn:
        found = _employee_form(conn, form_id, who["department_id"])
        conn.execute("UPDATE forms SET status='archived',updated_at=? WHERE id=?", (now(), form_id))
        conn.execute("UPDATE form_versions SET status='archived' WHERE id=?", (found["current_version_id"],))
        audit(conn, "employee", str(who["id"]), "form_archived", "form", str(form_id))
    return {"ok": True}


@app.get("/api/citizen/dashboard")
def citizen_dashboard(request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    with connect() as conn:
        metrics = {
            "available": conn.execute("SELECT COUNT(*) FROM forms WHERE status='published'").fetchone()[0],
            "drafts": conn.execute("SELECT COUNT(*) FROM fill_sessions WHERE citizen_id=? AND status='draft'", (who["id"],)).fetchone()[0],
            "completed": conn.execute("SELECT COUNT(*) FROM fill_sessions WHERE citizen_id=? AND status='completed'", (who["id"],)).fetchone()[0],
            "open_complaints": conn.execute("SELECT COUNT(*) FROM complaints WHERE citizen_id=? AND status IN ('raised','in_review')", (who["id"],)).fetchone()[0],
        }
        drafts = rows(conn, "SELECT s.id,s.updated_at,s.current_position,f.title,(SELECT COUNT(*) FROM fields x WHERE x.version_id=s.version_id) total,(SELECT COUNT(*) FROM answers a WHERE a.fill_session_id=s.id AND a.confirmed=1) confirmed FROM fill_sessions s JOIN forms f ON f.id=s.form_id WHERE s.citizen_id=? AND s.status='draft' ORDER BY s.updated_at DESC LIMIT 5", (who["id"],))
        completed = rows(conn, "SELECT s.id,s.completed_at,f.title FROM fill_sessions s JOIN forms f ON f.id=s.form_id WHERE s.citizen_id=? AND s.status='completed' ORDER BY s.completed_at DESC LIMIT 5", (who["id"],))
        complaints = rows(conn, "SELECT id,reference,status,updated_at,description FROM complaints WHERE citizen_id=? ORDER BY updated_at DESC LIMIT 3", (who["id"],))
    return {"profile": who, "metrics": metrics, "drafts": drafts, "completed": completed, "complaints": complaints}


@app.get("/api/citizen/forms")
def citizen_forms(request: Request, q: str = "", department: str = "", who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    clauses = ["f.status='published'"]
    params: list[Any] = []
    if q:
        clauses.append("(f.title LIKE ? OR v.purpose_hi LIKE ? OR v.purpose_en LIKE ?)")
        params.extend([f"%{q[:100]}%"] * 3)
    if department:
        clauses.append("d.name=?")
        params.append(department[:120])
    with connect() as conn:
        found = rows(conn, f"SELECT f.id,f.title,f.category,f.demo,d.name department,v.version,v.purpose_hi,v.purpose_en,v.reviewed_at,e.official_name reviewer,(SELECT COUNT(*) FROM fields x WHERE x.version_id=f.current_version_id) fields_count,(SELECT id FROM fill_sessions s WHERE s.form_id=f.id AND s.citizen_id=? AND s.status='draft' LIMIT 1) resume_id FROM forms f JOIN departments d ON d.id=f.department_id JOIN form_versions v ON v.id=f.current_version_id LEFT JOIN employees e ON e.id=v.reviewed_by WHERE {' AND '.join(clauses)} ORDER BY f.demo DESC,f.title", tuple([who["id"]] + params))
        departments = [r[0] for r in conn.execute("SELECT DISTINCT d.name FROM forms f JOIN departments d ON d.id=f.department_id WHERE f.status='published' ORDER BY d.name")]
    return {"forms": found, "departments": departments}


@app.get("/api/citizen/forms/{form_id}")
def citizen_form_overview(form_id: int, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    with connect() as conn:
        found = row(conn, "SELECT f.id,f.title,f.category,f.demo,f.source_name,d.name department,v.id version_id,v.version,v.purpose_hi,v.purpose_en,v.eligibility,v.fees_deadlines,v.supporting_documents,v.reviewed_at,e.official_name reviewer,(SELECT COUNT(*) FROM fields x WHERE x.version_id=v.id) fields_count FROM forms f JOIN departments d ON d.id=f.department_id JOIN form_versions v ON v.id=f.current_version_id LEFT JOIN employees e ON e.id=v.reviewed_by WHERE f.id=? AND f.status='published'", (form_id,))
    if not found:
        raise HTTPException(404, "Published form not found")
    return serialize_form(found)


@app.get("/api/citizen/forms/{form_id}/source")
def citizen_form_source(form_id: int, request: Request, who: dict[str, Any] = Depends(citizen)) -> FileResponse:
    with connect() as conn:
        found = row(conn, "SELECT source_path,source_name,source_mime FROM forms WHERE id=? AND status='published'", (form_id,))
    if not found:
        raise HTTPException(404, "Published form not found")
    path = Path(found["source_path"] or "").resolve()
    allowed = {settings.upload_dir.resolve(), (ROOT / "assets").resolve()}
    if not path.exists() or not any(base == path.parent or base in path.parents for base in allowed):
        raise HTTPException(404, "Source file unavailable")
    return FileResponse(path, media_type=found["source_mime"], filename=found["source_name"])


@app.post("/api/citizen/forms/{form_id}/start")
def start_fill(form_id: int, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, str]:
    require_csrf(request)
    with transaction() as conn:
        existing = row(conn, "SELECT id FROM fill_sessions WHERE citizen_id=? AND form_id=? AND status='draft' ORDER BY updated_at DESC LIMIT 1", (who["id"], form_id))
        if existing:
            return {"session_id": existing["id"]}
        form = row(conn, "SELECT id,current_version_id FROM forms WHERE id=? AND status='published'", (form_id,))
        if not form:
            raise HTTPException(404, "Published form not found")
        session_id = str(uuid.uuid4())
        conn.execute("INSERT INTO fill_sessions(id,citizen_id,form_id,version_id,status,created_at,updated_at) VALUES(?,?,?,?,'draft',?,?)", (session_id, who["id"], form_id, form["current_version_id"], now(), now()))
        audit(conn, "citizen", who["id"], "fill_started", "fill_session", session_id)
    return {"session_id": session_id}


def _owned_fill(conn: sqlite3.Connection, session_id: str, citizen_id: str) -> dict[str, Any]:
    found = row(conn, "SELECT s.*,f.title,f.demo,v.version FROM fill_sessions s JOIN forms f ON f.id=s.form_id JOIN form_versions v ON v.id=s.version_id WHERE s.id=? AND s.citizen_id=?", (session_id, citizen_id))
    if not found:
        raise HTTPException(404, "Draft not found")
    return found


@app.get("/api/citizen/fill/{session_id}")
def fill_detail(session_id: str, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    with connect() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        fields = [serialize_form(x) for x in rows(conn, "SELECT x.*,a.value,a.confirmed FROM fields x LEFT JOIN answers a ON a.field_id=x.id AND a.fill_session_id=? WHERE x.version_id=? ORDER BY x.position", (session_id, fill["version_id"]))]
        messages = rows(conn, "SELECT field_id,role,content,created_at FROM messages WHERE fill_session_id=? ORDER BY id DESC LIMIT 12", (session_id,))[::-1]
    return {"fill": fill, "fields": fields, "messages": messages}


@app.put("/api/citizen/fill/{session_id}/fields/{field_id}")
def save_answer(session_id: str, field_id: int, data: AnswerRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    with transaction() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        if fill["status"] != "draft":
            raise HTTPException(409, "Completed preparation cannot be changed")
        field = row(conn, "SELECT * FROM fields WHERE id=? AND version_id=?", (field_id, fill["version_id"]))
        if not field:
            raise HTTPException(404, "Field not found")
        valid, normalized, message = validate_value(data.value, field)
        if not valid:
            return {"valid": False, "message": message, "value": normalized}
        timestamp = now()
        conn.execute("INSERT INTO answers(fill_session_id,field_id,value,confirmed,created_at,updated_at) VALUES(?,?,?,0,?,?) ON CONFLICT(fill_session_id,field_id) DO UPDATE SET value=excluded.value,confirmed=0,updated_at=excluded.updated_at", (session_id, field_id, normalized, timestamp, timestamp))
        conn.execute("UPDATE fill_sessions SET current_position=?,updated_at=? WHERE id=?", (field["position"], timestamp, session_id))
    return {"valid": True, "pending": True, "readback": f"I wrote {mask_value(normalized, field)}. Is this correct?", "sensitive": is_sensitive(field)}


@app.post("/api/citizen/fill/{session_id}/fields/{field_id}/confirm")
def confirm_answer(session_id: str, field_id: int, data: ConfirmRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    with transaction() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        field = row(conn, "SELECT * FROM fields WHERE id=? AND version_id=?", (field_id, fill["version_id"]))
        answer = row(conn, "SELECT * FROM answers WHERE fill_session_id=? AND field_id=?", (session_id, field_id))
        if not field or not answer:
            raise HTTPException(404, "Pending answer not found")
        conn.execute("UPDATE answers SET confirmed=?,updated_at=? WHERE id=?", (1 if data.confirmed else 0, now(), answer["id"]))
        if not data.confirmed:
            conn.execute("UPDATE answers SET value='' WHERE id=?", (answer["id"],))
        next_position = field["position"] + 1 if data.confirmed else field["position"]
        total = conn.execute("SELECT COUNT(*) FROM fields WHERE version_id=?", (fill["version_id"],)).fetchone()[0]
        conn.execute("UPDATE fill_sessions SET current_position=?,updated_at=? WHERE id=?", (min(next_position, total), now(), session_id))
    return {"confirmed": data.confirmed, "next_position": min(next_position, total)}


def deterministic_answer(question: str, field: dict[str, Any], language: str) -> dict[str, Any] | None:
    lowered = question.casefold()
    intent = command_intent(question)
    if intent in {"repeat", "simpler"} or any(x in lowered for x in ("kya bhar", "what should i", "what do i", "samjha", "explain this", "क्या भर")):
        text = field["explanation_hi"] if language == "hi" else field["explanation_en"]
        return {"answer_text": text, "intent": intent or "explain", "needs_staff_review": False}
    if any(x in lowered for x in ("example", "udaharan", "उदाहरण")):
        return {"answer_text": field["example"] or ("इस फॉर्म में उदाहरण नहीं दिया गया है।" if language == "hi" else "This form does not provide an example."), "intent": "example", "needs_staff_review": False}
    if any(x in lowered for x in ("where", "kahan", "kahaan", "कहाँ", "find")):
        return {"answer_text": field["where_to_find"] or ("इस फॉर्म में यह जानकारी नहीं दी गई है।" if language == "hi" else "The form does not say where to find this value."), "intent": "where_to_find", "needs_staff_review": False}
    return None


@app.post("/api/citizen/fill/{session_id}/question")
async def ask_question(session_id: str, data: QuestionRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    limiter.check(f"question:{who['id']}", 20, 60)
    with connect() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        field = row(conn, "SELECT * FROM fields WHERE version_id=? AND id=?", (fill["version_id"], data.field_id)) if data.field_id else row(conn, "SELECT * FROM fields WHERE version_id=? AND position=?", (fill["version_id"], fill["current_position"]))
    if not field:
        raise HTTPException(404, "Current field not found")
    language = data.language or who["language"]
    command = command_intent(data.text)
    answer = None
    mode = "reviewed_guidance"
    navigate_position = None
    if command in {"next", "back", "skip", "yes", "no", "help", "pause", "resume", "complaint", "read_form"}:
        with transaction() as conn:
            current_answer = row(conn, "SELECT id,value,confirmed FROM answers WHERE fill_session_id=? AND field_id=?", (session_id, field["id"]))
            total = conn.execute("SELECT COUNT(*) FROM fields WHERE version_id=?", (fill["version_id"],)).fetchone()[0]
            if command == "back":
                navigate_position = max(1, field["position"] - 1)
                text = "Pichhle field par ja rahe hain." if language == "hi" else "Going back to the previous field."
            elif command in {"next", "skip"}:
                if field["required"] and not (current_answer and current_answer["confirmed"]):
                    text = "Yeh required field hai. Aap draft save karke bahar ja sakte hain, lekin ise chup-chaap skip nahi kiya ja sakta." if language == "hi" else "This field is required. You can save the draft, but it cannot be silently skipped."
                else:
                    navigate_position = min(total, field["position"] + 1)
                    text = "Agle field par ja rahe hain." if language == "hi" else "Going to the next field."
            elif command == "yes":
                if current_answer and current_answer["value"]:
                    conn.execute("UPDATE answers SET confirmed=1,updated_at=? WHERE id=?", (now(), current_answer["id"]))
                    navigate_position = min(total, field["position"] + 1)
                    text = "Jawab confirm ho gaya." if language == "hi" else "The answer is confirmed."
                else:
                    text = "Confirm karne ke liye pehle pending answer save kijiye." if language == "hi" else "Save a pending answer before confirming it."
            elif command == "no":
                if current_answer:
                    conn.execute("UPDATE answers SET value='',confirmed=0,updated_at=? WHERE id=?", (now(), current_answer["id"]))
                text = "Theek hai, answer ko dobara type ya dictate kijiye." if language == "hi" else "Okay, type or dictate the answer again."
            elif command == "complaint":
                text = "Neeche Report a problem button se editable FormSaathi ticket banaiye." if language == "hi" else "Use the Report a problem button below to create an editable FormSaathi ticket."
            elif command == "read_form":
                text = field["explanation_hi"] if language == "hi" else field["explanation_en"]
            elif command == "pause":
                text = "Draft safe hai. Jab chahein Save and exit use kijiye." if language == "hi" else "Your draft is safe. Use Save and exit whenever you want."
            elif command == "resume":
                text = "Isi field se jaari rakhte hain." if language == "hi" else "Continuing from this field."
            else:
                text = "Aap explanation, example, where-to-find, back, next, ya complaint keh sakte hain." if language == "hi" else "You can ask for an explanation, example, where to find it, back, next, or complaint."
            if navigate_position:
                conn.execute("UPDATE fill_sessions SET current_position=?,updated_at=? WHERE id=?", (navigate_position, now(), session_id))
        answer = {"answer_text": text, "intent": command, "needs_staff_review": False}
        mode = "deterministic_command"
    if answer is None:
        answer = deterministic_answer(data.text, field, language)
    if answer is None:
        if looks_like_prompt_injection(data.text):
            answer = {"answer_text": "I can only help with this reviewed form field.", "intent": "out_of_scope", "needs_staff_review": True}
            mode = "safety_rule"
        elif not settings.llm_ready:
            answer = {"answer_text": "AI API key needed for questions beyond the reviewed guidance. You can still fill this field manually.", "intent": "ai_required", "needs_staff_review": True}
            mode = "ai_unavailable"
        else:
            context = {"form_title": fill["title"], "field": {k: field[k] for k in ("id", "original_label", "explanation_hi", "explanation_en", "example", "where_to_find", "source_page", "source_excerpt")}}
            try:
                result = await llm.answer(data.text, context)
                if result.referenced_field_id not in {None, field["id"]} or result.source_page not in {None, field["source_page"]}:
                    raise LLMUnavailable("Invalid source reference")
                answer = result.model_dump()
                mode = "ai_grounded"
            except LLMUnavailable:
                answer = {"answer_text": "AI assistance is temporarily unavailable. Your draft is safe; try again or use the reviewed guidance.", "intent": "ai_error", "needs_staff_review": True}
                mode = "ai_error"
    answer.update({"lang": language, "referenced_field_id": field["id"], "source_page": field["source_page"], "mode": mode, "navigate_position": navigate_position})
    with transaction() as conn:
        status_value = "open" if answer.get("needs_staff_review") else "resolved"
        conn.execute("INSERT INTO inquiries(fill_session_id,field_id,question,answer,status,needs_staff_review,created_at) VALUES(?,?,?,?,?,?,?)", (session_id, field["id"], data.text, answer["answer_text"], status_value, 1 if answer.get("needs_staff_review") else 0, now()))
        conn.execute("INSERT INTO messages(fill_session_id,field_id,role,content,created_at) VALUES(?,?, 'citizen',?,?)", (session_id, field["id"], data.text, now()))
        conn.execute("INSERT INTO messages(fill_session_id,field_id,role,content,created_at) VALUES(?,?, 'assistant',?,?)", (session_id, field["id"], answer["answer_text"], now()))
    return answer


@app.get("/api/citizen/fill/{session_id}/review")
def fill_review(session_id: str, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    with connect() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        answers = rows(conn, "SELECT x.id field_id,x.position,x.original_label,x.required,x.sensitive,a.value,a.confirmed FROM fields x LEFT JOIN answers a ON a.field_id=x.id AND a.fill_session_id=? WHERE x.version_id=? ORDER BY x.position", (session_id, fill["version_id"]))
    for item in answers:
        item["display_value"] = mask_value(item.get("value") or "", item) if item.get("sensitive") else item.get("value")
    missing = [x["original_label"] for x in answers if x["required"] and not x.get("confirmed")]
    return {"fill": fill, "answers": answers, "missing_required": missing}


@app.post("/api/citizen/fill/{session_id}/complete")
def complete_fill(session_id: str, data: ConfirmRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    if not data.confirmed:
        raise HTTPException(400, "Confirm the review before completing")
    with transaction() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        missing = conn.execute("SELECT COUNT(*) FROM fields x LEFT JOIN answers a ON a.field_id=x.id AND a.fill_session_id=? AND a.confirmed=1 WHERE x.version_id=? AND x.required=1 AND a.id IS NULL", (session_id, fill["version_id"])).fetchone()[0]
        if missing:
            raise HTTPException(422, "Complete all required fields first")
        if fill["status"] == "draft":
            timestamp = now()
            conn.execute("UPDATE fill_sessions SET status='completed',completed_at=?,updated_at=? WHERE id=?", (timestamp, timestamp, session_id))
            audit(conn, "citizen", who["id"], "preparation_completed", "fill_session", session_id)
    return {"ok": True, "completed_at": fill.get("completed_at") or now()}


@app.delete("/api/citizen/fill/{session_id}")
def delete_draft(session_id: str, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, bool]:
    require_csrf(request)
    with transaction() as conn:
        fill = _owned_fill(conn, session_id, who["id"])
        if fill["status"] != "draft":
            raise HTTPException(409, "Completed preparations are retained for review")
        conn.execute("DELETE FROM fill_sessions WHERE id=?", (session_id,))
        audit(conn, "citizen", who["id"], "draft_deleted", "fill_session", session_id)
    return {"ok": True}


@app.post("/api/citizen/complaints")
def create_complaint(data: ComplaintCreate, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    limiter.check(f"complaint:{who['id']}", 8, 300)
    with transaction() as conn:
        form = row(conn, "SELECT id,department_id,current_version_id FROM forms WHERE id=? AND status IN ('published','archived')", (data.form_id,)) if data.form_id else row(conn, "SELECT id,department_id,current_version_id FROM forms WHERE status='published' ORDER BY id LIMIT 1")
        if not form:
            raise HTTPException(422, "Select an available form")
        if data.field_id and not row(conn, "SELECT id FROM fields WHERE id=? AND version_id=?", (data.field_id, form["current_version_id"])):
            raise HTTPException(422, "Field does not belong to this form")
        cur = conn.execute("INSERT INTO complaints(reference,citizen_id,department_id,form_id,field_id,category,description,status,created_at,updated_at) VALUES('',?,?,?,?,?,?,'raised',?,?)", (who["id"], form["department_id"], form["id"], data.field_id, data.category, data.description, now(), now()))
        complaint_id = cur.lastrowid
        reference = complaint_reference(complaint_id)
        conn.execute("UPDATE complaints SET reference=? WHERE id=?", (reference, complaint_id))
        conn.execute("INSERT INTO complaint_events(complaint_id,actor_role,actor_id,event_type,note,created_at) VALUES(?, 'citizen',?,'raised',?,?)", (complaint_id, who["id"], data.description, now()))
        notify_employee(conn, form["department_id"], "complaint_raised", "New FormSaathi complaint", reference, f"/employee/complaints/{complaint_id}")
        audit(conn, "citizen", who["id"], "complaint_raised", "complaint", str(complaint_id))
    return {"id": complaint_id, "reference": reference, "status": "raised", "notice": "This is a FormSaathi support ticket, not an official government grievance."}


@app.get("/api/citizen/complaints")
def citizen_complaints(request: Request, status_filter: str = "", who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    clause, params = "c.citizen_id=?", [who["id"]]
    if status_filter in {"raised", "in_review", "resolved", "auto_resolved"}:
        clause += " AND c.status=?"
        params.append(status_filter)
    with connect() as conn:
        found = rows(conn, f"SELECT c.id,c.reference,c.category,c.description,c.status,c.employee_response,c.created_at,c.updated_at,f.title form_title,x.original_label field_label FROM complaints c LEFT JOIN forms f ON f.id=c.form_id LEFT JOIN fields x ON x.id=c.field_id WHERE {clause} ORDER BY c.updated_at DESC", tuple(params))
    return {"complaints": found}


def _citizen_complaint(conn: sqlite3.Connection, complaint_id: int, citizen_id: str) -> dict[str, Any]:
    found = row(conn, "SELECT c.*,f.title form_title,x.original_label field_label FROM complaints c LEFT JOIN forms f ON f.id=c.form_id LEFT JOIN fields x ON x.id=c.field_id WHERE c.id=? AND c.citizen_id=?", (complaint_id, citizen_id))
    if not found:
        raise HTTPException(404, "Complaint not found")
    return found


@app.get("/api/citizen/complaints/{complaint_id}")
def citizen_complaint_detail(complaint_id: int, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    with connect() as conn:
        found = _citizen_complaint(conn, complaint_id, who["id"])
        found["events"] = rows(conn, "SELECT actor_role,event_type,note,created_at FROM complaint_events WHERE complaint_id=? ORDER BY id", (complaint_id,))
    return found


@app.post("/api/citizen/complaints/{complaint_id}/auto-resolve")
def auto_resolve_complaint(complaint_id: int, data: ConfirmRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, Any]:
    require_csrf(request)
    if not data.confirmed:
        raise HTTPException(400, "Only explicit confirmation can resolve the ticket")
    with transaction() as conn:
        found = _citizen_complaint(conn, complaint_id, who["id"])
        if found["category"] not in {"form_confusion", "technical_issue"}:
            raise HTTPException(409, "This issue requires employee review")
        if not found["field_id"]:
            raise HTTPException(409, "Verified field guidance is required for automatic resolution")
        field = row(conn, "SELECT explanation_hi,source_page,original_label FROM fields WHERE id=? AND needs_review=0", (found["field_id"],))
        if not field:
            raise HTTPException(409, "Reviewed guidance is unavailable")
        answer = field["explanation_hi"]
        timestamp = now()
        conn.execute("UPDATE complaints SET status='auto_resolved',resolution_type='automatic',employee_response=?,resolved_at=?,updated_at=? WHERE id=?", (answer, timestamp, timestamp, complaint_id))
        conn.execute("INSERT INTO complaint_events(complaint_id,actor_role,actor_id,event_type,note,created_at) VALUES(?, 'citizen',?,'auto_resolved_confirmed',?,?)", (complaint_id, who["id"], f"Confirmed solved by reviewed guidance: {field['original_label']}, page {field['source_page']}", timestamp))
        notify_employee(conn, found["department_id"], "complaint_auto_resolved", "Complaint resolved with confirmed guidance", found["reference"], f"/employee/complaints/{complaint_id}")
    return {"ok": True, "status": "auto_resolved", "answer": answer}


@app.post("/api/citizen/complaints/{complaint_id}/reopen")
def citizen_reopen(complaint_id: int, data: AnswerRequest, request: Request, who: dict[str, Any] = Depends(citizen)) -> dict[str, bool]:
    require_csrf(request)
    with transaction() as conn:
        found = _citizen_complaint(conn, complaint_id, who["id"])
        if found["status"] not in {"resolved", "auto_resolved"}:
            raise HTTPException(409, "Only a resolved complaint can be reopened")
        conn.execute("UPDATE complaints SET status='raised',resolution_type=NULL,resolved_at=NULL,updated_at=? WHERE id=?", (now(), complaint_id))
        conn.execute("INSERT INTO complaint_events(complaint_id,actor_role,actor_id,event_type,note,created_at) VALUES(?, 'citizen',?,'reopened',?,?)", (complaint_id, who["id"], data.value, now()))
        notify_employee(conn, found["department_id"], "complaint_reopened", "Complaint reopened", found["reference"], f"/employee/complaints/{complaint_id}")
    return {"ok": True}


@app.get("/api/employee/complaints")
def employee_complaints(request: Request, status_filter: str = "", q: str = "", who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    clauses, params = ["c.department_id=?"], [who["department_id"]]
    if status_filter in {"raised", "in_review", "resolved", "auto_resolved"}:
        clauses.append("c.status=?")
        params.append(status_filter)
    if q:
        clauses.append("(c.reference LIKE ? OR c.description LIKE ?)")
        params.extend([f"%{q[:100]}%"] * 2)
    with connect() as conn:
        found = rows(conn, f"SELECT c.id,c.reference,c.category,c.description,c.status,c.created_at,c.updated_at,c.assigned_to,f.title form_title,x.original_label field_label,e.official_name assignee FROM complaints c LEFT JOIN forms f ON f.id=c.form_id LEFT JOIN fields x ON x.id=c.field_id LEFT JOIN employees e ON e.id=c.assigned_to WHERE {' AND '.join(clauses)} ORDER BY c.updated_at DESC", tuple(params))
    return {"complaints": found}


def _employee_complaint(conn: sqlite3.Connection, complaint_id: int, department_id: int) -> dict[str, Any]:
    found = row(conn, "SELECT c.*,f.title form_title,x.original_label field_label,x.source_page,x.source_excerpt,e.official_name assignee FROM complaints c LEFT JOIN forms f ON f.id=c.form_id LEFT JOIN fields x ON x.id=c.field_id LEFT JOIN employees e ON e.id=c.assigned_to WHERE c.id=? AND c.department_id=?", (complaint_id, department_id))
    if not found:
        raise HTTPException(404, "Complaint not found")
    return found


@app.get("/api/employee/complaints/{complaint_id}")
def employee_complaint_detail(complaint_id: int, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    with connect() as conn:
        found = _employee_complaint(conn, complaint_id, who["department_id"])
        found["events"] = rows(conn, "SELECT actor_role,event_type,note,created_at FROM complaint_events WHERE complaint_id=? ORDER BY id", (complaint_id,))
    return found


@app.post("/api/employee/complaints/{complaint_id}")
def employee_complaint_update(complaint_id: int, data: ComplaintUpdate, request: Request, who: dict[str, Any] = Depends(employee)) -> dict[str, Any]:
    require_csrf(request)
    with transaction() as conn:
        found = _employee_complaint(conn, complaint_id, who["department_id"])
        timestamp = now()
        if data.action == "claim":
            status_value, event = "in_review", "claimed"
            conn.execute("UPDATE complaints SET assigned_to=?,status=?,updated_at=? WHERE id=?", (who["id"], status_value, timestamp, complaint_id))
        elif data.action in {"in_review", "request_clarification"}:
            status_value, event = "in_review", data.action
            conn.execute("UPDATE complaints SET status=?,assigned_to=COALESCE(assigned_to,?),employee_response=?,internal_note=?,updated_at=? WHERE id=?", (status_value, who["id"], data.response or found["employee_response"], data.note or found["internal_note"], timestamp, complaint_id))
        elif data.action == "resolve":
            if not data.note.strip():
                raise HTTPException(422, "A documented resolution reason is required")
            status_value, event = "resolved", "resolved"
            conn.execute("UPDATE complaints SET status='resolved',assigned_to=?,employee_response=?,internal_note=?,resolution_type='manual',resolved_by=?,resolved_at=?,updated_at=? WHERE id=?", (who["id"], data.response, data.note, who["id"], timestamp, timestamp, complaint_id))
        elif data.action == "reopen":
            if not data.note.strip():
                raise HTTPException(422, "A reason is required to reopen")
            status_value, event = "in_review", "reopened"
            conn.execute("UPDATE complaints SET status='in_review',resolution_type=NULL,resolved_at=NULL,internal_note=?,updated_at=? WHERE id=?", (data.note, timestamp, complaint_id))
        conn.execute("INSERT INTO complaint_events(complaint_id,actor_role,actor_id,event_type,note,created_at) VALUES(?, 'employee',?,?,?,?)", (complaint_id, str(who["id"]), event, data.response or data.note, timestamp))
        notify_citizen(conn, found["citizen_id"], "complaint_updated", f"Complaint {found['reference']} updated", data.response or status_value.replace("_", " "), f"/citizen/complaints/{complaint_id}")
        audit(conn, "employee", str(who["id"]), f"complaint_{event}", "complaint", str(complaint_id))
    return {"ok": True, "status": status_value}


@app.get("/api/notifications")
def notifications(request: Request) -> dict[str, Any]:
    role = request.session.get("role")
    with connect() as conn:
        if role == "employee":
            who = employee(request)
            found = rows(conn, "SELECT id,kind,title,body,link,read_at,created_at FROM notifications WHERE employee_id=? AND department_id=? ORDER BY id DESC LIMIT 50", (who["id"], who["department_id"]))
        elif role == "citizen":
            who = citizen(request)
            found = rows(conn, "SELECT id,kind,title,body,link,read_at,created_at FROM notifications WHERE citizen_id=? ORDER BY id DESC LIMIT 50", (who["id"],))
        else:
            raise HTTPException(401, "Sign-in required")
    return {"notifications": found, "unread": sum(1 for item in found if not item["read_at"])}


@app.post("/api/notifications/read")
def mark_notifications(request: Request, notification_id: int | None = Body(default=None, embed=True)) -> dict[str, bool]:
    require_csrf(request)
    role = request.session.get("role")
    with transaction() as conn:
        if role == "employee":
            who = employee(request)
            sql, params = "UPDATE notifications SET read_at=? WHERE employee_id=? AND department_id=?", [now(), who["id"], who["department_id"]]
        elif role == "citizen":
            who = citizen(request)
            sql, params = "UPDATE notifications SET read_at=? WHERE citizen_id=?", [now(), who["id"]]
        else:
            raise HTTPException(401, "Sign-in required")
        if notification_id is not None:
            sql += " AND id=?"
            params.append(notification_id)
        conn.execute(sql, tuple(params))
    return {"ok": True}


@app.post("/api/tts/synthesize")
async def synthesize(request: Request, payload: dict[str, Any] = Body(...)) -> Response:
    if request.session.get("role") not in {"citizen", "employee"}:
        raise HTTPException(401, "Sign-in required")
    require_csrf(request)
    text = " ".join(str(payload.get("text", "")).split())
    language = str(payload.get("language", settings.tts_lang_default))
    personalized = bool(payload.get("personalized", False))
    if not text or len(text) > 600:
        raise HTTPException(422, "Voice text must be between 1 and 600 characters")
    if language not in {"hi", "en"}:
        raise HTTPException(422, "Maya language is not supported in this prototype")
    limiter.check(f"tts:{request.session.get('citizen_id') or request.session.get('employee_id')}", 20, 60)
    key = cache_key(text, language, settings.tts_voice, "maya2-gguf-afbf9e5")
    cached = settings.audio_dir / f"{key}.wav"
    if not personalized and cached.exists():
        return FileResponse(cached, media_type="audio/wav", headers={"X-FormSaathi-Cache": "hit"})
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            upstream = await client.post(f"{settings.tts_url}/synthesize", json={"text": text, "language": language, "voice": settings.tts_voice})
        if upstream.status_code != 200:
            raise HTTPException(503, "Maya voice is not ready. Text remains available; retry later.")
    except httpx.HTTPError:
        raise HTTPException(503, "Maya voice is unavailable. Text remains available; retry later.")
    if not personalized:
        cached.write_bytes(upstream.content)
    return Response(upstream.content, media_type="audio/wav", headers={"X-FormSaathi-Cache": "miss", "Cache-Control": "no-store" if personalized else "private, max-age=86400"})


@app.get("/{path:path}")
def spa(path: str) -> FileResponse:
    if path.startswith("api/"):
        raise HTTPException(404, "API route not found")
    return FileResponse(ROOT / "app" / "static" / "index.html")
