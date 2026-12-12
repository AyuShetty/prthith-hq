"""Telegram Bot polling runner for NEONMD // PRTHITH.OS.

Shares the exact same database (`app.db`), `app.brain`, and
`app.telegram_handler` as the FastAPI web app & webhook so Telegram and Web UI
stay 100% synchronized.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

import httpx

from app.db import init_db, load_env_file
from app.telegram_handler import (  # noqa: F401
    MAX_MSG_LEN,
    TELEGRAM_API_BASE,
    _split_chunks,
    _tg_call,
    handle_message,
    send_text,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("prthith_telegram_bot")


def run_polling() -> None:
    """Start long-polling loop against Telegram Bot API."""
    load_env_file()
    init_db()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN is not set. Add it to .env and retry.")
        sys.exit(1)

    logger.info("Starting NEONMD // PRTHITH.OS Telegram Bot polling loop...")
    offset: int | None = None

    with httpx.Client(timeout=45.0) as client:
        me = _tg_call(client, token, "getMe", {})
        if me.get("ok"):
            bot_user = me["result"].get("username", "unknown")
            logger.info("Connected as @%s", bot_user)

        while True:
            try:
                payload: dict[str, Any] = {"timeout": 30, "allowed_updates": ["message"]}
                if offset is not None:
                    payload["offset"] = offset
                url = TELEGRAM_API_BASE.format(token=token, method="getUpdates")
                resp = client.post(url, json=payload, timeout=40.0)
                data = resp.json()
                if not data.get("ok"):
                    logger.warning("getUpdates returned not ok: %s", data)
                    time.sleep(3)
                    continue

                for update in data.get("result", []):
                    offset = update["update_id"] + 1
                    if "message" in update:
                        try:
                            handle_message(client, token, update["message"])
                        except Exception as exc:
                            logger.exception("Error handling update %s: %s", update["update_id"], exc)
            except (httpx.RequestError, httpx.TimeoutException) as exc:
                logger.warning("Telegram polling network hiccup: %s", exc)
                time.sleep(4)
            except KeyboardInterrupt:
                logger.info("Telegram bot stopped by user.")
                break
            except Exception as exc:
                logger.exception("Unexpected polling error: %s", exc)
                time.sleep(5)


if __name__ == "__main__":
    run_polling()
