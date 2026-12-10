import asyncio
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from pornhub_api import PornhubApi
from pornhub_api.backends.aiohttp import AioHttpBackend

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("adult-inline-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
PUBLIC_BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
BOT_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
AGE_CONFIRMED = set()
http = httpx.AsyncClient(timeout=35)


async def tg(method: str, payload: dict):
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    response = await http.post(f"{BOT_API}/{method}", json=payload)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API error"))
    return data.get("result")


async def search_videos(query: str):
    backend = AioHttpBackend()
    api = PornhubApi(backend=backend)
    try:
        response = await api.search.search(query)
        results = []
        for index, video in enumerate(response.videos[:20]):
            title = str(getattr(video, "title", "Video"))[:240]
            url = str(getattr(video, "url", ""))
            if not url.startswith("https://"):
                continue
            duration = str(getattr(video, "duration", "N/A"))
            views = str(getattr(video, "views", "N/A"))
            rating = str(getattr(video, "rating", "N/A"))
            thumb = getattr(video, "thumb", None)
            item = {
                "type": "article",
                "id": f"ph{index}",
                "title": title,
                "description": f"Duration: {duration} • Views: {views} • Rating: {rating}"[:256],
                "input_message_content": {
                    "message_text": f"<b>{title}</b>\nDuration: {duration}\nViews: {views}\n\n<a href=\"{url}\">Watch on the original site</a>",
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False
                },
                "reply_markup": {
                    "inline_keyboard": [[{"text": "▶ Watch on original site", "url": url}]]
                }
            }
            if isinstance(thumb, str) and thumb.startswith("https://"):
                item["thumbnail_url"] = thumb
            results.append(item)
        return results
    finally:
        await backend.close()


async def register_webhook():
    if not (BOT_TOKEN and WEBHOOK_SECRET and PUBLIC_BASE_URL):
        log.warning("Webhook not registered; configure BOT_TOKEN, WEBHOOK_SECRET and wait for Render URL.")
        return
    await tg("setWebhook", {
        "url": f"{PUBLIC_BASE_URL}/telegram/{WEBHOOK_SECRET}",
        "allowed_updates": ["message", "callback_query", "inline_query"],
        "drop_pending_updates": True
    })


@asynccontextmanager
async def lifespan(app: FastAPI):
    await register_webhook()
    yield
    await http.aclose()


app = FastAPI(title="Telegram Adult Inline Search Bot", lifespan=lifespan)


@app.get("/")
async def root():
    return {"service": "Telegram inline search bot", "status": "running"}


@app.get("/health")
async def health():
    return {"status": "ok", "telegram_configured": bool(BOT_TOKEN)}


async def handle_message(message: dict):
    chat_id = message["chat"]["id"]
    user = message.get("from", {})
    user_id = user.get("id")
    text = (message.get("text") or "").strip()
    if text.startswith("/start"):
        if user_id in AGE_CONFIRMED:
            body = "18+ access confirmed. Search inline by typing @" + (BOT_USERNAME or "your_bot") + " followed by a search phrase."
            keyboard = {"inline_keyboard": [[{"text": "Search videos", "switch_inline_query_current_chat": ""}]]}
        else:
            body = "⚠️ Adults only (18+). By continuing, you confirm that you are at least 18 years old and that viewing this material is legal where you live."
            keyboard = {"inline_keyboard": [[{"text": "I am 18 or older", "callback_data": "age_yes"}], [{"text": "I am under 18", "callback_data": "age_no"}]]}
        await tg("sendMessage", {"chat_id": chat_id, "text": body, "reply_markup": keyboard})
    elif text.startswith("/help"):
        await tg("sendMessage", {"chat_id": chat_id, "text": "Confirm you are 18+ with /start, then use inline search: @" + (BOT_USERNAME or "your_bot") + " search words. Results link to the original website. This bot does not download or bypass site restrictions."})
    else:
        await tg("sendMessage", {"chat_id": chat_id, "text": "Send /start to confirm age and see how to search."})


async def handle_callback(callback: dict):
    user_id = callback.get("from", {}).get("id")
    data = callback.get("data", "")
    if data == "age_yes":
        AGE_CONFIRMED.add(user_id)
        await tg("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "18+ confirmation saved for this bot session."})
        await tg("sendMessage", {"chat_id": callback["message"]["chat"]["id"], "text": "You can now search inline: @" + (BOT_USERNAME or "your_bot") + " followed by your search."})
    elif data == "age_no":
        AGE_CONFIRMED.discard(user_id)
        await tg("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "Access is not available.", "show_alert": True})


async def handle_inline(inline_query: dict):
    user_id = inline_query.get("from", {}).get("id")
    query = (inline_query.get("query") or "").strip()[:100]
    if user_id not in AGE_CONFIRMED:
        await tg("answerInlineQuery", {
            "inline_query_id": inline_query["id"],
            "results": [],
            "cache_time": 0,
            "switch_pm_text": "Open bot and confirm 18+",
            "switch_pm_parameter": "start"
        })
        return
    if not query:
        await tg("answerInlineQuery", {
            "inline_query_id": inline_query["id"],
            "results": [],
            "cache_time": 2,
            "switch_pm_text": "Type a search phrase",
            "switch_pm_parameter": "help"
        })
        return
    try:
        results = await search_videos(query)
        await tg("answerInlineQuery", {
            "inline_query_id": inline_query["id"],
            "results": results[:20],
            "cache_time": 10,
            "is_personal": True
        })
    except Exception:
        log.exception("Search request failed")
        await tg("answerInlineQuery", {"inline_query_id": inline_query["id"], "results": [], "cache_time": 0})


@app.post("/telegram/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if not WEBHOOK_SECRET or secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")
    update = await request.json()
    if "message" in update:
        await handle_message(update["message"])
    elif "callback_query" in update:
        await handle_callback(update["callback_query"])
    elif "inline_query" in update:
        await handle_inline(update["inline_query"])
    return {"ok": True}
