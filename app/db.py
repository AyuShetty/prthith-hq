"""Dual-backend persistence layer (Postgres when DATABASE_URL/POSTGRES_URL is set, SQLite fallback)."""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Generator

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "prthith_hq.db"

VALID_TASK_CATEGORIES = ("Work", "Gaming", "Study", "Personal", "Side-Quest")
VALID_TASK_STATUSES = ("pending", "done", "missed")
VALID_TASK_PRIORITIES = ("high", "medium", "low")
VALID_REMINDER_RULES = ("once", "daily", "weekly")
VALID_REMINDER_STATUSES = ("active", "done", "snoozed")
VALID_DSA_DIFFICULTIES = ("Easy", "Medium", "Hard")
VALID_DSA_STATUSES = ("todo", "solved", "review")


def _get_postgres_url() -> str | None:
    """Return configured Postgres connection URL if set, else None."""
    url = (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "").strip()
    if not url:
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def _is_postgres() -> bool:
    """Return True when Postgres persistence is enabled via env var."""
    return _get_postgres_url() is not None


def _qmark_to_percent(sql: str) -> str:
    """Convert SQLite '?' placeholders outside single-quoted literals to '%s'."""
    if "?" not in sql:
        return sql
    out: list[str] = []
    in_single_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single_quote = not in_single_quote
        elif ch == "?" and not in_single_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PgConnWrapper:
    """Minimal sqlite3.Connection-compatible wrapper around a psycopg2 connection."""

    def __init__(self, conn: Any, cursor_factory: Any) -> None:
        self._conn = conn
        self._cursor_factory = cursor_factory

    def execute(self, sql: str, params: Any = None) -> Any:
        cur = self._conn.cursor(cursor_factory=self._cursor_factory)
        converted = _qmark_to_percent(sql)
        if params is not None and len(params) > 0:
            cur.execute(converted, tuple(params))
        else:
            cur.execute(converted)
        return cur

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def get_db_path() -> Path:
    """Return configured SQLite database path with Vercel /tmp fallback."""
    env_path = os.getenv("PRTHITH_DB_PATH", "").strip()
    if env_path:
        return Path(env_path)
    if os.getenv("VERCEL"):
        return Path("/tmp/prthith_hq.db")
    return DEFAULT_DB_PATH


def load_env_file() -> None:
    """Load key=value pairs from .env in project root if not already set in env."""
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import dotenv_values  # type: ignore

        for key, value in dotenv_values(env_file).items():
            if key and value is not None and key not in os.environ:
                os.environ[key] = value
        return
    except ImportError:
        pass

    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@contextmanager
def get_conn() -> Generator[Any, None, None]:
    """Yield a Postgres (via psycopg2) or SQLite connection with dict-like rows."""
    pg_url = _get_postgres_url()
    if pg_url:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        conn = psycopg2.connect(pg_url)
        wrapper = _PgConnWrapper(conn, RealDictCursor)
        try:
            yield wrapper
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create all tables if missing and perform idempotent first-run seeding."""
    load_env_file()
    is_pg = _is_postgres()
    id_col = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ph = "%s" if is_pg else "?"

    table_statements = [
        f"""
        CREATE TABLE IF NOT EXISTS messages (
            id {id_col},
            source TEXT NOT NULL DEFAULT 'web' CHECK(source IN ('web', 'telegram')),
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS tasks (
            id {id_col},
            title TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'Study' CHECK(category IN ('Work', 'Gaming', 'Study', 'Personal', 'Side-Quest')),
            due_date TEXT,
            scheduled_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'done', 'missed')),
            priority TEXT NOT NULL DEFAULT 'medium' CHECK(priority IN ('high', 'medium', 'low')),
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS reminders (
            id {id_col},
            title TEXT NOT NULL,
            remind_at TEXT NOT NULL,
            repeat_rule TEXT NOT NULL DEFAULT 'once' CHECK(repeat_rule IN ('once', 'daily', 'weekly')),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'done', 'snoozed')),
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS notes (
            id {id_col},
            title TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS focus_sessions (
            id {id_col},
            label TEXT NOT NULL DEFAULT 'Deep Focus Quest',
            duration_mins INTEGER NOT NULL,
            xp_earned INTEGER NOT NULL,
            completed_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS mailbox (
            id {id_col},
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            sender TEXT DEFAULT 'dev',
            is_read INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS feedback (
            id {id_col},
            message TEXT NOT NULL,
            source TEXT DEFAULT 'web',
            status TEXT DEFAULT 'open',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS dsa_problems (
            id {id_col},
            title TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'LeetCode',
            difficulty TEXT NOT NULL DEFAULT 'Medium' CHECK(difficulty IN ('Easy', 'Medium', 'Hard')),
            topic TEXT NOT NULL DEFAULT 'Arrays',
            url TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo', 'solved', 'review')),
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """,
    ]

    with get_conn() as conn:
        if is_pg:
            for stmt in table_statements:
                conn.execute(stmt)
        else:
            conn.executescript(";\n".join(table_statements) + ";")

        meta_rows = conn.execute("SELECT key, value FROM meta").fetchall()
        meta = {r["key"]: r["value"] for r in meta_rows}
        now_iso = datetime.now().isoformat(timespec="seconds")

        def _set_meta_default(k: str, v: str) -> None:
            if k in meta:
                return
            if is_pg:
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    (k, v),
                )
            meta[k] = v

        _set_meta_default("xp_total", "0")
        _set_meta_default("streak_days", "1")
        _set_meta_default("reminder_preference", "Daily study check-in at 9pm")

        # Seed starter HackMD note once
        note_count = conn.execute("SELECT COUNT(*) AS c FROM notes").fetchone()["c"]
        if "seeded_notes_v1" not in meta:
            if note_count == 0:
                starter_md = (
                    "# NEONMD // Grind Pad\n\n"
                    "Welcome to ur dark-neon HackMD workspace. Split-pane Markdown edits auto-save straight to the DB.\n\n"
                    "## Today's Side-Quests\n"
                    "- [ ] Crush 2 DSA problems (Trees / Graphs)\n"
                    "- [ ] Clear one 25m Focus Quest for +100 XP\n"
                    "- [ ] Set tonight's study reminder\n\n"
                    "## Quick Code Snippet\n"
                    "```python\n"
                    "def binary_search(nums: list[int], target: int) -> int:\n"
                    "    lo, hi = 0, len(nums) - 1\n"
                    "    while lo <= hi:\n"
                    "        mid = (lo + hi) // 2\n"
                    "        if nums[mid] == target:\n"
                    "            return mid\n"
                    "        if nums[mid] < target:\n"
                    "            lo = mid + 1\n"
                    "        else:\n"
                    "            hi = mid - 1\n"
                    "    return -1\n"
                    "```\n\n"
                    "> Pro tip: u can ask the AI Sidekick to create notes, tasks, or reminders right from chat or Telegram ⚡\n"
                )
                conn.execute(
                    f"""
                    INSERT INTO notes (title, content, tags, pinned, updated_at, created_at)
                    VALUES ({ph}, {ph}, {ph}, 1, {ph}, {ph})
                    """,
                    ("NEONMD // Grind Pad", starter_md, "dsa, setup, study", now_iso, now_iso),
                )
            _set_meta_default("seeded_notes_v1", "1")

        # Seed initial welcome message once
        msg_count = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
        if "seeded_welcome_v1" not in meta:
            if msg_count == 0:
                welcome = (
                    "yo prthith ⚡ welcome to **NEONMD // PRTHITH.OS**\n\n"
                    "built ur pitch-black + neon-blue gaming-room battlestation so studying, DSA, and side-quests stay locked in\n\n"
                    "here is what u got synced between Web & Telegram:\n"
                    "- **AI Sidekick:** ask DSA, code, or debugging stuff, or tell me in plain english to add tasks, reminders, or notes\n"
                    "- **HackMD Notes:** live split-pane Markdown editor with checklists, code blocks, tags & auto-save\n"
                    "- **Checklist & Reminders:** track Work, Gaming, Study, Personal, and Side-Quests\n"
                    "- **Focus Quest Timer:** run 25m/50m/15m sprints and stack XP + daily streaks\n\n"
                    "drop whatever ur working on rn bro 🎮"
                )
                conn.execute(
                    f"""
                    INSERT INTO messages (source, role, content, created_at)
                    VALUES ('web', 'assistant', {ph}, {ph})
                    """,
                    (welcome, now_iso),
                )
            _set_meta_default("seeded_welcome_v1", "1")

        # Seed developer mailbox from Ayush once
        if "seeded_mailbox_v1" not in meta:
            mailbox_title = "yo prthith, welcome to ur neon battlestation 💌"
            mailbox_body = (
                "heyy bro, built this dark neon-blue battlestation for u\n\n"
                "u got everything in one place now: AI sidekick (supports GPT + Gemini), HackMD split-pane Markdown notes, "
                "checklist + to-do list, reminders, and a focus quest pomodoro timer that tracks XP and streaks\n\n"
                "few quick things:\n"
                "1. web and telegram stay 100% synced once u drop ur bot token in .env\n"
                "2. u can ask the AI to add tasks, set reminders, or draft notes in plain text, or use the tabs directly\n"
                "3. if anything feels buggy or u want new features, hit the Report button anytime and it pings me on WhatsApp directly\n\n"
                "go crush DSA and lock in bro ⚡"
            )
            conn.execute(
                f"""
                INSERT INTO mailbox (title, body, sender, is_read, created_at)
                VALUES ({ph}, {ph}, 'Ayush', 0, {ph})
                """,
                (mailbox_title, mailbox_body, now_iso),
            )
            _set_meta_default("seeded_mailbox_v1", "1")

        conn.commit()


# --- Messages helpers ---


def add_message(role: str, content: str, source: str = "web") -> dict[str, Any]:
    """Insert a chat message and return its row dict."""
    now_iso = datetime.now().isoformat(timespec="seconds")
    clean_source = source if source in ("web", "telegram") else "web"
    clean_role = role if role in ("user", "assistant") else "user"
    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO messages (source, role, content, created_at)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (clean_source, clean_role, content, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM messages WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO messages (source, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_source, clean_role, content, now_iso),
            )
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def get_messages(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent chat messages in chronological order."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT {ph}) sub ORDER BY id ASC",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def clear_messages() -> None:
    """Delete all chat messages."""
    with get_conn() as conn:
        conn.execute("DELETE FROM messages")


# --- Tasks helpers ---


def list_tasks(
    status: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Return tasks ordered by active status, scheduled date, priority, and ID."""
    ph = "%s" if _is_postgres() else "?"
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append(f"status = {ph}")
        params.append(status)
    if category:
        clauses.append(f"category = {ph}")
        params.append(category)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT * FROM tasks
        {where}
        ORDER BY
            CASE status WHEN 'missed' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,
            scheduled_date ASC,
            CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
            id ASC
    """
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_task(task_id: int) -> dict[str, Any] | None:
    """Return a single task by ID or None."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        row = conn.execute(f"SELECT * FROM tasks WHERE id = {ph}", (task_id,)).fetchone()
        return dict(row) if row else None


def create_task(data: dict[str, Any]) -> dict[str, Any]:
    """Create a task and return it."""
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Task title cannot be empty")
    category = str(data.get("category") or "Study").strip()
    if category not in VALID_TASK_CATEGORIES:
        category = "Study"
    status = str(data.get("status") or "pending").strip()
    if status not in VALID_TASK_STATUSES:
        status = "pending"
    priority = str(data.get("priority") or "medium").strip()
    if priority not in VALID_TASK_PRIORITIES:
        priority = "medium"

    now_iso = datetime.now().isoformat(timespec="seconds")
    today_iso = date.today().isoformat()
    due_date = (data.get("due_date") or "").strip() or None
    scheduled_date = (data.get("scheduled_date") or "").strip() or due_date or today_iso
    notes = (data.get("notes") or "").strip()

    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO tasks (title, category, due_date, scheduled_date, status, priority, notes, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (title, category, due_date, scheduled_date, status, priority, notes, now_iso, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM tasks WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO tasks (title, category, due_date, scheduled_date, status, priority, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title, category, due_date, scheduled_date, status, priority, notes, now_iso, now_iso),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_task(task_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update allowed fields on a task and return updated row or None."""
    allowed = {"title", "category", "due_date", "scheduled_date", "status", "priority", "notes"}
    clean: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in allowed or v is None:
            continue
        if k == "title":
            val = str(v).strip()
            if not val:
                raise ValueError("Task title cannot be empty")
            clean[k] = val
        elif k == "category" and str(v) in VALID_TASK_CATEGORIES:
            clean[k] = str(v)
        elif k == "status" and str(v) in VALID_TASK_STATUSES:
            clean[k] = str(v)
        elif k == "priority" and str(v) in VALID_TASK_PRIORITIES:
            clean[k] = str(v)
        elif k in {"due_date", "scheduled_date"}:
            clean[k] = str(v).strip() or None if k == "due_date" else (str(v).strip() or date.today().isoformat())
        elif k == "notes":
            clean[k] = str(v).strip()

    existing = get_task(task_id)
    if not existing:
        return None
    if not clean:
        return existing

    clean["updated_at"] = datetime.now().isoformat(timespec="seconds")
    ph = "%s" if _is_postgres() else "?"
    set_clause = ", ".join(f"{col} = {ph}" for col in clean)
    params = list(clean.values()) + [task_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = {ph}", params)
        row = conn.execute(f"SELECT * FROM tasks WHERE id = {ph}", (task_id,)).fetchone()
        return dict(row) if row else None


def delete_task(task_id: int) -> bool:
    """Delete a task by ID. Returns True if a row was removed."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        cur = conn.execute(f"DELETE FROM tasks WHERE id = {ph}", (task_id,))
        return bool(cur.rowcount)


# --- Reminders helpers ---


def list_reminders(status: str | None = None) -> list[dict[str, Any]]:
    """Return reminders ordered by active status and remind_at."""
    ph = "%s" if _is_postgres() else "?"
    where = f"WHERE status = {ph}" if status else ""
    params = [status] if status else []
    query = f"""
        SELECT * FROM reminders
        {where}
        ORDER BY
            CASE status WHEN 'active' THEN 0 WHEN 'snoozed' THEN 1 ELSE 2 END,
            remind_at ASC,
            id ASC
    """
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_reminder(reminder_id: int) -> dict[str, Any] | None:
    """Return a single reminder by ID or None."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        row = conn.execute(f"SELECT * FROM reminders WHERE id = {ph}", (reminder_id,)).fetchone()
        return dict(row) if row else None


def create_reminder(data: dict[str, Any]) -> dict[str, Any]:
    """Create a reminder and return it."""
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Reminder title cannot be empty")
    remind_at = (data.get("remind_at") or "").strip()
    if not remind_at:
        raise ValueError("remind_at cannot be empty")
    repeat_rule = str(data.get("repeat_rule") or "once").strip().lower()
    if repeat_rule not in VALID_REMINDER_RULES:
        repeat_rule = "once"
    status = str(data.get("status") or "active").strip().lower()
    if status not in VALID_REMINDER_STATUSES:
        status = "active"
    notes = (data.get("notes") or "").strip()
    now_iso = datetime.now().isoformat(timespec="seconds")

    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO reminders (title, remind_at, repeat_rule, status, notes, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (title, remind_at, repeat_rule, status, notes, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM reminders WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO reminders (title, remind_at, repeat_rule, status, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (title, remind_at, repeat_rule, status, notes, now_iso),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_reminder(reminder_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update allowed fields on a reminder and return updated row or None."""
    allowed = {"title", "remind_at", "repeat_rule", "status", "notes"}
    clean: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in allowed or v is None:
            continue
        if k == "title":
            val = str(v).strip()
            if not val:
                raise ValueError("Reminder title cannot be empty")
            clean[k] = val
        elif k == "remind_at":
            val = str(v).strip()
            if not val:
                raise ValueError("remind_at cannot be empty")
            clean[k] = val
        elif k == "repeat_rule" and str(v).lower() in VALID_REMINDER_RULES:
            clean[k] = str(v).lower()
        elif k == "status" and str(v).lower() in VALID_REMINDER_STATUSES:
            clean[k] = str(v).lower()
        elif k == "notes":
            clean[k] = str(v).strip()

    existing = get_reminder(reminder_id)
    if not existing:
        return None
    if not clean:
        return existing

    ph = "%s" if _is_postgres() else "?"
    set_clause = ", ".join(f"{col} = {ph}" for col in clean)
    params = list(clean.values()) + [reminder_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE reminders SET {set_clause} WHERE id = {ph}", params)
        row = conn.execute(f"SELECT * FROM reminders WHERE id = {ph}", (reminder_id,)).fetchone()
        return dict(row) if row else None


def delete_reminder(reminder_id: int) -> bool:
    """Delete a reminder by ID."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        cur = conn.execute(f"DELETE FROM reminders WHERE id = {ph}", (reminder_id,))
        return bool(cur.rowcount)


def _parse_remind_at(raw: str, ref_dt: datetime) -> datetime | None:
    """Parse reminder timestamp strings (HH:MM, YYYY-MM-DD HH:MM, or ISO) into naive local datetime."""
    val = (raw or "").strip()
    if not val:
        return None
    time_only = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", val)
    if time_only:
        hh, mm, ss = int(time_only.group(1)), int(time_only.group(2)), int(time_only.group(3) or 0)
        if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
            return datetime(ref_dt.year, ref_dt.month, ref_dt.day, hh, mm, ss)
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", ""))
        return dt.replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %I:%M %p", "%I:%M %p"):
        try:
            dt = datetime.strptime(val, fmt)
            if fmt == "%I:%M %p":
                return datetime(ref_dt.year, ref_dt.month, ref_dt.day, dt.hour, dt.minute, 0)
            return dt
        except ValueError:
            continue
    return None


def get_due_reminders(now_iso: str | None = None) -> list[dict[str, Any]]:
    """Return active reminders whose scheduled remind_at is at or before now_iso."""
    ref_dt = datetime.now()
    if now_iso:
        parsed_now = _parse_remind_at(now_iso, ref_dt)
        if parsed_now is not None:
            ref_dt = parsed_now

    due: list[dict[str, Any]] = []
    for rem in list_reminders(status="active"):
        sched = _parse_remind_at(str(rem.get("remind_at") or ""), ref_dt)
        if sched is not None and sched <= ref_dt:
            due.append(rem)
    return due


def advance_or_complete_reminder(reminder_id: int) -> dict[str, Any] | None:
    """Mark 'once' reminders done, or advance 'daily' (+1d) / 'weekly' (+7d) so they never double-fire."""
    existing = get_reminder(reminder_id)
    if not existing:
        return None
    rule = str(existing.get("repeat_rule") or "once").lower()
    if rule in ("daily", "weekly"):
        delta_days = 1 if rule == "daily" else 7
        ref_dt = datetime.now()
        parsed = _parse_remind_at(str(existing.get("remind_at") or ""), ref_dt) or ref_dt
        next_dt = parsed + timedelta(days=delta_days)
        next_str = next_dt.strftime("%Y-%m-%d %H:%M")
        return update_reminder(reminder_id, {"remind_at": next_str, "status": "active"})
    return update_reminder(reminder_id, {"status": "done"})


# --- Notes (HackMD Markdown docs) helpers ---


def list_notes() -> list[dict[str, Any]]:
    """Return HackMD Markdown notes ordered pinned first, then most recently updated."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM notes ORDER BY pinned DESC, updated_at DESC, id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_note(note_id: int) -> dict[str, Any] | None:
    """Return a single note by ID or None."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        row = conn.execute(f"SELECT * FROM notes WHERE id = {ph}", (note_id,)).fetchone()
        return dict(row) if row else None


def create_note(data: dict[str, Any]) -> dict[str, Any]:
    """Create a HackMD note and return it."""
    title = (data.get("title") or "").strip() or "Untitled Note"
    content = str(data.get("content") or "")
    tags = (data.get("tags") or "").strip()
    pinned = 1 if bool(data.get("pinned", False)) else 0
    now_iso = datetime.now().isoformat(timespec="seconds")

    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO notes (title, content, tags, pinned, updated_at, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (title, content, tags, pinned, now_iso, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM notes WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO notes (title, content, tags, pinned, updated_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (title, content, tags, pinned, now_iso, now_iso),
            )
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_note(note_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update a HackMD note and return updated row or None."""
    existing = get_note(note_id)
    if not existing:
        return None

    clean: dict[str, Any] = {}
    if "title" in updates and updates["title"] is not None:
        clean["title"] = str(updates["title"]).strip() or "Untitled Note"
    if "content" in updates and updates["content"] is not None:
        clean["content"] = str(updates["content"])
    if "tags" in updates and updates["tags"] is not None:
        clean["tags"] = str(updates["tags"]).strip()
    if "pinned" in updates and updates["pinned"] is not None:
        clean["pinned"] = 1 if bool(updates["pinned"]) else 0

    if not clean:
        return existing

    clean["updated_at"] = datetime.now().isoformat(timespec="seconds")
    ph = "%s" if _is_postgres() else "?"
    set_clause = ", ".join(f"{col} = {ph}" for col in clean)
    params = list(clean.values()) + [note_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE notes SET {set_clause} WHERE id = {ph}", params)
        row = conn.execute(f"SELECT * FROM notes WHERE id = {ph}", (note_id,)).fetchone()
        return dict(row) if row else None


def delete_note(note_id: int) -> bool:
    """Delete a HackMD note by ID."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        cur = conn.execute(f"DELETE FROM notes WHERE id = {ph}", (note_id,))
        return bool(cur.rowcount)


# --- Focus Quest Timer & Gamification helpers ---


def log_focus_session(label: str, duration_mins: int) -> dict[str, Any]:
    """Log a completed Pomodoro Focus Quest session, award XP, and update streak."""
    mins = max(1, min(int(duration_mins), 240))
    clean_label = (label or "").strip() or "Deep Focus Quest"
    xp_earned = mins * 4
    now_iso = datetime.now().isoformat(timespec="seconds")
    today_str = date.today().isoformat()
    yesterday_str = (date.today() - timedelta(days=1)).isoformat()

    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO focus_sessions (label, duration_mins, xp_earned, completed_at)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (clean_label, mins, xp_earned, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM focus_sessions WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO focus_sessions (label, duration_mins, xp_earned, completed_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_label, mins, xp_earned, now_iso),
            )
            row = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (cur.lastrowid,)).fetchone()

        # Update XP & streak atomically inside the same transaction
        meta_rows = conn.execute("SELECT key, value FROM meta WHERE key IN ('xp_total', 'streak_days', 'last_focus_date')").fetchall()
        meta_map = {r["key"]: r["value"] for r in meta_rows}
        current_xp = int(meta_map.get("xp_total", "0") or 0)
        new_xp = current_xp + xp_earned

        current_streak = int(meta_map.get("streak_days", "1") or 1)
        last_date = meta_map.get("last_focus_date", "")
        if last_date == today_str:
            new_streak = max(1, current_streak)
        elif last_date == yesterday_str:
            new_streak = current_streak + 1
        elif not last_date:
            new_streak = max(1, current_streak)
        else:
            new_streak = 1

        for k, v in (
            ("xp_total", str(new_xp)),
            ("streak_days", str(new_streak)),
            ("last_focus_date", today_str),
        ):
            if is_pg:
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (k, v),
                )
            else:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (k, v))

        return dict(row)


def list_focus_sessions(limit: int = 30) -> list[dict[str, Any]]:
    """Return recent Focus Quest sessions newest first."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM focus_sessions ORDER BY id DESC LIMIT {ph}",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_stats() -> dict[str, Any]:
    """Return workspace XP, streak, focus minutes today, and item counts."""
    today_prefix = date.today().isoformat()
    with get_conn() as conn:
        meta_rows = conn.execute("SELECT key, value FROM meta").fetchall()
        meta_map = {r["key"]: r["value"] for r in meta_rows}
        xp_total = int(meta_map.get("xp_total", "0") or 0)
        streak_days = int(meta_map.get("streak_days", "1") or 1)

        tasks_pending = conn.execute("SELECT COUNT(*) AS c FROM tasks WHERE status = 'pending'").fetchone()["c"]
        tasks_done = conn.execute("SELECT COUNT(*) AS c FROM tasks WHERE status = 'done'").fetchone()["c"]
        active_reminders = conn.execute("SELECT COUNT(*) AS c FROM reminders WHERE status = 'active'").fetchone()["c"]
        notes_count = conn.execute("SELECT COUNT(*) AS c FROM notes").fetchone()["c"]
        sessions_count = conn.execute("SELECT COUNT(*) AS c FROM focus_sessions").fetchone()["c"]
        dsa_total = conn.execute("SELECT COUNT(*) AS c FROM dsa_problems").fetchone()["c"]
        dsa_solved = conn.execute("SELECT COUNT(*) AS c FROM dsa_problems WHERE status = 'solved'").fetchone()["c"]
        ph = "%s" if _is_postgres() else "?"
        today_mins_row = conn.execute(
            f"SELECT COALESCE(SUM(duration_mins), 0) AS m FROM focus_sessions WHERE completed_at LIKE {ph}",
            (f"{today_prefix}%",),
        ).fetchone()
        focus_mins_today = int(today_mins_row["m"] or 0)

        return {
            "xp_total": xp_total,
            "streak_days": streak_days,
            "level": max(1, (xp_total // 250) + 1),
            "tasks_pending": int(tasks_pending),
            "tasks_done": int(tasks_done),
            "active_reminders": int(active_reminders),
            "notes_count": int(notes_count),
            "sessions_count": int(sessions_count),
            "dsa_total": int(dsa_total),
            "dsa_solved": int(dsa_solved),
            "focus_mins_today": focus_mins_today,
            "reminder_preference": meta_map.get("reminder_preference", ""),
        }


# --- DSA / Coding Grind Log helpers ---


def _normalize_dsa_difficulty(raw: str | None) -> str:
    val = (raw or "Medium").strip().lower()
    if val == "easy":
        return "Easy"
    if val == "hard":
        return "Hard"
    return "Medium"


def list_dsa(status: str | None = None, difficulty: str | None = None) -> list[dict[str, Any]]:
    """Return DSA problems ordered by status (todo -> review -> solved) and newest first."""
    clauses: list[str] = []
    params: list[Any] = []
    ph = "%s" if _is_postgres() else "?"
    if status and status in VALID_DSA_STATUSES:
        clauses.append(f"status = {ph}")
        params.append(status)
    if difficulty:
        norm_diff = _normalize_dsa_difficulty(difficulty)
        if norm_diff in VALID_DSA_DIFFICULTIES:
            clauses.append(f"difficulty = {ph}")
            params.append(norm_diff)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT * FROM dsa_problems
        {where_sql}
        ORDER BY
            CASE status WHEN 'todo' THEN 0 WHEN 'review' THEN 1 ELSE 2 END,
            id DESC
    """
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_dsa(problem_id: int) -> dict[str, Any] | None:
    """Return a single DSA problem by ID or None."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        row = conn.execute(f"SELECT * FROM dsa_problems WHERE id = {ph}", (problem_id,)).fetchone()
        return dict(row) if row else None


def create_dsa(data: dict[str, Any]) -> dict[str, Any]:
    """Create a DSA problem entry and return it."""
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Problem title cannot be empty")
    platform = (data.get("platform") or "LeetCode").strip() or "LeetCode"
    difficulty = _normalize_dsa_difficulty(data.get("difficulty"))
    topic = (data.get("topic") or "Arrays").strip() or "Arrays"
    url = (data.get("url") or "").strip()
    status = str(data.get("status") or "todo").strip().lower()
    if status not in VALID_DSA_STATUSES:
        status = "todo"
    notes = (data.get("notes") or "").strip()
    now_iso = datetime.now().isoformat(timespec="seconds")

    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO dsa_problems (title, platform, difficulty, topic, url, status, notes, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (title, platform, difficulty, topic, url, status, notes, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM dsa_problems WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO dsa_problems (title, platform, difficulty, topic, url, status, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title, platform, difficulty, topic, url, status, notes, now_iso),
            )
            row = conn.execute("SELECT * FROM dsa_problems WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_dsa(problem_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update allowed fields on a DSA problem and return updated row or None."""
    allowed = {"title", "platform", "difficulty", "topic", "url", "status", "notes"}
    clean: dict[str, Any] = {}
    for k, v in updates.items():
        if k not in allowed or v is None:
            continue
        if k == "title":
            val = str(v).strip()
            if not val:
                raise ValueError("Problem title cannot be empty")
            clean[k] = val
        elif k == "difficulty":
            clean[k] = _normalize_dsa_difficulty(str(v))
        elif k == "status":
            s = str(v).strip().lower()
            if s in VALID_DSA_STATUSES:
                clean[k] = s
        elif k == "platform":
            clean[k] = str(v).strip() or "LeetCode"
        elif k == "topic":
            clean[k] = str(v).strip() or "Arrays"
        else:
            clean[k] = str(v).strip()

    existing = get_dsa(problem_id)
    if not existing:
        return None
    if not clean:
        return existing

    ph = "%s" if _is_postgres() else "?"
    set_clause = ", ".join(f"{col} = {ph}" for col in clean)
    params = list(clean.values()) + [problem_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE dsa_problems SET {set_clause} WHERE id = {ph}", params)
        row = conn.execute(f"SELECT * FROM dsa_problems WHERE id = {ph}", (problem_id,)).fetchone()
        return dict(row) if row else None


def delete_dsa(problem_id: int) -> bool:
    """Delete a DSA problem by ID."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        cur = conn.execute(f"DELETE FROM dsa_problems WHERE id = {ph}", (problem_id,))
        return bool(cur.rowcount)


# --- Feedback helpers ---


def add_feedback(message: str, source: str = "web") -> dict[str, Any]:
    """Insert a feedback/bug report and return its row dict."""
    cleaned = (message or "").strip()
    if not cleaned:
        raise ValueError("Feedback message cannot be empty")
    clean_source = (source or "web").strip() or "web"
    now_iso = datetime.now().isoformat(timespec="seconds")
    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO feedback (message, source, status, created_at)
                VALUES (%s, %s, 'open', %s)
                RETURNING id
                """,
                (cleaned, clean_source, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM feedback WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO feedback (message, source, status, created_at)
                VALUES (?, ?, 'open', ?)
                """,
                (cleaned, clean_source, now_iso),
            )
            row = conn.execute("SELECT * FROM feedback WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def list_feedback(limit: int = 50) -> list[dict[str, Any]]:
    """Return recent feedback entries ordered newest first."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM feedback ORDER BY id DESC LIMIT {ph}",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


# --- Meta & Mailbox helpers ---


def get_meta(key: str, default: str | None = None) -> str | None:
    """Return a string value from the meta table, or default if missing."""
    clean_key = (key or "").strip()
    if not clean_key:
        return default
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        row = conn.execute(f"SELECT value FROM meta WHERE key = {ph}", (clean_key,)).fetchone()
        if row is None:
            return default
        return str(row["value"])


def set_meta(key: str, value: str) -> str:
    """Upsert a key/value pair in the meta table and return the stored value."""
    clean_key = (key or "").strip()
    if not clean_key:
        raise ValueError("Meta key cannot be empty")
    str_val = str(value)
    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            conn.execute(
                """
                INSERT INTO meta (key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """,
                (clean_key, str_val),
            )
        else:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (clean_key, str_val),
            )
    return str_val


def list_mailbox(limit: int = 30) -> list[dict[str, Any]]:
    """Return developer mailbox messages ordered newest first."""
    ph = "%s" if _is_postgres() else "?"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM mailbox ORDER BY id DESC LIMIT {ph}",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def count_unread_mailbox() -> int:
    """Return count of unread mailbox messages."""
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM mailbox WHERE is_read = 0").fetchone()
        return int(row["c"]) if row else 0


def add_mailbox_message(title: str, body: str, sender: str = "Ayush") -> dict[str, Any]:
    """Insert a mailbox message and return its row dict."""
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    if not clean_title or not clean_body:
        raise ValueError("Mailbox title and body cannot be empty")
    clean_sender = (sender or "Ayush").strip() or "Ayush"
    now_iso = datetime.now().isoformat(timespec="seconds")
    is_pg = _is_postgres()
    with get_conn() as conn:
        if is_pg:
            cur = conn.execute(
                """
                INSERT INTO mailbox (title, body, sender, is_read, created_at)
                VALUES (%s, %s, %s, 0, %s)
                RETURNING id
                """,
                (clean_title, clean_body, clean_sender, now_iso),
            )
            new_id = cur.fetchone()["id"]
            row = conn.execute("SELECT * FROM mailbox WHERE id = %s", (new_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO mailbox (title, body, sender, is_read, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (clean_title, clean_body, clean_sender, now_iso),
            )
            row = conn.execute("SELECT * FROM mailbox WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def mark_mailbox_read() -> int:
    """Mark all unread mailbox messages as read and return updated row count."""
    with get_conn() as conn:
        cur = conn.execute("UPDATE mailbox SET is_read = 1 WHERE is_read = 0")
        return int(cur.rowcount or 0)
