"""Send one operational alert to Telegram and email.

  python -m maintenance.alerts --test   # one test message on every configured channel

Telegram: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (comma / semicolon / whitespace separated).
Email: SMTP_HOST (plus the other SMTP_* / EMAIL_* settings) and ALERT_EMAIL_TO (comma separated).
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import urllib.parse
import urllib.request

# /app/email_engine has no __init__.py, so it is a namespace package around the real one.
from email_engine.email_engine.adapters import SMTPDispatchAdapter

log = logging.getLogger("maintenance.alerts")

TELEGRAM_LIMIT = 4096
ICONS = {"critical": "❌", "warning": "⚠️", "info": "ℹ️"}


def _telegram(message: str):
    """Returns (status, number of chats reached)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chats = [c for c in re.split(r"[,;\s]+", os.environ.get("TELEGRAM_CHAT_ID", "")) if c]
    if not token or not chats:
        return "not configured", 0
    sent = 0
    for chat in chats:
        try:
            data = urllib.parse.urlencode(
                {"chat_id": chat, "text": message[:TELEGRAM_LIMIT], "disable_web_page_preview": "true"}
            ).encode()
            request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
            with urllib.request.urlopen(request, timeout=15):
                sent += 1
        except Exception as exc:  # noqa: BLE001
            # The exception text and URL can hold the bot token: log the type and status only.
            log.warning("Telegram send failed: %s status=%s", type(exc).__name__, getattr(exc, "code", None))
    return ("sent" if sent == len(chats) else "failed"), sent


def _email(subject: str, message: str):
    """Returns (status, number of addresses reached)."""
    addresses = [a.strip() for a in os.environ.get("ALERT_EMAIL_TO", "").split(",") if a.strip()]
    if not addresses or not os.environ.get("SMTP_HOST"):
        return "not configured", 0
    sent = 0
    for address in addresses:
        try:
            result = SMTPDispatchAdapter().send(
                to_email=address, subject=subject, html_body="", text_body=message
            )
            sent += bool(result.ok)
        except Exception as exc:  # noqa: BLE001 - e.g. a bad SMTP_PORT or address
            log.warning("Email send failed: %s", type(exc).__name__)
    return ("sent" if sent == len(addresses) else "failed"), sent


def send(level: str, title: str, text: str) -> dict:
    """Returns {"telegram": status, "email": status}; raises if nothing at all was sent."""
    subject = " ".join(f"[{level.upper()}] {title}".split())  # header values cannot hold newlines
    message = f"{ICONS.get(level, ICONS['info'])} {subject}\n\n{text}"
    telegram, telegram_sent = _telegram(message)
    email, email_sent = _email(subject, message)
    result = {"telegram": telegram, "email": email}
    if not telegram_sent + email_sent:
        raise RuntimeError(f"alert not sent: telegram {telegram}, email {email}")
    if "failed" in result.values():
        log.warning("alert only partly sent: telegram %s, email %s", telegram, email)
    return result


def send_test() -> dict:
    """A marked test message; raises if any configured channel fails."""
    result = send("info", "TEST alert", "This is a TEST of the maintenance alerts. No action needed.")
    if "failed" in result.values():
        raise RuntimeError(f"test alert failed: {result}")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m maintenance.alerts")
    parser.add_argument("--test", action="store_true", required=True, help="send a test message")
    parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        print(send_test())
    except RuntimeError as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
