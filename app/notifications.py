"""Fail-safe notification helpers (OpenWA WhatsApp alerts)."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

from app.db import load_env_file

logger = logging.getLogger(__name__)


def send_feedback_whatsapp_alert(feedback: dict[str, Any]) -> bool:
    """Send a WhatsApp alert via OpenWA when feedback is submitted.

    Reads OPENWA_* strictly from environment variables so zero secrets or
    phone numbers exist in source code. Never raises if OpenWA is offline.
    """
    load_env_file()
    openwa_url = os.getenv("OPENWA_URL", "").strip()
    api_key = os.getenv("OPENWA_API_KEY", "").strip()
    session_id = os.getenv("OPENWA_SESSION_ID", "").strip()
    notify_chat = os.getenv("OPENWA_NOTIFY_CHAT", "").strip()

    if not (openwa_url and session_id and notify_chat):
        return False

    base = openwa_url.rstrip("/")
    if not base.endswith("/api"):
        base = f"{base}/api"
    endpoint = f"{base}/sessions/{session_id}/messages/send-text"

    fb_id = feedback.get("id", "?")
    source = feedback.get("source", "web")
    message = str(feedback.get("message", "")).strip()
    alert_text = f"NEONMD // PRTHITH.OS Feedback (#{fb_id}, {source})\n\n{message}"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["x-api-key"] = api_key

    try:
        resp = httpx.post(
            endpoint,
            headers=headers,
            json={"chatId": notify_chat, "text": alert_text},
            timeout=5.0,
        )
        if 200 <= resp.status_code < 300:
            return True
        logger.warning("OpenWA alert returned HTTP %s: %s", resp.status_code, resp.text[:200])
        return False
    except Exception as exc:
        logger.warning("OpenWA alert failed: %s", exc)
        return False
