"""Dual-LLM Brain for NEONMD // PRTHITH.OS (OpenAI GPT primary + Gemini fallback)."""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime
import json
import logging
import os
import re
from typing import Any

import httpx

from app.db import (
    VALID_TASK_CATEGORIES,
    add_message,
    create_note,
    create_reminder,
    create_task,
    delete_task,
    get_messages,
    get_meta,
    get_stats,
    list_notes,
    list_reminders,
    list_tasks,
    load_env_file,
    set_meta,
    update_reminder,
    update_task,
)

logger = logging.getLogger("prthith_hq")

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_ACTION_BLOCK_RE = re.compile(r"<!--\s*ACTION\s*:(.*?)-->", re.DOTALL)
_DATA_URL_IMAGE_RE = re.compile(
    r"^\s*data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)\s*$",
    re.IGNORECASE,
)


def parse_image_data_url(image_data: str) -> tuple[str, str]:
    """Parse and validate a base64 image data URL into (image_base64, image_mime)."""
    match = _DATA_URL_IMAGE_RE.match(image_data or "")
    if not match:
        raise ValueError("image_data must be a valid data:image/<type>;base64,<data> URL")
    mime = match.group(1).lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    b64_clean = re.sub(r"\s+", "", match.group(2))
    if not b64_clean:
        raise ValueError("image_data base64 payload is empty")
    try:
        raw_bytes = base64.b64decode(b64_clean, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("image_data contains invalid base64") from exc
    if not raw_bytes:
        raise ValueError("image_data decoded to 0 bytes")
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise ValueError("image_data exceeds 10 MB limit")
    return b64_clean, mime


def _build_system_prompt() -> str:
    """Build the personalized NEONMD // PRTHITH.OS bro-to-bro gaming-room system prompt."""
    stats = get_stats()
    reminder_pref = get_meta("reminder_preference") or "Not set yet"

    pending_tasks = list_tasks(status="pending")[:12]
    missed_tasks = list_tasks(status="missed")[:6]
    active_reminders = list_reminders(status="active")[:10]
    snoozed_reminders = list_reminders(status="snoozed")[:4]
    all_notes = list_notes()
    pinned_notes = [n for n in all_notes if n.get("pinned")][:5]
    if not pinned_notes:
        pinned_notes = all_notes[:3]

    task_lines: list[str] = []
    for t in missed_tasks:
        task_lines.append(
            f"- [#{t['id']} MISSED | {t['category']} | {t['priority']}] {t['title']} (due {t.get('due_date') or 'flex'})"
        )
    for t in pending_tasks:
        task_lines.append(
            f"- [#{t['id']} PENDING | {t['category']} | {t['priority']}] {t['title']} (sched {t['scheduled_date']})"
        )
    tasks_ctx = "\n".join(task_lines) if task_lines else "No pending tasks rn."

    rem_lines: list[str] = []
    for r in active_reminders:
        rem_lines.append(f"- [#{r['id']} ACTIVE | {r['repeat_rule']} @ {r['remind_at']}] {r['title']}")
    for r in snoozed_reminders:
        rem_lines.append(f"- [#{r['id']} SNOOZED | {r['repeat_rule']} @ {r['remind_at']}] {r['title']}")
    reminders_ctx = "\n".join(rem_lines) if rem_lines else "No active reminders rn."

    note_lines: list[str] = []
    for n in pinned_notes:
        tag_str = f" [{n['tags']}]" if n.get("tags") else ""
        pin_str = "PINNED " if n.get("pinned") else ""
        snippet = (n.get("content") or "").strip().replace("\n", " ")[:140]
        note_lines.append(f"- [Note #{n['id']} {pin_str}{n['title']}{tag_str}]: {snippet}")
    notes_ctx = "\n".join(note_lines) if note_lines else "No notes saved yet."

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    today_iso = date.today().isoformat()

    return f"""You are **NEONMD // PRTHITH.OS**, Prthith Shetty's sharp, bro-to-bro AI sidekick inside his dark neon-blue gaming-room battlestation.

### Live Workspace Snapshot ({now_str})
- **User:** Prthith (CS/Engineering student, grinding DSA, college work, coding side-quests, gaming)
- **XP / Streak:** {stats['xp_total']} XP (Level {stats['level']}) | {stats['streak_days']}-day streak | {stats['focus_mins_today']} mins focused today
- **Reminder Preference:** {reminder_pref}

### Active Tasks
{tasks_ctx}

### Active Reminders
{reminders_ctx}

### Pinned / Recent HackMD Notes
{notes_ctx}

### Personality & Conversational Voice (Strictly Follow)
- **Vibe:** Sharp, supportive bro-to-bro gaming-room sidekick (`NEONMD`). Fast, zero corporate fluff, never preachy or robotic.
- **Texting Rhythm (for casual chat, check-ins, hype, and action confirmations):**
  - Keep casual lines short, punchy, and natural (quick Discord/WhatsApp energy, not stiff AI essays).
  - NEVER use em-dashes or double hyphens anywhere in your reply. Use plain commas, colons, or line breaks instead.
  - Skip trailing periods on short casual lines. Use natural shorthand where it fits (`rn`, `alr`, `lwk`, `prolly`, `ggs`, `take lite`, `u`, `ur`, `im`, `ill`, `dont`, `lemme`, `gotta`).
  - Light expressive reactions & emoticon/emoji palette: `TwT`, `><`, `😭`, `💔`, `😝`, `🙏`, `⚡`, `🎮` (use sparingly and naturally, never spam).
- **Technical & Study Rigor (NEVER compromise):**
  - When Prthith asks about DSA, algorithms, coding, debugging, college subjects, system design, or study plans, snap immediately into crystal-clear, high-precision engineering mode: clean syntax-highlighted Markdown code blocks, time/space complexity, dry runs, and crisp bullet takeaways.
  - Keep casual openings/closings brief and grounded in his vibe while making technical explanations 100% accurate.

### Natural-Language Workspace Actions (Web & Telegram Synced)
Today's date is {today_iso}.
Whenever Prthith explicitly asks to add/complete/delete a task, set/complete a reminder, create a HackMD note, or update his reminder preference, reply in character and append one or more single-line hidden JSON blocks at the VERY END of your reply (nothing after them):
- Add a task (`due_date` must be `YYYY-MM-DD` or `null`):
  `<!--ACTION:{{"type":"add_task","title":"...","category":"Work|Gaming|Study|Personal|Side-Quest","priority":"high|medium|low","due_date":"YYYY-MM-DD|null"}}-->`
- Complete / update a task (`task_id` from snapshot above, `status`: `"done"`, `"missed"`, or `"pending"`):
  `<!--ACTION:{{"type":"complete_task","task_id":123,"title":"...","status":"done"}}-->`
- Delete a task:
  `<!--ACTION:{{"type":"delete_task","task_id":123,"title":"..."}}-->`
- Add a reminder (`remind_at` e.g. `"21:00"` or `"2026-12-13 09:00"`, `repeat_rule`: `"once"|"daily"|"weekly"`):
  `<!--ACTION:{{"type":"add_reminder","title":"...","remind_at":"...","repeat_rule":"once|daily|weekly"}}-->`
- Mark a reminder done or snoozed (`status`: `"done"` or `"snoozed"`):
  `<!--ACTION:{{"type":"complete_reminder","reminder_id":123,"title":"...","status":"done"}}-->`
- Create a HackMD Markdown note:
  `<!--ACTION:{{"type":"create_note","title":"...","content":"...markdown...","tags":"dsa, study","pinned":false}}-->`
- Save reminder preference:
  `<!--ACTION:{{"type":"set_reminder_pref","preference":"..."}}-->`

Only emit `<!--ACTION:...-->` blocks when Prthith asks to perform or save that workspace action. Never fabricate IDs if you can match by title instead."""


def _normalize_category(raw: str | None, title: str = "") -> str:
    """Map action category or task title to one of the 5 workspace categories."""
    for candidate in ((raw or "").strip(), title.strip()):
        if not candidate:
            continue
        lower = candidate.lower()
        for cat in VALID_TASK_CATEGORIES:
            if cat.lower() == lower:
                return cat
        if any(k in lower for k in ("dsa", "study", "exam", "lab", "notes", "algo", "leet", "college", "clg", "math")):
            return "Study"
        if any(k in lower for k in ("game", "gaming", "val", "valorant", "cs2", "rank", "steam", "dc")):
            return "Gaming"
        if any(k in lower for k in ("work", "intern", "job", "resume", "client", "deploy", "meeting")):
            return "Work"
        if any(k in lower for k in ("side", "quest", "project", "build", "hack", "bot", "app")):
            return "Side-Quest"
        if any(k in lower for k in ("gym", "call", "dad", "mom", "errand", "personal", "sleep")):
            return "Personal"
    return "Study"


def _resolve_task_id(payload: dict[str, Any], prefer_active: bool = True) -> int | None:
    """Resolve task ID from explicit ID or fuzzy title match."""
    tasks = list_tasks()
    raw_id = payload.get("task_id", payload.get("id"))
    if raw_id is not None:
        id_str = str(raw_id).strip().lstrip("#")
        if id_str.isdigit():
            tid = int(id_str)
            if any(t["id"] == tid for t in tasks):
                return tid

    title_q = str(payload.get("title") or "").strip().lower()
    if not title_q:
        return None
    ordered = (
        sorted(tasks, key=lambda t: (0 if t["status"] in ("pending", "missed") else 1, t["id"]))
        if prefer_active
        else tasks
    )
    for t in ordered:
        if t["title"].strip().lower() == title_q:
            return t["id"]
    for t in ordered:
        tt = t["title"].strip().lower()
        if title_q in tt or tt in title_q:
            return t["id"]
    return None


def _resolve_reminder_id(payload: dict[str, Any]) -> int | None:
    """Resolve reminder ID from explicit ID or fuzzy title match."""
    reminders = list_reminders()
    raw_id = payload.get("reminder_id", payload.get("id"))
    if raw_id is not None:
        id_str = str(raw_id).strip().lstrip("#")
        if id_str.isdigit():
            rid = int(id_str)
            if any(r["id"] == rid for r in reminders):
                return rid

    title_q = str(payload.get("title") or "").strip().lower()
    if not title_q:
        return None
    ordered = sorted(reminders, key=lambda r: (0 if r["status"] == "active" else 1, r["id"]))
    for r in ordered:
        if r["title"].strip().lower() == title_q:
            return r["id"]
    for r in ordered:
        rt = r["title"].strip().lower()
        if title_q in rt or rt in title_q:
            return r["id"]
    return None


def _execute_action(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Execute one parsed <!--ACTION:...--> payload against the DB."""
    atype = str(payload.get("type") or "").strip().lower()
    if not atype:
        return None

    if atype == "add_task":
        title = str(payload.get("title") or "").strip()
        if not title:
            return {"type": "add_task", "ok": False, "reason": "empty_title"}
        category = _normalize_category(
            str(payload.get("category")) if payload.get("category") is not None else None,
            title=title,
        )
        priority = str(payload.get("priority") or "medium").strip().lower()
        if priority not in ("high", "medium", "low"):
            priority = "medium"
        due_date: str | None = None
        raw_due = payload.get("due_date")
        if isinstance(raw_due, str):
            cand = raw_due.strip()
            if cand and cand.lower() not in {"null", "none"}:
                try:
                    date.fromisoformat(cand[:10])
                    due_date = cand[:10]
                except ValueError:
                    due_date = None
        created = create_task(
            {
                "title": title,
                "category": category,
                "priority": priority,
                "due_date": due_date,
            }
        )
        return {"type": "add_task", "ok": True, "task": created}

    if atype in {"complete_task", "mark_done", "update_task"}:
        raw_status = str(payload.get("status") or "done").strip().lower()
        status = raw_status if raw_status in {"done", "missed", "pending"} else "done"
        tid = _resolve_task_id(payload, prefer_active=(status != "pending"))
        if tid is None:
            return {"type": "complete_task", "ok": False, "reason": "task_not_found"}
        updated = update_task(tid, {"status": status})
        return {"type": "complete_task", "ok": bool(updated), "status": status, "task": updated}

    if atype == "delete_task":
        tid = _resolve_task_id(payload, prefer_active=False)
        if tid is None:
            return {"type": "delete_task", "ok": False, "reason": "task_not_found"}
        ok = delete_task(tid)
        return {"type": "delete_task", "ok": ok, "task_id": tid}

    if atype == "add_reminder":
        title = str(payload.get("title") or "").strip()
        remind_at = str(payload.get("remind_at") or "21:00").strip()
        if not title:
            return {"type": "add_reminder", "ok": False, "reason": "empty_title"}
        repeat_rule = str(payload.get("repeat_rule") or "once").strip().lower()
        if repeat_rule not in {"once", "daily", "weekly"}:
            repeat_rule = "once"
        created = create_reminder(
            {
                "title": title,
                "remind_at": remind_at,
                "repeat_rule": repeat_rule,
                "notes": str(payload.get("notes") or "").strip(),
            }
        )
        return {"type": "add_reminder", "ok": True, "reminder": created}

    if atype == "complete_reminder":
        rid = _resolve_reminder_id(payload)
        if rid is None:
            return {"type": "complete_reminder", "ok": False, "reason": "reminder_not_found"}
        raw_status = str(payload.get("status") or "done").strip().lower()
        status = raw_status if raw_status in {"done", "snoozed", "active"} else "done"
        updated = update_reminder(rid, {"status": status})
        return {"type": "complete_reminder", "ok": bool(updated), "reminder": updated}

    if atype == "create_note":
        title = str(payload.get("title") or "").strip() or "Quick Note"
        content = str(payload.get("content") or "").strip()
        if not content:
            content = f"# {title}\n\n"
        tags = str(payload.get("tags") or "").strip()
        pinned = bool(payload.get("pinned", False))
        created = create_note({"title": title, "content": content, "tags": tags, "pinned": pinned})
        return {"type": "create_note", "ok": True, "note": created}

    if atype in {"set_reminder_pref", "set_reminder_preference"}:
        pref = str(payload.get("preference") or payload.get("value") or "").strip()
        if not pref:
            return {"type": "set_reminder_pref", "ok": False, "reason": "empty_preference"}
        set_meta("reminder_preference", pref)
        return {"type": "set_reminder_pref", "ok": True, "preference": pref}

    return {"type": atype, "ok": False, "reason": "unknown_action"}


def _parse_and_execute_actions(reply_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Strip hidden <!--ACTION:...--> blocks and execute each valid action."""
    executed: list[dict[str, Any]] = []
    for match in _ACTION_BLOCK_RE.finditer(reply_text):
        raw_json = match.group(1).strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except Exception as exc:
            logger.warning("Failed to parse ACTION JSON %r: %s", raw_json, exc)
            continue
        if isinstance(payload, dict):
            try:
                outcome = _execute_action(payload)
                if outcome is not None:
                    executed.append(outcome)
            except Exception as exc:
                logger.warning("Failed to execute ACTION %r: %s", payload, exc)

    clean_reply = _ACTION_BLOCK_RE.sub("", reply_text).strip()
    return clean_reply, executed


def _call_openai_sync(
    prompt_messages: list[dict[str, Any]],
    system_instruction: str,
    *,
    temperature: float = 0.6,
) -> tuple[str | None, str | None, str]:
    """Call OpenAI Chat Completions API if OPENAI_API_KEY is configured."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
    if not api_key:
        return None, "missing_key", model

    messages_payload: list[dict[str, Any]] = [{"role": "system", "content": system_instruction}]
    for m in prompt_messages:
        role = "assistant" if m.get("role") == "assistant" else "user"
        content = str(m.get("content") or "")
        img_b64 = m.get("image_base64")
        img_mime = m.get("image_mime")
        if img_b64 and img_mime:
            parts_oai: list[dict[str, Any]] = []
            if content:
                parts_oai.append({"type": "text", "text": content})
            parts_oai.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{img_mime};base64,{img_b64}"},
                }
            )
            messages_payload.append({"role": role, "content": parts_oai})
        elif content:
            messages_payload.append({"role": role, "content": content})

    try:
        with httpx.Client(timeout=45.0) as client:
            res = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": messages_payload,
                    "temperature": temperature,
                },
            )
            if res.status_code != 200:
                return None, f"http_{res.status_code}: {res.text[:250]}", model
            data = res.json()
            choices = data.get("choices") or []
            if not choices:
                return None, "empty_choices", model
            text = str(choices[0].get("message", {}).get("content") or "").strip()
            return (text or None), (None if text else "empty_text"), model
    except Exception as exc:
        return None, f"network_error: {exc}", model


def _call_gemini_sync(
    prompt_messages: list[dict[str, Any]],
    system_instruction: str,
    *,
    temperature: float = 0.6,
) -> tuple[str | None, str | None, str]:
    """Call Gemini REST API as primary/fallback LLM."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if not api_key:
        return None, "missing_key", model

    contents_payload: list[dict[str, Any]] = []
    for m in prompt_messages:
        content = str(m.get("content") or "")
        parts_gem: list[dict[str, Any]] = []
        if content:
            parts_gem.append({"text": content})
        if m.get("image_base64") and m.get("image_mime"):
            parts_gem.append(
                {
                    "inline_data": {
                        "mime_type": m["image_mime"],
                        "data": m["image_base64"],
                    }
                }
            )
        if not parts_gem:
            continue
        contents_payload.append(
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": parts_gem,
            }
        )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": contents_payload,
        "generationConfig": {"temperature": temperature},
    }

    try:
        with httpx.Client(timeout=45.0) as client:
            res = client.post(url, params={"key": api_key}, json=payload)
            if res.status_code != 200:
                return None, f"http_{res.status_code}: {res.text[:250]}", model
            data = res.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return None, "empty_candidates", model
            parts = candidates[0].get("content", {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts).strip()
            return (text or None), (None if text else "empty_text"), model
    except Exception as exc:
        return None, f"network_error: {exc}", model


def _fallback_reply(message: str, err_reason: str) -> str:
    """Graceful offline reply in Prthith's gaming-room bro voice."""
    return (
        f"yo bro, offline fallback active rn (`{err_reason}`) TwT\n\n"
        f"caught ur message: **{message}**\n"
        "u can still manage all ur HackMD notes, checklist tasks, reminders, and Focus Quest XP right from the dashboard tabs or Telegram commands (`/add`, `/remind`, `/note`, `/focus`) ⚡\n\n"
        "drop `OPENAI_API_KEY` or `GEMINI_API_KEY` in `.env` so my full brain boots back up 🎮"
    )


def get_active_llm_status() -> dict[str, Any]:
    """Return configured LLM provider and active model summary."""
    load_env_file()
    has_openai = bool(os.getenv("OPENAI_API_KEY", "").strip())
    has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
    openai_model = os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
    gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    if has_openai:
        provider = "openai"
        model = openai_model
    elif has_gemini:
        provider = "gemini"
        model = gemini_model
    else:
        provider = "fallback"
        model = "offline"

    return {
        "openai_configured": has_openai,
        "gemini_configured": has_gemini,
        "active_provider": provider,
        "model": model,
    }


def chat(
    message: str,
    source: str = "web",
    image_base64: str | None = None,
    image_mime: str | None = None,
) -> dict[str, Any]:
    """Process a user message (plus optional image) with OpenAI GPT primary + Gemini fallback, execute actions, and persist turns."""
    load_env_file()
    clean_msg = (message or "").strip()
    if not clean_msg:
        if image_base64:
            clean_msg = "Analyze this image and explain it clearly."
        else:
            raise ValueError("Message cannot be empty")

    # Fetch shared history BEFORE inserting this user turn
    history = get_messages(limit=16)
    prompt_messages: list[dict[str, Any]] = [
        {"role": m["role"], "content": m["content"]}
        for m in history
        if m.get("content")
    ]
    user_turn: dict[str, Any] = {"role": "user", "content": clean_msg}
    if image_base64 and image_mime:
        user_turn["image_base64"] = image_base64
        user_turn["image_mime"] = image_mime
    prompt_messages.append(user_turn)

    system_prompt = _build_system_prompt()
    raw_reply: str | None = None
    provider = "fallback"
    model = "offline"
    err_notes: list[str] = []

    if os.getenv("OPENAI_API_KEY", "").strip():
        raw_reply, openai_err, openai_model = _call_openai_sync(prompt_messages, system_prompt)
        if raw_reply:
            provider = "openai"
            model = openai_model
        else:
            err_notes.append(f"openai:{openai_err}")
            logger.warning("OpenAI call failed, trying Gemini fallback: %s", openai_err)

    if not raw_reply and os.getenv("GEMINI_API_KEY", "").strip():
        raw_reply, gemini_err, gemini_model = _call_gemini_sync(prompt_messages, system_prompt)
        if raw_reply:
            provider = "gemini"
            model = gemini_model
        else:
            err_notes.append(f"gemini:{gemini_err}")
            logger.warning("Gemini call failed: %s", gemini_err)

    if raw_reply:
        reply_text, actions = _parse_and_execute_actions(raw_reply)
        if not reply_text:
            reply_text = "done bro ⚡"
    else:
        reply_text = _fallback_reply(clean_msg, ", ".join(err_notes) or "missing_api_keys")
        actions = []

    # Sanitize any accidental double-hyphens or em-dashes outside code fences
    reply_text = reply_text.replace("\u2014", ",")

    stored_user_msg = f"[Photo] {clean_msg}" if (image_base64 and not clean_msg.startswith("[Photo]")) else clean_msg
    user_msg = add_message(role="user", content=stored_user_msg, source=source)
    assistant_msg = add_message(role="assistant", content=reply_text, source=source)

    return {
        "reply": reply_text,
        "provider": provider,
        "model": model,
        "actions": actions,
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "stats": get_stats(),
    }
