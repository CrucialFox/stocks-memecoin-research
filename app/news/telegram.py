"""Minimal Telegram Bot API client (standard library only).

The bot token is a secret: it is read from TELEGRAM_BOT_TOKEN, never logged, never cached and
redacted from every error message.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

API = "https://api.telegram.org"


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, token: str, timeout: float = 40.0):
        if not token or ":" not in token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is missing or malformed (expected '<digits>:<letters>').")
        self._token = token
        self.timeout = timeout

    def _redact(self, s: str) -> str:
        return s.replace(self._token, "<token>")

    def call(self, method: str, payload: dict | None = None) -> dict | list:
        req = urllib.request.Request(f"{API}/bot{self._token}/{method}", data=json.dumps(payload or {}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                desc = json.loads(e.read().decode("utf-8")).get("description", "")
            except Exception:
                desc = ""
            raise TelegramError(self._redact(f"Telegram {method} failed: HTTP {e.code} {desc}".strip())) from None
        except Exception as e:  # network/TLS/timeout
            raise TelegramError(self._redact(f"Telegram {method} failed: {type(e).__name__}: {e}")) from None
        if not body.get("ok"):
            raise TelegramError(self._redact(f"Telegram {method} failed: {body.get('description', 'unknown error')}"))
        return body["result"]

    def get_me(self) -> dict:
        return self.call("getMe")  # type: ignore[return-value]

    def get_updates(self, wait_seconds: int = 0) -> list:
        return self.call("getUpdates", {"timeout": wait_seconds, "allowed_updates": ["message"]})  # type: ignore[return-value]

    def send_message(self, chat_id: str | int, text: str) -> dict:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                         "link_preview_options": {"is_disabled": True}})  # type: ignore[return-value]


def private_chats(updates: list) -> list[dict]:
    """Distinct private chats that messaged the bot, most recent first."""
    seen, out = set(), []
    for u in reversed(updates):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private" and chat.get("id") not in seen:
            seen.add(chat["id"])
            out.append(chat)
    return out
