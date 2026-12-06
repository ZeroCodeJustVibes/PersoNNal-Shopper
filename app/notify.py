"""Alert delivery: Telegram bot and/or ntfy.sh (any ntfy server)."""
from __future__ import annotations

import html
import logging

import httpx

from .config import get_setting

log = logging.getLogger("shopper.notify")


def channels() -> list[str]:
    out = []
    if get_setting("telegram_bot_token") and get_setting("telegram_chat_id"):
        out.append("telegram")
    if get_setting("ntfy_url"):
        out.append("ntfy")
    return out


async def send(title: str, message: str = "", url: str = "") -> list[str]:
    """Send to every configured channel. Returns the channels that succeeded."""
    ok: list[str] = []
    base = (get_setting("public_base_url") or "").rstrip("/")
    async with httpx.AsyncClient(timeout=20) as c:
        token, chat = get_setting("telegram_bot_token"), get_setting("telegram_chat_id")
        if token and chat:
            text = f"<b>{html.escape(title)}</b>"
            if message:
                text += f"\n{html.escape(message)}"
            if url:
                text += f'\n<a href="{html.escape(url, quote=True)}">Open offer</a>'
            if base:
                text += f' · <a href="{html.escape(base, quote=True)}">Dashboard</a>'
            try:
                r = await c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                 json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": False})
                if r.status_code == 200 and r.json().get("ok"):
                    ok.append("telegram")
                else:
                    log.warning("Telegram send failed: %s", r.text[:200])
            except httpx.HTTPError as e:
                log.warning("Telegram send failed: %s", e)
        ntfy = get_setting("ntfy_url")
        if ntfy:
            headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Tags": "shopping_cart"}
            if url:
                headers["Click"] = url
            try:
                r = await c.post(ntfy, content=(message or title).encode("utf-8"), headers=headers)
                if r.status_code < 300:
                    ok.append("ntfy")
                else:
                    log.warning("ntfy send failed: HTTP %s", r.status_code)
            except httpx.HTTPError as e:
                log.warning("ntfy send failed: %s", e)
    return ok
