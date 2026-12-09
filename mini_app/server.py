"""HTTP API and static host for the Telegram Mini App."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import mimetypes
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web


def _db(db_path: Path):
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def ensure_schema(db_path: Path):
    with _db(db_path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
        additions = {
            "status": "TEXT NOT NULL DEFAULT 'published'",
            "source_url": "TEXT",
            "source_key": "TEXT",
            "source_post_id": "TEXT",
            "registration_url": "TEXT",
            "photo_url": "TEXT",
            "recap": "TEXT NOT NULL DEFAULT ''",
            "speakers": "TEXT NOT NULL DEFAULT ''",
            "recommendation": "TEXT NOT NULL DEFAULT ''",
        }
        for column, definition in additions.items():
            if column not in columns:
                db.execute(f"ALTER TABLE events ADD COLUMN {column} {definition}")
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source_post
            ON events(source_key, source_post_id)
        """)


def validate_init_data(init_data: str, token: str):
    if not init_data or not token:
        return None
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = fields.pop("hash")
        auth_date = int(fields.get("auth_date", "0"))
        if time.time() - auth_date > 86_400 or auth_date > time.time() + 60:
            return None
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(received_hash, expected_hash):
            return None
        user = json.loads(fields["user"])
        if not isinstance(user.get("id"), int):
            return None
        return user
    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _user_from_request(request: web.Request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    if not init_data:
        return None, False
    user = validate_init_data(init_data, request.app["bot_token"])
    return user, True


def _save_user(db_path: Path, user: dict):
    with _db(db_path) as db:
        db.execute("""
            INSERT INTO users(user_id, first_name, username) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET first_name=excluded.first_name,
                username=excluded.username
        """, (user["id"], user.get("first_name", ""), user.get("username", "")))


def _event_dict(row, user_id: int | None):
    event = dict(row)
    return {
        "id": int(event["id"]),
        "title": event["title"],
        "starts_at": event["starts_at"],
        "location": event["location"],
        "description": event["description"],
        "capacity": event["capacity"],
        "registered": int(event["registered"]),
        "is_registered": bool(event["is_registered"]) if user_id else False,
        "poster_url": event["photo_url"] or (f"/api/events/{event['id']}/poster" if event["photo_id"] else None),
        "source_url": event["source_url"],
        "registration_url": event["registration_url"],
        "recap": event["recap"] or "",
        "speakers": event["speakers"] or "",
        "recommendation": event["recommendation"] or "",
        "is_past": event["is_past"],
    }


def _select_events(db_path: Path, event_id: int | None = None, user_id: int | None = None, past: bool = False):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    comparator = "<" if past else ">="
    query = """
        SELECT e.*, COUNT(r.user_id) AS registered,
               MAX(CASE WHEN r.user_id=? THEN 1 ELSE 0 END) AS is_registered
        FROM events e LEFT JOIN registrations r ON r.event_id=e.id
        WHERE e.status='published' AND e.starts_at """ + comparator + " ?"
    args: list[object] = [user_id or -1, now]
    if event_id is not None:
        query += " AND e.id=?"
        args.append(event_id)
    query = query.replace("SELECT e.*,", f"SELECT e.*, {1 if past else 0} AS is_past,")
    query += " GROUP BY e.id ORDER BY e.starts_at DESC" if past else " GROUP BY e.id ORDER BY e.starts_at"
    with _db(db_path) as db:
        rows = db.execute(query, args).fetchall()
    return rows


async def api_events(request: web.Request):
    user, supplied = _user_from_request(request)
    if supplied and not user:
        return web.json_response({"error": "Не удалось подтвердить Telegram-профиль. Закрой и заново открой мини-апп."}, status=401)
    if user:
        _save_user(request.app["db_path"], user)
    rows = _select_events(request.app["db_path"], user_id=user["id"] if user else None)
    past_rows = _select_events(request.app["db_path"], user_id=user["id"] if user else None, past=True)
    with _db(request.app["db_path"]) as db:
        user_count = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return web.json_response({
        "events": [_event_dict(row, user["id"] if user else None) for row in rows],
        "past_events": [_event_dict(row, user["id"] if user else None) for row in past_rows],
        "user_count": user_count,
    })


async def api_register(request: web.Request):
    user, supplied = _user_from_request(request)
    if not supplied or not user:
        return web.json_response({"error": "Открой мини-апп из Telegram, чтобы записаться."}, status=401)
    db_path = request.app["db_path"]
    _save_user(db_path, user)
    event_id = int(request.match_info["event_id"])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    with _db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        event = db.execute("SELECT id, capacity FROM events WHERE id=? AND status='published' AND starts_at>=?",
                            (event_id, now)).fetchone()
        if not event:
            return web.json_response({"error": "Мероприятие уже закончилось или не найдено."}, status=404)
        if db.execute("SELECT 1 FROM registrations WHERE event_id=? AND user_id=?",
                      (event_id, user["id"])).fetchone():
            pass
        else:
            count = db.execute("SELECT COUNT(*) FROM registrations WHERE event_id=?", (event_id,)).fetchone()[0]
            if event["capacity"] is not None and count >= event["capacity"]:
                return web.json_response({"error": "Все места уже заняты."}, status=409)
            db.execute("INSERT INTO registrations(event_id,user_id) VALUES (?,?)", (event_id, user["id"]))
    rows = _select_events(db_path, event_id, user["id"])
    if not rows:
        return web.json_response({"error": "Мероприятие не найдено."}, status=404)
    return web.json_response({"event": _event_dict(rows[0], user["id"])})


async def api_unregister(request: web.Request):
    user, supplied = _user_from_request(request)
    if not supplied or not user:
        return web.json_response({"error": "Открой мини-апп из Telegram, чтобы отменить запись."}, status=401)
    db_path = request.app["db_path"]
    event_id = int(request.match_info["event_id"])
    with _db(db_path) as db:
        db.execute("DELETE FROM registrations WHERE event_id=? AND user_id=?", (event_id, user["id"]))
    rows = _select_events(db_path, event_id, user["id"])
    if not rows:
        return web.json_response({"error": "Мероприятие не найдено."}, status=404)
    return web.json_response({"event": _event_dict(rows[0], user["id"])})


async def api_poster(request: web.Request):
    event_id = int(request.match_info["event_id"])
    with _db(request.app["db_path"]) as db:
        row = db.execute("SELECT photo_id, photo_url FROM events WHERE id=? AND status='published'", (event_id,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    if row["photo_url"]:
        raise web.HTTPFound(row["photo_url"])
    if not row["photo_id"]:
        raise web.HTTPNotFound()
    try:
        file_info = await request.app["bot"].get_file(row["photo_id"])
        content = io.BytesIO()
        await request.app["bot"].download_file(file_info.file_path, destination=content)
        content_type = mimetypes.guess_type(file_info.file_path or "")[0] or "image/jpeg"
        return web.Response(body=content.getvalue(), content_type=content_type,
                            headers={"Cache-Control": "public, max-age=3600"})
    except Exception as error:
        raise web.HTTPBadGateway(text="Не удалось загрузить афишу из Telegram.") from error


def create_web_app(bot, token: str, db_path: Path):
    app = web.Application(client_max_size=8 * 1024 * 1024)
    app["bot"] = bot
    app["bot_token"] = token
    app["db_path"] = Path(db_path)
    assets = Path(__file__).parent
    app.router.add_get("/", lambda request: web.FileResponse(assets / "index.html"))
    app.router.add_get("/api/events", api_events)
    app.router.add_post("/api/events/{event_id:\\d+}/register", api_register)
    app.router.add_post("/api/events/{event_id:\\d+}/unregister", api_unregister)
    app.router.add_get("/api/events/{event_id:\\d+}/poster", api_poster)
    app.router.add_get("/assets/styles.css", lambda request: web.FileResponse(assets / "styles.css"))
    app.router.add_get("/assets/app.js", lambda request: web.FileResponse(assets / "app.js"))
    return app
