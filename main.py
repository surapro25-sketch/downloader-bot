import os
import re
import time
import uuid
import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, Request, HTTPException

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("movie-inline-bot")
app = FastAPI(title="Telegram Inline Movie & Episode Bot")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
BOT_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL", "")
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "")
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0") or "0")
BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@")
DB_PATH = os.getenv("DATABASE_PATH", "/app/storage/catalog.db")
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS media (
            media_key TEXT PRIMARY KEY,
            media_type TEXT NOT NULL,
            tmdb_id INTEGER NOT NULL,
            season INTEGER,
            episode INTEGER,
            file_id TEXT NOT NULL,
            added_by INTEGER NOT NULL,
            added_at INTEGER NOT NULL
        )""")

async def tg(method: str, payload: dict):
    async with httpx.AsyncClient(timeout=40) as client:
        response = await client.post(f"{BOT_API}/{method}", json=payload)
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("description", "Telegram API error"))
        return data.get("result")

async def tmdb(path: str, params: dict = None):
    if not TMDB_API_KEY:
        raise RuntimeError("TMDB_API_KEY is not configured")
    query = dict(params or {})
    query["api_key"] = TMDB_API_KEY
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(f"https://api.themoviedb.org/3{path}", params=query)
        response.raise_for_status()
        return response.json()

def clean_query(q: str) -> str:
    return re.sub(r"\\s+", " ", (q or "").strip())[:100]

def media_key(kind: str, tmdb_id: int, season=None, episode=None) -> str:
    if kind == "movie":
        return f"movie:{tmdb_id}"
    return f"tv:{tmdb_id}:S{int(season):02d}E{int(episode):02d}"

def find_file(key: str):
    with db() as conn:
        row = conn.execute("SELECT file_id FROM media WHERE media_key=?", (key,)).fetchone()
    return row["file_id"] if row else None

def store_file(key: str, kind: str, tmdb_id: int, file_id: str, user_id: int, season=None, episode=None):
    with db() as conn:
        conn.execute("""INSERT INTO media(media_key,media_type,tmdb_id,season,episode,file_id,added_by,added_at)
          VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(media_key) DO UPDATE SET
          file_id=excluded.file_id, added_by=excluded.added_by, added_at=excluded.added_at""",
          (key, kind, tmdb_id, season, episode, file_id, user_id, int(time.time())))

def poster_url(path):
    return f"https://image.tmdb.org/t/p/w500{path}" if path else "https://placehold.co/500x750?text=No+Poster"

def article_result(result_id: str, title: str, description: str, message: str, keyboard=None, thumb=None):
    item = {
        "type": "article", "id": result_id[:64], "title": title[:256],
        "description": description[:256],
        "input_message_content": {"message_text": message, "parse_mode": "HTML", "disable_web_page_preview": False}
    }
    if keyboard:
        item["reply_markup"] = keyboard
    if thumb:
        item["thumbnail_url"] = thumb
    return item

def cached_video_result(result_id: str, file_id: str, title: str, description: str):
    return {
        "type": "video", "id": result_id[:64], "video_file_id": file_id,
        "title": title[:256], "description": description[:256],
        "caption": f"<b>{title}</b>\n{description}\n\nAuthorized catalog delivery",
        "parse_mode": "HTML"
    }

async def movie_results(query: str):
    data = await tmdb("/search/movie", {"query": query, "include_adult": "false", "page": 1})
    results = []
    for movie in data.get("results", [])[:8]:
        mid = movie["id"]
        title = movie.get("title") or "Untitled movie"
        year = (movie.get("release_date") or "")[:4]
        overview = movie.get("overview") or "No synopsis available."
        desc = f"Movie • {year} • {overview[:130]}"
        key = media_key("movie", mid)
        file_id = find_file(key)
        if file_id:
            results.append(cached_video_result(f"m{mid}", file_id, title, desc))
        else:
            message = (
                f"<b>{title}</b> ({year or 'Year unknown'})\n\n{overview[:700]}\n\n"
                "ℹ️ This title is in the catalogue, but an authorized video file has not been added yet."
            )
            results.append(article_result(f"m{mid}", f"🎬 {title} ({year or '—'})", desc,
                                          message, thumb=poster_url(movie.get("poster_path"))))
    return results

async def tv_results(query: str):
    # Accept "show name S01E02" as well as an ordinary show title.
    match = re.match(r"^(.*?)\\s+[sS](\\d{1,2})[eE](\\d{1,2})$", query)
    show_query = clean_query(match.group(1)) if match else query
    data = await tmdb("/search/tv", {"query": show_query, "page": 1})
    results = []
    for show in data.get("results", [])[:5]:
        sid = show["id"]
        name = show.get("name") or "Untitled series"
        poster = poster_url(show.get("poster_path"))
        overview = show.get("overview") or "No synopsis available."
        if match:
            season_num, episode_num = int(match.group(2)), int(match.group(3))
            try:
                season_data = await tmdb(f"/tv/{sid}/season/{season_num}")
                episode = next((e for e in season_data.get("episodes", []) if e.get("episode_number") == episode_num), None)
            except Exception:
                episode = None
            if episode:
                ep_title = episode.get("name") or f"Episode {episode_num}"
                key = media_key("tv", sid, season_num, episode_num)
                file_id = find_file(key)
                desc = f"{name} • S{season_num:02d}E{episode_num:02d}"
                if file_id:
                    results.append(cached_video_result(f"e{sid}-{season_num}-{episode_num}", file_id, f"{name} — {ep_title}", desc))
                else:
                    msg = f"<b>{name}</b>\n<b>{desc} — {ep_title}</b>\n\n{episode.get('overview') or overview}\n\nNo authorized video file is available in the bot catalogue yet."
                    results.append(article_result(f"e{sid}-{season_num}-{episode_num}", f"📺 {name} — {desc}", desc, msg, thumb=poster))
            continue

        details = await tmdb(f"/tv/{sid}")
        seasons = int(details.get("number_of_seasons") or 0)
        results.append(article_result(f"tv{sid}", f"📺 {name}", f"TV series • {seasons} seasons • {overview[:100]}",
                                      f"<b>{name}</b>\n{overview[:600]}\n\nSearch a specific episode like: <code>{name} S01E01</code>",
                                      thumb=poster))
        if seasons > 0:
            try:
                season_data = await tmdb(f"/tv/{sid}/season/1")
                for ep in season_data.get("episodes", [])[:6]:
                    en = int(ep.get("episode_number") or 0)
                    if not en:
                        continue
                    key = media_key("tv", sid, 1, en)
                    file_id = find_file(key)
                    epname = ep.get("name") or f"Episode {en}"
                    desc = f"{name} • S01E{en:02d}"
                    if file_id:
                        results.append(cached_video_result(f"e{sid}-1-{en}", file_id, f"{name} — {epname}", desc))
                    else:
                        msg = f"<b>{name}</b>\n<b>{desc} — {epname}</b>\n\n{ep.get('overview') or 'Episode information'}\n\nNo authorized video file is available in the bot catalogue yet."
                        results.append(article_result(f"e{sid}-1-{en}", f"▶️ {desc} — {epname}", desc, msg, thumb=poster))
    return results[:20]

async def answer_inline(inline_query):
    query = clean_query(inline_query.get("query", ""))
    if not query:
        await tg("answerInlineQuery", {"inline_query_id": inline_query["id"], "results": [], "cache_time": 2,
             "switch_pm_text": "Type a movie or series name", "switch_pm_parameter": "help"})
        return
    try:
        # Search movies and TV in parallel; episode syntax narrows to TV.
        if re.search(r"\\s+[sS]\\d{1,2}[eE]\\d{1,2}$", query):
            results = await tv_results(query)
        else:
            movie, tv = await asyncio.gather(movie_results(query), tv_results(query), return_exceptions=True)
            results = (movie if isinstance(movie, list) else []) + (tv if isinstance(tv, list) else [])
        await tg("answerInlineQuery", {"inline_query_id": inline_query["id"], "results": results[:50],
                                       "cache_time": 15, "is_personal": True})
    except Exception:
        log.exception("Inline search failed")
        await tg("answerInlineQuery", {"inline_query_id": inline_query["id"], "results": [],
                                       "cache_time": 2, "is_personal": True})

def parse_addfile(command: str):
    # /addfile movie:550 OR /addfile tv:1399 S01E02
    parts = (command or "").split()
    if len(parts) < 2:
        return None
    match = re.fullmatch(r"(movie|tv):(\\d+)", parts[1], re.I)
    if not match:
        return None
    kind, tmdb_id = match.group(1).lower(), int(match.group(2))
    if kind == "movie":
        return kind, tmdb_id, None, None
    if len(parts) < 3:
        return None
    ep = re.fullmatch(r"S(\\d{1,2})E(\\d{1,2})", parts[2], re.I)
    if not ep:
        return None
    return kind, tmdb_id, int(ep.group(1)), int(ep.group(2))

async def handle_message(message):
    chat_id = message["chat"]["id"]
    user_id = message.get("from", {}).get("id", 0)
    text = message.get("text") or message.get("caption") or ""
    if text.startswith("/start"):
        await tg("sendMessage", {"chat_id": chat_id,
            "text": "🎬 <b>Movie & Episode Search</b>\n\nUse inline search: type <code>@"
                    + (BOT_USERNAME or "YourBotUsername") + " movie name</code> in any chat.\n"
                    "For episodes, search <code>Series Name S01E02</code>.\n\n"
                    "Only authorized catalogue files can be played or delivered.",
            "parse_mode": "HTML"})
        return
    if text.startswith("/help"):
        await tg("sendMessage", {"chat_id": chat_id,
            "text": "Inline: @botname movie or series title\nEpisode: @botname Series Name S01E02\n"
                    "Admin: reply to an authorized video with /addfile movie:TMDB_ID or /addfile tv:TMDB_ID S01E02",
            "parse_mode": "HTML"})
        return
    if text.startswith("/addfile"):
        if not ADMIN_USER_ID or user_id != ADMIN_USER_ID:
            await tg("sendMessage", {"chat_id": chat_id, "text": "This command is admin-only."})
            return
        video = message.get("video") or message.get("document")
        if not video and message.get("reply_to_message"):
            replied = message["reply_to_message"]
            video = replied.get("video") or replied.get("document")
        if not video:
            await tg("sendMessage", {"chat_id": chat_id, "text": "Reply to an authorized video file with the /addfile command in its caption or as a reply."})
            return
        parsed = parse_addfile(text)
        if not parsed:
            await tg("sendMessage", {"chat_id": chat_id, "text": "Format: /addfile movie:550 OR /addfile tv:1399 S01E02"})
            return
        kind, mid, season, episode = parsed
        key = media_key(kind, mid, season, episode)
        store_file(key, kind, mid, video["file_id"], user_id, season, episode)
        await tg("sendMessage", {"chat_id": chat_id, "text": f"✅ Saved authorized media as <code>{key}</code>", "parse_mode": "HTML"})
        return
    await tg("sendMessage", {"chat_id": chat_id, "text": "Use inline mode: type @"
        + (BOT_USERNAME or "YourBotUsername") + " followed by a movie or series title."})

@app.on_event("startup")
async def startup():
    init_db()
    if BOT_TOKEN and PUBLIC_BASE_URL and WEBHOOK_SECRET:
        webhook = f"{PUBLIC_BASE_URL}/telegram/webhook/{WEBHOOK_SECRET}"
        await tg("setWebhook", {"url": webhook, "allowed_updates": ["message", "inline_query"]})
        log.info("Telegram webhook registered")
    else:
        log.warning("Webhook registration skipped: configure bot token, public URL and webhook secret")

@app.get("/")
def root():
    return {"service": "Telegram Inline Movie & Episode Bot", "status": "running"}

@app.get("/health")
def health():
    return {"status": "ok", "tmdb_configured": bool(TMDB_API_KEY), "inline_mode": True}

@app.post("/telegram/webhook/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if not WEBHOOK_SECRET or secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")
    update = await request.json()
    if update.get("inline_query"):
        await answer_inline(update["inline_query"])
    elif update.get("message"):
        await handle_message(update["message"])
    return {"ok": True}
