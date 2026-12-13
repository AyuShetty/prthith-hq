"""FastAPI application for NEONMD // PRTHITH.OS AI Battlestation & HackMD Workspace."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from app.brain import chat as brain_chat
from app.brain import get_active_llm_status, parse_image_data_url
from app.db import (
    _is_postgres,
    add_feedback,
    add_mailbox_message,
    advance_or_complete_reminder,
    clear_messages,
    count_unread_mailbox,
    create_dsa,
    create_note,
    create_reminder,
    create_task,
    delete_dsa,
    delete_note,
    delete_reminder,
    delete_task,
    get_conn,
    get_due_reminders,
    get_messages,
    get_meta,
    get_note,
    get_stats,
    init_db,
    list_dsa,
    list_feedback,
    list_focus_sessions,
    list_mailbox,
    list_notes,
    list_reminders,
    list_tasks,
    load_env_file,
    log_focus_session,
    mark_mailbox_read,
    set_meta,
    update_dsa,
    update_note,
    update_reminder,
    update_task,
)
from app.notifications import send_feedback_whatsapp_alert
import app.telegram_handler as telegram_handler
from app.telegram_handler import (
    DEFAULT_PUBLIC_URL,
    _tg_call,
    handle_message as handle_telegram_message,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_env_file()
    init_db()
    yield


app = FastAPI(
    title="NEONMD // PRTHITH.OS",
    description="Personalized AI Battlestation, HackMD Workspace, Checklist, Reminders & Focus Quest Synced with Telegram",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --- Schemas ---


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=6000)
    source: Literal["web", "telegram"] = "web"
    image_data: str | None = Field(default=None, max_length=15_000_000)


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    category: Literal["Work", "Gaming", "Study", "Personal", "Side-Quest"] = "Study"
    due_date: str | None = None
    scheduled_date: str | None = None
    status: Literal["pending", "done", "missed"] = "pending"
    priority: Literal["high", "medium", "low"] = "medium"
    notes: str = ""


class TaskUpdate(BaseModel):
    title: str | None = None
    category: Literal["Work", "Gaming", "Study", "Personal", "Side-Quest"] | None = None
    due_date: str | None = None
    scheduled_date: str | None = None
    status: Literal["pending", "done", "missed"] | None = None
    priority: Literal["high", "medium", "low"] | None = None
    notes: str | None = None


class ReminderCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    remind_at: str = Field(..., min_length=1, max_length=100)
    repeat_rule: Literal["once", "daily", "weekly"] = "once"
    status: Literal["active", "done", "snoozed"] = "active"
    notes: str = ""


class ReminderUpdate(BaseModel):
    title: str | None = None
    remind_at: str | None = None
    repeat_rule: Literal["once", "daily", "weekly"] | None = None
    status: Literal["active", "done", "snoozed"] | None = None
    notes: str | None = None


class ReminderPrefUpdate(BaseModel):
    preference: str = Field(..., min_length=1, max_length=300)


class NoteCreate(BaseModel):
    title: str = Field(default="Untitled Note", max_length=300)
    content: str = Field(default="", max_length=100000)
    tags: str = Field(default="", max_length=300)
    pinned: bool = False


class NoteUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    content: str | None = Field(default=None, max_length=100000)
    tags: str | None = Field(default=None, max_length=300)
    pinned: bool | None = None


class FocusCreate(BaseModel):
    label: str = Field(default="Deep Focus Quest", max_length=200)
    duration_mins: int = Field(..., ge=1, le=240)


class MailboxCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    body: str = Field(..., min_length=1, max_length=6000)
    sender: str = Field(default="Ayush", max_length=60)


class FeedbackCreate(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    source: str = Field(default="web", max_length=40)


class SetWebhookRequest(BaseModel):
    webhook_url: str | None = None


class DsaCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    platform: str = Field(default="LeetCode", max_length=60)
    difficulty: Literal["Easy", "Medium", "Hard"] = "Medium"
    topic: str = Field(default="Arrays", max_length=100)
    url: str = Field(default="", max_length=500)
    status: Literal["todo", "solved", "review"] = "todo"
    notes: str = Field(default="", max_length=4000)


class DsaUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    platform: str | None = Field(default=None, max_length=60)
    difficulty: Literal["Easy", "Medium", "Hard"] | None = None
    topic: str | None = Field(default=None, max_length=100)
    url: str | None = Field(default=None, max_length=500)
    status: Literal["todo", "solved", "review"] | None = None
    notes: str | None = Field(default=None, max_length=4000)


# --- Middleware & Core Routes ---


@app.middleware("http")
async def add_no_store_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
async def serve_home() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(str(index_path), headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon():
    from fastapi.responses import Response

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#05060A"/>'
        '<path d="M36 6L14 36h15l-3 22 24-32H35l1-20z" fill="#00D4FF"/>'
        '</svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/health")
def health_check() -> dict[str, Any]:
    load_env_file()
    init_db()
    db_ok = False
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
            db_ok = True
    except Exception:
        db_ok = False

    llm = get_active_llm_status()
    return {
        "status": "ok" if db_ok else "degraded",
        "db": "connected" if db_ok else "error",
        "db_backend": "postgres" if _is_postgres() else "sqlite",
        "openai_configured": llm["openai_configured"],
        "gemini_configured": llm["gemini_configured"],
        "active_llm_provider": llm["active_provider"],
        "model": llm["model"],
        "telegram_configured": bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()),
    }


@app.get("/api/stats")
def api_stats() -> dict[str, Any]:
    init_db()
    return {
        "stats": get_stats(),
        "llm": get_active_llm_status(),
    }


# --- Chat Endpoints ---


@app.get("/api/chat/history")
def api_chat_history(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    init_db()
    return {
        "messages": get_messages(limit=limit),
        "llm": get_active_llm_status(),
    }


@app.post("/api/chat")
def api_chat(req: ChatRequest) -> dict[str, Any]:
    init_db()
    clean_msg = (req.message or "").strip()
    image_base64: str | None = None
    image_mime: str | None = None
    if req.image_data and req.image_data.strip():
        try:
            image_base64, image_mime = parse_image_data_url(req.image_data)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not clean_msg and not image_base64:
        raise HTTPException(status_code=422, detail="Message or image is required")
    return brain_chat(
        message=clean_msg,
        source=req.source,
        image_base64=image_base64,
        image_mime=image_mime,
    )


@app.delete("/api/chat/history")
def api_clear_chat() -> dict[str, str]:
    init_db()
    clear_messages()
    return {"status": "cleared"}


# --- Tasks Endpoints ---


@app.get("/api/tasks")
def api_list_tasks(
    status: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    init_db()
    return {"tasks": list_tasks(status=status, category=category)}


@app.post("/api/tasks", status_code=201)
def api_create_task(req: TaskCreate) -> dict[str, Any]:
    init_db()
    try:
        task = create_task(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"task": task, "tasks": list_tasks(), "stats": get_stats()}


@app.patch("/api/tasks/{task_id}")
def api_update_task(task_id: int, req: TaskUpdate) -> dict[str, Any]:
    init_db()
    try:
        updated = update_task(task_id, req.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"task": updated, "tasks": list_tasks(), "stats": get_stats()}


@app.delete("/api/tasks/{task_id}")
def api_delete_task(task_id: int) -> dict[str, Any]:
    init_db()
    if not delete_task(task_id):
        raise HTTPException(status_code=404, detail="Task not found")
    return {"deleted": True, "id": task_id, "tasks": list_tasks(), "stats": get_stats()}


# --- Reminders Endpoints ---


@app.get("/api/reminders")
def api_list_reminders(status: str | None = None) -> dict[str, Any]:
    init_db()
    return {
        "reminders": list_reminders(status=status),
        "stats": get_stats(),
    }


@app.post("/api/reminders", status_code=201)
def api_create_reminder(req: ReminderCreate) -> dict[str, Any]:
    init_db()
    try:
        rem = create_reminder(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"reminder": rem, "reminders": list_reminders(), "stats": get_stats()}


@app.patch("/api/reminders/{reminder_id}")
def api_update_reminder(reminder_id: int, req: ReminderUpdate) -> dict[str, Any]:
    init_db()
    try:
        updated = update_reminder(reminder_id, req.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Reminder not found")
    return {"reminder": updated, "reminders": list_reminders(), "stats": get_stats()}


@app.delete("/api/reminders/{reminder_id}")
def api_delete_reminder(reminder_id: int) -> dict[str, Any]:
    init_db()
    if not delete_reminder(reminder_id):
        raise HTTPException(status_code=404, detail="Reminder not found")
    return {"deleted": True, "id": reminder_id, "reminders": list_reminders(), "stats": get_stats()}


@app.post("/api/reminders/pref")
def api_set_reminder_pref(req: ReminderPrefUpdate) -> dict[str, Any]:
    init_db()
    pref = set_meta("reminder_preference", req.preference.strip())
    return {"ok": True, "preference": pref, "stats": get_stats()}


@app.api_route("/api/cron/reminders", methods=["GET", "POST"])
def api_cron_reminders() -> dict[str, Any]:
    load_env_file()
    init_db()
    now_iso = datetime.now().isoformat(timespec="seconds")
    due = get_due_reminders(now_iso)
    chat_id = get_meta("last_telegram_chat_id")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id_configured = bool(chat_id)
    sent_count = 0

    if chat_id and due:
        with httpx.Client(timeout=30.0) as client:
            for rem in due:
                notes_line = f"\n_{rem['notes']}_" if rem.get("notes") else ""
                msg = (
                    f"⏰ **Reminder Ping (`#{rem['id']}`)**\n"
                    f"**{rem['title']}**\n"
                    f"Scheduled: `{rem['remind_at']}` ({rem['repeat_rule']}){notes_line}"
                )
                if telegram_handler.send_text(client, token, chat_id, msg):
                    advance_or_complete_reminder(int(rem["id"]))
                    sent_count += 1

    return {
        "checked": len(due),
        "sent": sent_count,
        "chat_id_configured": chat_id_configured,
    }


# --- DSA / Coding Grind Log Endpoints ---


@app.get("/api/dsa")
def api_list_dsa(status: str | None = None, difficulty: str | None = None) -> dict[str, Any]:
    init_db()
    return {
        "problems": list_dsa(status=status, difficulty=difficulty),
        "stats": get_stats(),
    }


@app.post("/api/dsa", status_code=201)
def api_create_dsa(req: DsaCreate) -> dict[str, Any]:
    init_db()
    try:
        problem = create_dsa(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"problem": problem, "problems": list_dsa(), "stats": get_stats()}


@app.patch("/api/dsa/{problem_id}")
def api_update_dsa(problem_id: int, req: DsaUpdate) -> dict[str, Any]:
    init_db()
    try:
        updated = update_dsa(problem_id, req.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="DSA problem not found")
    return {"problem": updated, "problems": list_dsa(), "stats": get_stats()}


@app.delete("/api/dsa/{problem_id}")
def api_delete_dsa(problem_id: int) -> dict[str, Any]:
    init_db()
    if not delete_dsa(problem_id):
        raise HTTPException(status_code=404, detail="DSA problem not found")
    return {"deleted": True, "id": problem_id, "problems": list_dsa(), "stats": get_stats()}


# --- HackMD Notes CRUD Endpoints ---


@app.get("/api/notes")
def api_list_notes() -> dict[str, Any]:
    init_db()
    return {"notes": list_notes()}


@app.get("/api/notes/{note_id}")
def api_get_note(note_id: int) -> dict[str, Any]:
    init_db()
    note = get_note(note_id)
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    return {"note": note}


@app.post("/api/notes", status_code=201)
def api_create_note(req: NoteCreate) -> dict[str, Any]:
    init_db()
    note = create_note(req.model_dump())
    return {"note": note, "notes": list_notes(), "stats": get_stats()}


@app.patch("/api/notes/{note_id}")
def api_update_note(note_id: int, req: NoteUpdate) -> dict[str, Any]:
    init_db()
    updated = update_note(note_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Note not found")
    return {"note": updated, "notes": list_notes(), "stats": get_stats()}


@app.delete("/api/notes/{note_id}")
def api_delete_note(note_id: int) -> dict[str, Any]:
    init_db()
    if not delete_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"deleted": True, "id": note_id, "notes": list_notes(), "stats": get_stats()}


# --- Focus Quest Timer Endpoints ---


@app.get("/api/focus")
def api_list_focus(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
    init_db()
    return {
        "sessions": list_focus_sessions(limit=limit),
        "stats": get_stats(),
    }


@app.post("/api/focus", status_code=201)
def api_log_focus(req: FocusCreate) -> dict[str, Any]:
    init_db()
    session = log_focus_session(label=req.label, duration_mins=req.duration_mins)
    return {
        "session": session,
        "sessions": list_focus_sessions(limit=30),
        "stats": get_stats(),
    }


# --- Mailbox & Feedback Endpoints ---


@app.get("/api/mailbox")
def api_list_mailbox(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
    init_db()
    return {
        "messages": list_mailbox(limit=limit),
        "unread_count": count_unread_mailbox(),
    }


@app.post("/api/mailbox", status_code=201)
def api_create_mailbox(req: MailboxCreate) -> dict[str, Any]:
    init_db()
    try:
        item = add_mailbox_message(title=req.title, body=req.body, sender=req.sender)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"message": item, "unread_count": count_unread_mailbox()}


@app.post("/api/mailbox/read")
def api_mark_mailbox_read() -> dict[str, Any]:
    init_db()
    marked = mark_mailbox_read()
    return {"ok": True, "marked_read": marked, "unread_count": 0}


@app.get("/api/feedback")
def api_list_feedback(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    init_db()
    return {"feedback": list_feedback(limit=limit)}


@app.post("/api/feedback", status_code=201)
def api_create_feedback(req: FeedbackCreate) -> dict[str, Any]:
    init_db()
    try:
        item = add_feedback(message=req.message, source=req.source)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    notified = send_feedback_whatsapp_alert(item)
    return {"feedback": item, "notified": notified}


# --- Telegram Webhook Endpoints ---


@app.get("/api/telegram/webhook")
def api_telegram_webhook_status() -> dict[str, Any]:
    load_env_file()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    public_url = (os.getenv("APP_PUBLIC_URL", DEFAULT_PUBLIC_URL).strip() or DEFAULT_PUBLIC_URL).rstrip("/")
    return {
        "status": "ok",
        "webhook_active": True,
        "telegram_configured": bool(token),
        "webhook_url": f"{public_url}/api/telegram/webhook",
    }


@app.post("/api/telegram/webhook")
def api_telegram_webhook(update: dict[str, Any] = Body(...)) -> dict[str, Any]:
    load_env_file()
    init_db()
    msg = update.get("message")
    if not isinstance(msg, dict):
        return {"ok": True, "handled": False, "reason": "no_message"}

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    with httpx.Client(timeout=45.0) as client:
        outcome = handle_telegram_message(client, token, msg)
    return {"ok": True, **outcome}


@app.post("/api/telegram/set-webhook")
def api_telegram_set_webhook(req: SetWebhookRequest | None = Body(default=None)) -> dict[str, Any]:
    load_env_file()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="TELEGRAM_BOT_TOKEN is not set")

    public_url = (os.getenv("APP_PUBLIC_URL", DEFAULT_PUBLIC_URL).strip() or DEFAULT_PUBLIC_URL).rstrip("/")
    default_url = f"{public_url}/api/telegram/webhook"
    target_url = (req.webhook_url.strip() if req and req.webhook_url else "") or default_url

    with httpx.Client(timeout=20.0) as client:
        result = _tg_call(
            client,
            token,
            "setWebhook",
            {"url": target_url, "allowed_updates": ["message"]},
        )
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=f"Telegram setWebhook failed: {result}")
    return {"ok": True, "webhook_url": target_url, "telegram": result}
