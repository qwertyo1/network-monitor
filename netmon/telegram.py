"""Async Telegram Bot API client with token-safe error handling."""

from __future__ import annotations

import json
import re
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx

_TOKEN_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


class TelegramError(RuntimeError):
    """Sanitized Telegram API or transport error (never leaks bot token)."""


def sanitize_error_text(text: str) -> str:
    """Redact bot token if present in an exception message or URL."""
    return _TOKEN_URL_RE.sub("bot<REDACTED>", text)


class TelegramClient:
    """Minimal async wrapper around Telegram Bot HTTP API."""

    def __init__(self, token: str, timeout_sec: float = 30.0) -> None:
        self._base_url = f"https://api.telegram.org/bot{token}"
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=10.0))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, method: str, **kwargs: Any) -> Any:
        url = f"{self._base_url}/{method}"
        try:
            resp = await self._client.post(url, **kwargs)
        except httpx.HTTPError as exc:
            raise TelegramError(f"Telegram transport error on {method}: {sanitize_error_text(str(exc))}") from None

        try:
            payload = resp.json()
        except ValueError:
            raise TelegramError(f"Telegram HTTP {resp.status_code} on {method} (non-JSON body)") from None

        if not resp.is_success or not payload.get("ok"):
            desc = sanitize_error_text(str(payload.get("description", f"HTTP {resp.status_code}")))
            raise TelegramError(f"Telegram API error on {method}: {desc}")
        return payload.get("result")

    async def set_my_commands(self) -> None:
        commands = [
            {"command": "status", "description": "Текущий статус сети и последний speedtest"},
            {"command": "report", "description": "Сформировать отчёт и графики за 24 часа"},
            {"command": "speedtest", "description": "Запустить замер скорости прямо сейчас"},
            {"command": "help", "description": "Список команд бота"},
        ]
        await self._post("setMyCommands", json={"commands": commands})

    async def send_message(self, chat_id: int, html_text: str) -> dict[str, Any]:
        return await self._post(
            "sendMessage",
            json={
                "chat_id": chat_id,
                "text": html_text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    async def send_media_group(
        self,
        chat_id: int,
        image_paths: list[Path],
        caption_html: str,
    ) -> list[dict[str, Any]]:
        if not image_paths:
            raise ValueError("image_paths must not be empty")

        media: list[dict[str, Any]] = []
        with ExitStack() as stack:
            files: dict[str, tuple[str, Any, str]] = {}
            for idx, path in enumerate(image_paths):
                attach_key = f"photo{idx}"
                fh = stack.enter_context(path.open("rb"))
                files[attach_key] = (path.name, fh, "image/png")
                item: dict[str, Any] = {
                    "type": "photo",
                    "media": f"attach://{attach_key}",
                }
                if idx == 0 and caption_html:
                    item["caption"] = caption_html
                    item["parse_mode"] = "HTML"
                media.append(item)

            return await self._post(
                "sendMediaGroup",
                data={"chat_id": str(chat_id), "media": json.dumps(media, ensure_ascii=False)},
                files=files,
            )

    async def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset
        url = f"{self._base_url}/getUpdates"
        try:
            resp = await self._client.post(
                url,
                json=payload,
                timeout=httpx.Timeout(timeout + 10.0, connect=10.0),
            )
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"Telegram polling error: {sanitize_error_text(str(exc))}") from None

        if not resp.is_success or not data.get("ok"):
            desc = sanitize_error_text(str(data.get("description", f"HTTP {resp.status_code}")))
            raise TelegramError(f"Telegram polling API error: {desc}")
        return list(data.get("result", []))
