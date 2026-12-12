"""Shared Telegram command & synced AI chat handler for webhook and polling modes."""

from __future__ import annotations

import base64
from datetime import date
import logging
import re
from typing import Any

import httpx

from app.brain import _normalize_category
from app.brain import chat as brain_chat
from app.db import (
    VALID_TASK_CATEGORIES,
    add_feedback,
    create_note,
    create_reminder,
    create_task,
    delete_task,
    get_meta,
    get_stats,
    list_notes,
    list_reminders,
    list_tasks,
    log_focus_session,
    set_meta,
    update_reminder,
    update_task,
)
from app.notifications import send_feedback_whatsapp_alert

logger = logging.getLogger("prthith_telegram_bot")

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"
DEFAULT_PUBLIC_URL = "https://neonmd.ayushetty.me"
MAX_MSG_LEN = 3900


def _split_chunks(text: str, limit: int = MAX_MSG_LEN) -> list[str]:
    """Split long replies cleanly on paragraph or line boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n\n", 0, limit)
        if split_at == -1:
            split_at = remaining.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _tg_call(
    client: httpx.Client,
    token: str,
    method: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Invoke a Telegram Bot API method safely, returning parsed JSON or error dict."""
    if not token:
        return {"ok": False, "error": "missing_token"}
    url = TELEGRAM_API_BASE.format(token=token, method=method)
    try:
        resp = client.post(url, json=payload, timeout=40.0)
        data = resp.json()
    except Exception as exc:
        logger.warning("Telegram API %s request error: %s", method, exc)
        return {"ok": False, "error": str(exc)}
    if not data.get("ok"):
        logger.warning("Telegram API %s error: %s", method, data)
    return data


def send_text(client: httpx.Client, token: str, chat_id: int | str, text: str) -> bool:
    """Send text to Telegram, falling back to plain text if Markdown fails."""
    if not token:
        logger.info("Skipping Telegram sendMessage (TELEGRAM_BOT_TOKEN not set)")
        return False

    all_ok = True
    for chunk in _split_chunks(text):
        res = _tg_call(
            client,
            token,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            },
        )
        if not res.get("ok"):
            res = _tg_call(
                client,
                token,
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )
            if not res.get("ok"):
                all_ok = False
    return all_ok


def _help_text() -> str:
    return (
        "⚡ **NEONMD // PRTHITH.OS Commands**\n\n"
        "• `/tasks` : view active checklist & to-do items\n"
        "• `/add <cat | title | YYYY-MM-DD>` : add task (`Work`, `Gaming`, `Study`, `Personal`, `Side-Quest`)\n"
        "• `/edit <id> <title>` : rename a task\n"
        "• `/done <id>` : mark task done\n"
        "• `/delete <id>` : delete task\n"
        "• `/remind <time | title>` : add a reminder (e.g. `/remind 21:30 | Revise Graphs`)\n"
        "• `/reminders` : list active & snoozed reminders\n"
        "• `/note <title | markdown>` : create a synced HackMD note\n"
        "• Send a **photo** with `/note` (or `save note` / `hackmd`) : convert whiteboard/notes photo to HackMD\n"
        "• `/notes` : view saved HackMD notes\n"
        "• `/focus <mins>` : log a Focus Quest sprint & earn XP\n"
        "• `/feedback <msg>` : send bug report / alert to Ayush\n\n"
        "Or just text normally for synced AI Sidekick chat (DSA, code, tasks, reminders, notes) 🎮"
    )


def _format_tasks_output() -> str:
    pending = list_tasks(status="pending")
    missed = list_tasks(status="missed")
    done = list_tasks(status="done")[:5]
    if not (pending or missed or done):
        return "checklist is empty rn bro, add one with `/add Study | Solve 2 Tree problems` ⚡"

    lines: list[str] = ["✅ **PRTHITH.OS Checklist**\n"]
    if missed:
        lines.append("⚠️ **Missed:**")
        for t in missed[:10]:
            lines.append(f"• `#{t['id']}` [{t['category']}] {t['title']}")
        lines.append("")
    if pending:
        lines.append("🟦 **Pending:**")
        for t in pending[:20]:
            due_part = f" (due {t['due_date']})" if t.get("due_date") else ""
            lines.append(f"• `#{t['id']}` [{t['category']} | {t['priority']}] {t['title']}{due_part}")
        lines.append("")
    if done:
        lines.append("🏁 **Recently Done:**")
        for t in done:
            lines.append(f"• `#{t['id']}` ~~{t['title']}~~")
    return "\n".join(lines).strip()


def _format_reminders_output() -> str:
    active = list_reminders(status="active")
    snoozed = list_reminders(status="snoozed")
    pref = get_meta("reminder_preference") or "Not set"
    if not (active or snoozed):
        return (
            f"⏰ **No active reminders rn**\n"
            f"Saved preference: `{pref}`\n"
            "Add one with `/remind 21:00 | Grind LeetCode daily`"
        )
    lines = ["⏰ **Active Reminders**\n"]
    for r in active:
        lines.append(f"• `#{r['id']}` [{r['remind_at']} | {r['repeat_rule']}] {r['title']}")
    if snoozed:
        lines.append("\n💤 **Snoozed:**")
        for r in snoozed:
            lines.append(f"• `#{r['id']}` [{r['remind_at']}] {r['title']}")
    lines.append(f"\nPref: `{pref}`")
    return "\n".join(lines)


def _download_telegram_photo(
    client: httpx.Client,
    token: str,
    photos: list[dict[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    """Fetch highest-res Telegram PhotoSize via getFile and return (base64, mime, error)."""
    file_id = (photos[-1] or {}).get("file_id")
    if not file_id:
        return None, None, "missing_file_id"

    info = _tg_call(client, token, "getFile", {"file_id": file_id})
    file_path = (info.get("result") or {}).get("file_path") if info.get("ok") else None
    if not file_path:
        return None, None, str(info.get("error") or info.get("description") or "getFile_failed")

    file_url = f"https://api.telegram.org/file/bot{token}/{file_path.lstrip('/')}"
    try:
        resp = client.get(file_url, timeout=40.0)
        if resp.status_code != 200 or not resp.content:
            return None, None, f"download_http_{resp.status_code}"
    except Exception as exc:
        return None, None, str(exc)

    lower = file_path.lower()
    if lower.endswith(".png"):
        mime = "image/png"
    elif lower.endswith(".webp"):
        mime = "image/webp"
    elif lower.endswith(".gif"):
        mime = "image/gif"
    else:
        mime = "image/jpeg"
    return base64.b64encode(resp.content).decode("ascii"), mime, None


def _extract_note_title(markdown_text: str, caption_hint: str) -> str:
    """Derive a clean HackMD note title from generated Markdown heading or caption."""
    for line in (markdown_text or "").splitlines():
        m = re.match(r"^#{1,3}\s+(.+)$", line.strip())
        if m:
            cleaned = re.sub(r"[*`]+", "", m.group(1)).strip()
            if cleaned:
                return cleaned[:120]
    hint = re.sub(r"\b(save note|hackmd)\b", "", caption_hint or "", flags=re.IGNORECASE).strip(" :-|")
    if hint:
        return hint[:80]
    return "Photo Note"


def handle_message(client: httpx.Client, token: str, message: dict[str, Any]) -> dict[str, Any]:
    """Process one Telegram message update and stay 100% synced with the web battlestation."""
    chat_obj = message.get("chat") or {}
    chat_id = chat_obj.get("id")
    if chat_id is None:
        return {"handled": False, "reason": "missing_chat_id"}

    set_meta("last_telegram_chat_id", str(chat_id))

    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        _tg_call(client, token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})
        caption = (message.get("caption") or "").strip()
        img_b64, img_mime, dl_err = _download_telegram_photo(client, token, photos)
        if not img_b64 or not img_mime:
            sent = send_text(client, token, chat_id, f"couldn't grab that photo rn TwT (`{dl_err}`)")
            return {"handled": True, "action": "photo_error", "error": dl_err, "sent": sent}

        cap_low = caption.lower()
        save_to_note = cap_low.startswith("/note") or "save note" in cap_low or "hackmd" in cap_low
        if save_to_note:
            topic_hint = re.sub(r"^/note(?:@\S+)?\s*", "", caption, flags=re.IGNORECASE).strip()
            prompt = (
                "Convert this photo into clean, structured HackMD Markdown notes "
                "(start with a `# Title` heading, use clear sections, bullet points, and fenced code blocks if applicable). "
                "Do not emit ACTION blocks."
            )
            if topic_hint:
                prompt += f" User context: {topic_hint}"
            result = brain_chat(
                message=prompt,
                source="telegram",
                image_base64=img_b64,
                image_mime=img_mime,
            )
            note = None
            for act in result.get("actions") or []:
                if act.get("type") == "create_note" and isinstance(act.get("note"), dict):
                    note = act["note"]
                    break
            if note is None:
                title = _extract_note_title(result["reply"], topic_hint)
                note = create_note({"title": title, "content": result["reply"], "tags": "telegram, photo"})
            sent = send_text(
                client,
                token,
                chat_id,
                f"📝 saved photo to HackMD note `#{note['id']}`: **{note['title']}** (synced to Notes tab ⚡)",
            )
            return {
                "handled": True,
                "action": "photo_note",
                "created": True,
                "note": note,
                "provider": result["provider"],
                "sent": sent,
            }

        prompt = caption or "Analyze this photo and explain it clearly."
        result = brain_chat(
            message=prompt,
            source="telegram",
            image_base64=img_b64,
            image_mime=img_mime,
        )
        sent = send_text(client, token, chat_id, result["reply"])
        return {
            "handled": True,
            "action": "photo_chat",
            "provider": result["provider"],
            "actions": result["actions"],
            "sent": sent,
        }

    text = (message.get("text") or message.get("caption") or "").strip()
    if not text:
        sent = send_text(client, token, chat_id, "drop text or a slash command bro, check `/help` ⚡")
        return {"handled": True, "action": "empty", "sent": sent}

    cmd_token = text.split(maxsplit=1)[0].lower()
    cmd = cmd_token.split("@", 1)[0]

    if cmd in {"/start", "/help"}:
        stats = get_stats()
        intro = (
            f"yo prthith ⚡ **NEONMD // PRTHITH.OS** is online\n"
            f"Stats: `{stats['xp_total']} XP` (Lvl {stats['level']}) | `{stats['streak_days']}d streak`\n\n"
            f"{_help_text()}"
        )
        sent = send_text(client, token, chat_id, intro)
        return {"handled": True, "action": "help", "sent": sent}

    if cmd == "/tasks":
        sent = send_text(client, token, chat_id, _format_tasks_output())
        return {"handled": True, "action": "tasks", "sent": sent}

    if cmd == "/add":
        arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if not arg:
            sent = send_text(
                client,
                token,
                chat_id,
                "Usage: `/add <cat | title | YYYY-MM-DD>`\n"
                f"Categories: {', '.join(VALID_TASK_CATEGORIES)}\n"
                "Example: `/add Study | Solve 3 DP problems | 2026-12-15`",
            )
            return {"handled": True, "action": "add", "created": False, "sent": sent}

        due_date: str | None = None
        if "|" in arg:
            parts = [p.strip() for p in arg.split("|")]
            cat_part = parts[0] if len(parts) >= 1 else ""
            title_part = parts[1] if len(parts) >= 2 else ""
            date_part = parts[2] if len(parts) >= 3 else ""
            if not title_part:
                title_part = cat_part
                cat_part = ""
            if date_part:
                try:
                    date.fromisoformat(date_part[:10])
                    due_date = date_part[:10]
                except ValueError:
                    sent = send_text(
                        client,
                        token,
                        chat_id,
                        "invalid date format bro, use `YYYY-MM-DD` like `/add Study | Revise Graphs | 2026-12-15`",
                    )
                    return {"handled": True, "action": "add", "created": False, "sent": sent}
            category = _normalize_category(cat_part, title=title_part)
        else:
            title_part = arg
            category = _normalize_category("", title=title_part)

        task = create_task({"title": title_part, "category": category, "due_date": due_date})
        due_str = f" (due {task['due_date']})" if task.get("due_date") else ""
        sent = send_text(
            client,
            token,
            chat_id,
            f"➕ added `#{task['id']}` **[{task['category']}] {task['title']}**{due_str} ⚡",
        )
        return {"handled": True, "action": "add", "created": True, "task": task, "sent": sent}

    if cmd == "/edit":
        parts = text.split(maxsplit=2)
        raw_id = parts[1].strip().lstrip("#") if len(parts) > 1 else ""
        new_title = parts[2].strip() if len(parts) > 2 else ""
        if not raw_id.isdigit() or not new_title:
            sent = send_text(client, token, chat_id, "Usage: `/edit <id> <new title>`")
            return {"handled": True, "action": "edit", "updated": False, "sent": sent}
        updated = update_task(int(raw_id), {"title": new_title})
        if not updated:
            sent = send_text(client, token, chat_id, f"task `#{raw_id}` not found TwT")
            return {"handled": True, "action": "edit", "updated": False, "sent": sent}
        sent = send_text(
            client,
            token,
            chat_id,
            f"✏️ updated `#{updated['id']}`: **[{updated['category']}] {updated['title']}**",
        )
        return {"handled": True, "action": "edit", "updated": True, "task": updated, "sent": sent}

    if cmd == "/done":
        parts = text.split(maxsplit=1)
        raw_id = parts[1].strip().lstrip("#") if len(parts) > 1 else ""
        if not raw_id.isdigit():
            sent = send_text(client, token, chat_id, "Usage: `/done <id>` (check IDs with `/tasks`)")
            return {"handled": True, "action": "done", "updated": False, "sent": sent}
        updated = update_task(int(raw_id), {"status": "done"})
        if not updated:
            sent = send_text(client, token, chat_id, f"task `#{raw_id}` not found TwT")
            return {"handled": True, "action": "done", "updated": False, "sent": sent}
        sent = send_text(
            client,
            token,
            chat_id,
            f"✅ ggs! marked `#{updated['id']}` **[{updated['category']}] {updated['title']}** done ⚡",
        )
        return {"handled": True, "action": "done", "updated": True, "task": updated, "sent": sent}

    if cmd == "/delete":
        parts = text.split(maxsplit=1)
        raw_id = parts[1].strip().lstrip("#") if len(parts) > 1 else ""
        if not raw_id.isdigit():
            sent = send_text(client, token, chat_id, "Usage: `/delete <id>`")
            return {"handled": True, "action": "delete", "deleted": False, "sent": sent}
        tid = int(raw_id)
        ok = delete_task(tid)
        if not ok:
            sent = send_text(client, token, chat_id, f"task `#{tid}` not found TwT")
            return {"handled": True, "action": "delete", "deleted": False, "sent": sent}
        sent = send_text(client, token, chat_id, f"🗑️ deleted task `#{tid}`")
        return {"handled": True, "action": "delete", "deleted": True, "task_id": tid, "sent": sent}

    if cmd == "/reminders":
        sent = send_text(client, token, chat_id, _format_reminders_output())
        return {"handled": True, "action": "reminders", "sent": sent}

    if cmd == "/remind":
        arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if not arg:
            sent = send_text(
                client,
                token,
                chat_id,
                "Usage: `/remind <time | title>` (or `/remind <time | title | daily|weekly|once>`)\n"
                "Example: `/remind 21:30 | Grind 2 LeetCode mediums | daily`",
            )
            return {"handled": True, "action": "remind", "created": False, "sent": sent}

        if arg.lower().startswith("pref "):
            pref_val = arg[5:].strip()
            set_meta("reminder_preference", pref_val)
            sent = send_text(client, token, chat_id, f"⏰ saved reminder pref: **{pref_val}**")
            return {"handled": True, "action": "remind_pref", "preference": pref_val, "sent": sent}

        if arg.lower().startswith("done "):
            rid_str = arg[5:].strip().lstrip("#")
            if rid_str.isdigit():
                updated = update_reminder(int(rid_str), {"status": "done"})
                if updated:
                    sent = send_text(client, token, chat_id, f"✅ reminder `#{updated['id']}` marked done!")
                    return {"handled": True, "action": "remind_done", "reminder": updated, "sent": sent}

        if "|" in arg:
            parts = [p.strip() for p in arg.split("|")]
            remind_at = parts[0] or "21:00"
            title = parts[1] if len(parts) >= 2 and parts[1] else "Study Reminder"
            repeat_rule = parts[2].lower() if len(parts) >= 3 and parts[2].lower() in {"once", "daily", "weekly"} else "once"
        else:
            remind_at = "21:00"
            title = arg
            repeat_rule = "once"

        rem = create_reminder({"title": title, "remind_at": remind_at, "repeat_rule": repeat_rule})
        sent = send_text(
            client,
            token,
            chat_id,
            f"⏰ reminder `#{rem['id']}` set for **{rem['remind_at']}** ({rem['repeat_rule']}): {rem['title']} ⚡",
        )
        return {"handled": True, "action": "remind", "created": True, "reminder": rem, "sent": sent}

    if cmd == "/notes":
        notes = list_notes()
        if not notes:
            sent = send_text(client, token, chat_id, "no HackMD notes saved yet, create one with `/note Title | markdown content`")
            return {"handled": True, "action": "notes", "sent": sent}
        lines = ["📝 **HackMD Notes**\n"]
        for n in notes[:15]:
            pin = "📌 " if n.get("pinned") else ""
            tags = f" `[{n['tags']}]`" if n.get("tags") else ""
            lines.append(f"• `#{n['id']}` {pin}**{n['title']}**{tags}")
        sent = send_text(client, token, chat_id, "\n".join(lines))
        return {"handled": True, "action": "notes", "sent": sent}

    if cmd == "/note":
        arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if not arg:
            sent = send_text(
                client,
                token,
                chat_id,
                "Usage: `/note <title | markdown>`\nExample: `/note DP Patterns | ## 0/1 Knapsack\\n- State: dp[i][w]`",
            )
            return {"handled": True, "action": "note", "created": False, "sent": sent}
        if "|" in arg:
            title_part, md_part = [p.strip() for p in arg.split("|", 1)]
            title = title_part or "Quick Note"
            content = md_part or f"# {title}\n"
        else:
            title = arg[:60]
            content = f"# {title}\n\n{arg}\n"
        note = create_note({"title": title, "content": content, "tags": "telegram"})
        sent = send_text(
            client,
            token,
            chat_id,
            f"📝 saved HackMD note `#{note['id']}`: **{note['title']}** (synced to Notes tab ⚡)",
        )
        return {"handled": True, "action": "note", "created": True, "note": note, "sent": sent}

    if cmd == "/focus":
        parts = text.split(maxsplit=2)
        raw_mins = parts[1].strip() if len(parts) > 1 else "25"
        label = parts[2].strip() if len(parts) > 2 else "Telegram Focus Quest"
        if not raw_mins.isdigit():
            sent = send_text(client, token, chat_id, "Usage: `/focus <mins> [optional label]` e.g. `/focus 25 DSA Trees`")
            return {"handled": True, "action": "focus", "logged": False, "sent": sent}
        mins = max(1, min(int(raw_mins), 240))
        session = log_focus_session(label=label, duration_mins=mins)
        stats = get_stats()
        sent = send_text(
            client,
            token,
            chat_id,
            f"⚡ **Focus Quest Logged!** {mins}m ({session['label']})\n"
            f"+{session['xp_earned']} XP earned! Total: **{stats['xp_total']} XP** (Lvl {stats['level']}, {stats['streak_days']}d streak) 🔥",
        )
        return {"handled": True, "action": "focus", "logged": True, "session": session, "stats": stats, "sent": sent}

    if cmd == "/feedback":
        fb_msg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if not fb_msg:
            sent = send_text(client, token, chat_id, "Usage: `/feedback <your bug report or idea>`")
            return {"handled": True, "action": "feedback", "saved": False, "sent": sent}
        item = add_feedback(message=fb_msg, source="telegram")
        send_feedback_whatsapp_alert(item)
        sent = send_text(client, token, chat_id, f"🐛 logged feedback `#{item['id']}` and pinged Ayush on WhatsApp 🙏")
        return {"handled": True, "action": "feedback", "saved": True, "feedback": item, "sent": sent}

    # Normal synced AI chat
    _tg_call(client, token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})
    result = brain_chat(message=text, source="telegram")
    sent = send_text(client, token, chat_id, result["reply"])
    return {
        "handled": True,
        "action": "chat",
        "provider": result["provider"],
        "actions": result["actions"],
        "user_message_id": result["user_message"]["id"],
        "assistant_message_id": result["assistant_message"]["id"],
        "sent": sent,
    }
