"""Telegram-бот «Мероприятия Финашка».

Запуск:
  pip install -r requirements.txt
  скопируйте .env.example в .env и заполните BOT_TOKEN и ADMIN_IDS
  python bot.py

ADMIN_IDS — Telegram user ID администраторов через запятую.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
DB_PATH = Path(os.getenv("DB_PATH", str(Path(__file__).with_name("events.sqlite3"))))
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8080"))

router = Router()


class NewEvent(StatesGroup):
    title = State()
    date = State()
    location = State()
    description = State()
    capacity = State()
    poster = State()


class EventRecap(StatesGroup):
    summary = State()
    speakers = State()
    recommendation = State()


class HistoricalEvent(StatesGroup):
    title = State()
    date = State()
    location = State()
    description = State()


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db():
    with connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                notifications INTEGER NOT NULL DEFAULT 1,
                joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                starts_at TEXT NOT NULL,
                location TEXT NOT NULL,
                description TEXT NOT NULL,
                capacity INTEGER,
                photo_id TEXT,
                photo_url TEXT,
                status TEXT NOT NULL DEFAULT 'published',
                source_url TEXT,
                source_key TEXT,
                source_post_id TEXT,
                registration_url TEXT,
                recap TEXT NOT NULL DEFAULT '',
                speakers TEXT NOT NULL DEFAULT '',
                recommendation TEXT NOT NULL DEFAULT '',
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS registrations (
                event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                registered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (event_id, user_id)
            );
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
        for column in ("recap", "speakers", "recommendation"):
            if column not in columns:
                db.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


def upsert_user(user_id: int, first_name: str, username: str):
    with connect() as db:
        db.execute("""
            INSERT INTO users(user_id, first_name, username) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET first_name=excluded.first_name,
                username=excluded.username
        """, (user_id, first_name or "", username or ""))


def event_by_id(event_id: int):
    with connect() as db:
        return db.execute("""
            SELECT e.*, COUNT(r.user_id) AS registered,
                   (SELECT COUNT(*) FROM users) AS audience
            FROM events e LEFT JOIN registrations r ON r.event_id=e.id
            WHERE e.id=? GROUP BY e.id
        """, (event_id,)).fetchone()


def upcoming_events():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    with connect() as db:
        return db.execute("""
            SELECT e.*, COUNT(r.user_id) AS registered
            FROM events e LEFT JOIN registrations r ON r.event_id=e.id
            WHERE e.status='published' AND e.starts_at >= ? GROUP BY e.id ORDER BY e.starts_at
        """, (now,)).fetchall()


def user_registered(event_id: int, user_id: int) -> bool:
    with connect() as db:
        return db.execute("SELECT 1 FROM registrations WHERE event_id=? AND user_id=?",
                          (event_id, user_id)).fetchone() is not None


def registration_status(event_id: int, user_id: int) -> str:
    """Returns: added, full, already, or missing."""
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        event = db.execute("SELECT capacity FROM events WHERE id=?", (event_id,)).fetchone()
        if not event:
            return "missing"
        if db.execute("SELECT 1 FROM registrations WHERE event_id=? AND user_id=?",
                      (event_id, user_id)).fetchone():
            return "already"
        count = db.execute("SELECT COUNT(*) FROM registrations WHERE event_id=?",
                           (event_id,)).fetchone()[0]
        if event["capacity"] is not None and count >= event["capacity"]:
            return "full"
        db.execute("INSERT INTO registrations(event_id,user_id) VALUES (?,?)", (event_id, user_id))
        return "added"


def format_date(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")
        if parsed.strftime("%H:%M") == "00:00":
            return parsed.strftime("%d.%m.%Y") + " · время уточняется"
        return parsed.strftime("%d.%m.%Y в %H:%M")
    except ValueError:
        return value


def event_text(event, details: bool = True) -> str:
    title = html.escape(event["title"])
    location = html.escape(event["location"])
    count = event["registered"]
    capacity = event["capacity"]
    seats = f"{count}/{capacity}" if capacity else str(count)
    text = f"<b>✨ {title}</b>\n\n🗓 {format_date(event['starts_at'])}\n📍 {location}\n👥 Записались: {seats}"
    if details:
        text += f"\n\n{html.escape(event['description'])}"
    return text


def event_keyboard(event, user_id: int) -> InlineKeyboardMarkup:
    registered = user_registered(event["id"], user_id)
    label = "❌ Отменить запись" if registered else "🙌 Записаться"
    action = "unregister" if registered else "register"
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, callback_data=f"{action}:{event['id']}")
    ]])


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔎 Проверить официальные анонсы", callback_data="admin:sync")],
        [InlineKeyboardButton(text="➕ Создать мероприятие", callback_data="admin:new")],
        [InlineKeyboardButton(text="📋 Мероприятия и участники", callback_data="admin:list")],
        [InlineKeyboardButton(text="🗂 Итоги прошедших событий", callback_data="admin:past")],
        [InlineKeyboardButton(text="👥 Пользователи бота", callback_data="admin:stats")],
    ])


def mini_app_keyboard():
    if not WEBAPP_URL.startswith("https://"):
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✨ Открыть мини-апп", web_app=WebAppInfo(url=WEBAPP_URL))
    ]])


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def publish_event(message: Message, state: FSMContext, bot: Bot, creator_id: int | None = None):
    data = await state.get_data()
    with connect() as db:
        cursor = db.execute("""
            INSERT INTO events(title, starts_at, location, description, capacity, photo_id, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (data["title"], data["starts_at"], data["location"], data["description"],
              data["capacity"], data.get("photo_id"), creator_id or message.from_user.id))
        event_id = cursor.lastrowid
        audience = [row[0] for row in db.execute(
            "SELECT user_id FROM users WHERE notifications=1 AND user_id != ?", (message.from_user.id,)
        )]
    await state.clear()
    event = event_by_id(event_id)
    await message.answer(f"✅ Мероприятие опубликовано!\n\n{event_text(event)}", reply_markup=admin_keyboard())
    sent = 0
    for user_id in audience:
        try:
            if event["photo_id"]:
                await bot.send_photo(user_id, event["photo_id"], caption=event_text(event),
                                     reply_markup=event_keyboard(event, user_id))
            else:
                await bot.send_message(user_id, event_text(event), reply_markup=event_keyboard(event, user_id))
            sent += 1
        except TelegramAPIError:
            logging.info("Не удалось отправить анонс пользователю %s", user_id)
    await message.answer(f"📣 Анонс доставлен: {sent} из {len(audience)} подписчиков.")


@router.message(CommandStart())
async def start(message: Message):
    upsert_user(message.from_user.id, message.from_user.first_name, message.from_user.username)
    await message.answer(
        "<b>🎓 Мероприятия Финашка</b>\n\n"
        "Встречи, лекции, тусовки и всё самое интересное в жизни факультета — в одном месте.\n\n"
        "📅 /events — афиша и запись\n🔔 /notify — уведомления о новых событиях\n"
        "Подпишись, чтобы ничего не пропустить!" + ("\n\n✨ Открой афишу в мини-аппе:" if mini_app_keyboard() else ""),
        reply_markup=mini_app_keyboard(),
    )


@router.message(Command("app"))
async def open_mini_app(message: Message):
    if not mini_app_keyboard():
        await message.answer("Мини-апп уже подготовлен. Чтобы открыть его в Telegram, нужно опубликовать на HTTPS-адресе и указать его в WEBAPP_URL.")
        return
    await message.answer("✨ Афиша Финашки — всё интересное в одном месте.", reply_markup=mini_app_keyboard())


@router.message(Command("events"))
async def show_events(message: Message):
    upsert_user(message.from_user.id, message.from_user.first_name, message.from_user.username)
    events = upcoming_events()
    if not events:
        await message.answer("Пока новых мероприятий нет. Загляни позже — скоро что-нибудь появится ✨")
        return
    await message.answer(f"<b>📅 Афиша Финашки</b> · {len(events)} мероприятий")
    for event in events:
        markup = event_keyboard(event, message.from_user.id)
        if event["photo_id"]:
            await message.answer_photo(event["photo_id"], caption=event_text(event), reply_markup=markup)
        else:
            await message.answer(event_text(event), reply_markup=markup)


@router.message(Command("notify"))
async def toggle_notifications(message: Message):
    upsert_user(message.from_user.id, message.from_user.first_name, message.from_user.username)
    with connect() as db:
        current = db.execute("SELECT notifications FROM users WHERE user_id=?",
                              (message.from_user.id,)).fetchone()[0]
        new_value = 0 if current else 1
        db.execute("UPDATE users SET notifications=? WHERE user_id=?", (new_value, message.from_user.id))
    if new_value:
        await message.answer("🔔 Уведомления включены. Сообщу, когда появится новое мероприятие!")
    else:
        await message.answer("🔕 Уведомления выключены. Включить снова можно командой /notify.")


@router.callback_query(F.data.startswith("register:"))
async def register_callback(callback: CallbackQuery):
    upsert_user(callback.from_user.id, callback.from_user.first_name, callback.from_user.username)
    event_id = int(callback.data.split(":")[1])
    status = registration_status(event_id, callback.from_user.id)
    messages = {
        "added": "Ты записан(а)! До встречи 🙌",
        "already": "Ты уже записан(а) на это мероприятие.",
        "full": "Свободных мест больше нет 😔",
        "missing": "Мероприятие не найдено.",
    }
    await callback.answer(messages[status], show_alert=status in {"full", "missing"})
    if status in {"added", "already"}:
        event = event_by_id(event_id)
        if event:
            await callback.message.edit_reply_markup(reply_markup=event_keyboard(event, callback.from_user.id))


@router.callback_query(F.data.startswith("unregister:"))
async def unregister_callback(callback: CallbackQuery):
    event_id = int(callback.data.split(":")[1])
    with connect() as db:
        db.execute("DELETE FROM registrations WHERE event_id=? AND user_id=?",
                   (event_id, callback.from_user.id))
    await callback.answer("Запись отменена. Будем рады видеть тебя в следующий раз!")
    event = event_by_id(event_id)
    if event:
        await callback.message.edit_reply_markup(reply_markup=event_keyboard(event, callback.from_user.id))


@router.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return
    with connect() as db:
        users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        opted_in = db.execute("SELECT COUNT(*) FROM users WHERE notifications=1").fetchone()[0]
    await message.answer(f"<b>🛠 Панель администратора</b>\nПользователей бота: <b>{users}</b> · уведомления включены у {opted_in}\n\nВыбери действие:", reply_markup=admin_keyboard())


async def show_source_reviews(message: Message, db_path: Path):
    from mini_app.source_sync import sync_sources

    await message.answer("🔎 Проверяю официальный календарь и открытый Telegram-канал…")
    added, failed = await sync_sources(db_path)
    with connect() as db:
        pending = db.execute("""
            SELECT e.*, 0 AS registered FROM events e
            WHERE e.status='review' ORDER BY e.starts_at LIMIT 30
        """).fetchall()
    summary = f"Найдено новых анонсов: {added}. На проверке: {len(pending)}."
    if failed:
        summary += "\nНе удалось прочитать: " + ", ".join(failed)
    await message.answer(summary)
    for event in pending:
        text = event_text(event)
        if event["source_url"]:
            text += f"\n\n🔗 <a href=\"{html.escape(event['source_url'], quote=True)}\">Источник</a>"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"source:publish:{event['id']}"),
            InlineKeyboardButton(text="Скрыть", callback_data=f"source:hide:{event['id']}")
        ]])
        if event["photo_url"]:
            await message.answer_photo(event["photo_url"], caption=f"📥 <b>{html.escape(event['title'])}</b>")
        await message.answer(text[:4096], reply_markup=keyboard)


@router.callback_query(F.data == "admin:sync")
async def admin_sync_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await show_source_reviews(callback.message, DB_PATH)


@router.message(Command("sync"))
async def admin_sync_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return
    await show_source_reviews(message, DB_PATH)


@router.callback_query(F.data.startswith("source:"))
async def review_source_callback(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    _, action, raw_event_id = callback.data.split(":", 2)
    event_id = int(raw_event_id)
    status = "published" if action == "publish" else "hidden"
    with connect() as db:
        cursor = db.execute("UPDATE events SET status=? WHERE id=? AND status='review'", (status, event_id))
    if not cursor.rowcount:
        await callback.answer("Этот анонс уже обработан.", show_alert=True)
        return
    await callback.answer("Опубликовано" if action == "publish" else "Скрыто")
    if action == "hide":
        await callback.message.edit_reply_markup(reply_markup=None)
        return
    event = event_by_id(event_id)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"✅ Добавил в афишу:\n\n{event_text(event)}")
    with connect() as db:
        audience = [row[0] for row in db.execute("SELECT user_id FROM users WHERE notifications=1")]
    delivered = 0
    for user_id in audience:
        try:
            photo = event["photo_id"] or event["photo_url"]
            if photo:
                await bot.send_photo(user_id, photo, caption=f"✨ <b>{html.escape(event['title'])}</b>")
                await bot.send_message(user_id, event_text(event), reply_markup=event_keyboard(event, user_id))
            else:
                await bot.send_message(user_id, event_text(event), reply_markup=event_keyboard(event, user_id))
            delivered += 1
        except TelegramAPIError:
            logging.info("Не удалось отправить анонс пользователю %s", user_id)
    await callback.message.answer(f"📣 Анонс доставлен: {delivered} из {len(audience)} подписчиков.")


@router.callback_query(F.data == "admin:new")
async def admin_new(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(NewEvent.title)
    await callback.message.answer("<b>Создание мероприятия · 1/6</b>\nНапиши название:")
    await callback.answer()


@router.callback_query(F.data == "admin:list")
async def admin_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    events = upcoming_events()
    if not events:
        await callback.message.answer("Будущих мероприятий пока нет.")
    else:
        await callback.message.answer("<b>📋 Мероприятия и участники</b>")
        for event in events:
            with connect() as db:
                people = db.execute("""
                    SELECT u.first_name, u.username FROM registrations r
                    JOIN users u ON u.user_id=r.user_id WHERE r.event_id=? ORDER BY r.registered_at
                """, (event["id"],)).fetchall()
            lines = [event_text(event, details=False), "", "<b>Участники:</b>"]
            if people:
                lines += [f"• {html.escape(p['first_name'])}" + (f" (@{html.escape(p['username'])})" if p["username"] else "") for p in people]
            else:
                lines.append("Пока никто не записался.")
            await callback.message.answer("\n".join(lines))
    await callback.answer()


@router.callback_query(F.data == "admin:stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    with connect() as db:
        total = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        active = db.execute("SELECT COUNT(*) FROM users WHERE notifications=1").fetchone()[0]
        registered = db.execute("SELECT COUNT(DISTINCT user_id) FROM registrations").fetchone()[0]
    await callback.message.answer(
        f"<b>👥 Пользователи бота</b>\nВсего запускали бота: <b>{total}</b>\n"
        f"Уведомления включены: {active}\nЗаписывались на события: {registered}"
    )
    await callback.answer()


@router.message(Command("past"))
async def admin_past_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return
    await show_past_events(message)


async def show_past_events(message: Message):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    with connect() as db:
        events = db.execute("""
            SELECT e.*, COUNT(r.user_id) AS registered FROM events e
            LEFT JOIN registrations r ON r.event_id=e.id
            WHERE e.status='published' AND e.starts_at < ?
            GROUP BY e.id ORDER BY e.starts_at DESC LIMIT 20
        """, (now,)).fetchall()
    if not events:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="➕ Добавить прошедшее", callback_data="admin:pastnew")]])
        await message.answer("В архиве пока нет опубликованных прошедших мероприятий. Добавь событие вручную:", reply_markup=markup)
        return
    await message.answer("<b>🗂 Архив прошедших событий</b>\nВыбери мероприятие, чтобы добавить или обновить итоги:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="➕ Добавить прошедшее", callback_data="admin:pastnew")]]))
    for event in events:
        has_recap = bool(event["recap"] or event["speakers"] or event["recommendation"])
        label = "✏️ Обновить итоги" if has_recap else "📝 Добавить итоги"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text=label, callback_data=f"admin:recap:{event['id']}")]])
        await message.answer(event_text(event, details=False), reply_markup=keyboard)


@router.callback_query(F.data == "admin:past")
async def admin_past_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await show_past_events(callback.message)


@router.callback_query(F.data == "admin:pastnew")
async def admin_past_new(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(HistoricalEvent.title)
    await callback.message.answer("<b>Новое прошедшее событие · 1/4</b>\nНапиши его название:")
    await callback.answer()


@router.message(HistoricalEvent.title)
async def historical_title(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Напиши название события текстом.")
        return
    await state.update_data(title=value[:140])
    await state.set_state(HistoricalEvent.date)
    await message.answer("<b>2/4 · Дата</b>\nФормат: <code>ДД.ММ.ГГГГ</code>")


@router.message(HistoricalEvent.date)
async def historical_date(message: Message, state: FSMContext):
    try:
        value = datetime.strptime((message.text or "").strip(), "%d.%m.%Y")
        if value.date() >= datetime.now().date():
            raise ValueError
    except ValueError:
        await message.answer("Укажи прошедшую дату в формате <code>ДД.ММ.ГГГГ</code>.")
        return
    await state.update_data(starts_at=value.strftime("%Y-%m-%d 00:00"))
    await state.set_state(HistoricalEvent.location)
    await message.answer("<b>3/4 · Место</b>\nГде проходило событие? Можно написать «онлайн».")


@router.message(HistoricalEvent.location)
async def historical_location(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Напиши место проведения.")
        return
    await state.update_data(location=value[:180])
    await state.set_state(HistoricalEvent.description)
    await message.answer("<b>4/4 · Краткое описание</b>\nЧто это было за событие?")


@router.message(HistoricalEvent.description)
async def historical_description(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Добавь краткое описание события.")
        return
    data = await state.get_data()
    with connect() as db:
        cursor = db.execute("""
            INSERT INTO events(title, starts_at, location, description, capacity, created_by, status)
            VALUES (?, ?, ?, ?, NULL, ?, 'published')
        """, (data["title"], data["starts_at"], data["location"], value[:1200], message.from_user.id))
        event_id = cursor.lastrowid
    await state.update_data(event_id=event_id)
    await state.set_state(EventRecap.summary)
    await message.answer("✅ Событие добавлено в архив. Теперь заполним карточку итогов.\n\n<b>Итоги · 1/3</b>\nЧто происходило? Для пропуска отправь —")


@router.callback_query(F.data.startswith("admin:recap:"))
async def admin_recap_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    event_id = int(callback.data.rsplit(":", 1)[1])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    with connect() as db:
        event = db.execute("SELECT id, recap, speakers, recommendation FROM events WHERE id=? AND status='published' AND starts_at < ?", (event_id, now)).fetchone()
    if not event:
        await callback.answer("Прошедшее событие не найдено", show_alert=True)
        return
    await state.clear()
    await state.update_data(event_id=event_id)
    await state.set_state(EventRecap.summary)
    await callback.message.answer("<b>Итоги · 1/3</b>\nЧто происходило на мероприятии? Коротко опиши главное. Для пропуска отправь —")
    await callback.answer()


@router.message(EventRecap.summary)
async def recap_summary(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Отправь краткий текст или —, чтобы пропустить.")
        return
    await state.update_data(recap="" if value == "—" else value[:1600])
    await state.set_state(EventRecap.speakers)
    await message.answer("<b>Итоги · 2/3</b>\nКто выступал из значимых лиц? Укажи имена и должности/роли. Если неизвестно — отправь —")


@router.message(EventRecap.speakers)
async def recap_speakers(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Отправь имена и роли или —, если не указано.")
        return
    await state.update_data(speakers="" if value == "—" else value[:1000])
    await state.set_state(EventRecap.recommendation)
    await message.answer("<b>Итоги · 3/3</b>\nПочему студентам стоит посещать такие мероприятия? Добавь конкретную рекомендацию или отправь — для стандартной подсказки.")


@router.message(EventRecap.recommendation)
async def recap_recommendation(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Напиши рекомендацию или отправь — для стандартной подсказки.")
        return
    data = await state.get_data()
    with connect() as db:
        db.execute("UPDATE events SET recap=?, speakers=?, recommendation=? WHERE id=?",
                   (data.get("recap", ""), data.get("speakers", ""), "" if value == "—" else value[:1200], data["event_id"]))
    await state.clear()
    await message.answer("✅ Итоги сохранены. Они появятся в разделе «Прошедшие» мини‑приложения.", reply_markup=admin_keyboard())


@router.message(NewEvent.title)
async def new_title(message: Message, state: FSMContext):
    value = message.text.strip() if message.text else ""
    if not value:
        await message.answer("Нужно название текстом. Попробуй ещё раз:")
        return
    await state.update_data(title=value[:120])
    await state.set_state(NewEvent.date)
    await message.answer("<b>2/6 · Дата и время</b>\nФормат: <code>ДД.ММ.ГГГГ ЧЧ:ММ</code> (время московское)")


@router.message(NewEvent.date)
async def new_date(message: Message, state: FSMContext):
    try:
        value = datetime.strptime((message.text or "").strip(), "%d.%m.%Y %H:%M")
        if value <= datetime.now():
            raise ValueError
    except ValueError:
        await message.answer("Укажи будущую дату и время в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>.")
        return
    await state.update_data(starts_at=value.strftime("%Y-%m-%d %H:%M"))
    await state.set_state(NewEvent.location)
    await message.answer("<b>3/6 · Место</b>\nНапример: корпус, аудитория или ссылка на онлайн-встречу.")


@router.message(NewEvent.location)
async def new_location(message: Message, state: FSMContext):
    value = message.text.strip() if message.text else ""
    if not value:
        await message.answer("Напиши место проведения текстом:")
        return
    await state.update_data(location=value[:180])
    await state.set_state(NewEvent.description)
    await message.answer("<b>4/6 · Описание</b>\nЧто ждёт участников? Напиши краткое описание.")


@router.message(NewEvent.description)
async def new_description(message: Message, state: FSMContext):
    value = message.text.strip() if message.text else ""
    if not value:
        await message.answer("Описание нужно отправить текстом:")
        return
    await state.update_data(description=value[:500])
    await state.set_state(NewEvent.capacity)
    await message.answer("<b>5/6 · Количество мест</b>\nНапиши число или <code>0</code>, если мест неограниченно.")


@router.message(NewEvent.capacity)
async def new_capacity(message: Message, state: FSMContext):
    try:
        value = int((message.text or "").strip())
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введи целое число от 0. Для неограниченного числа мест — 0.")
        return
    await state.update_data(capacity=value or None)
    await state.set_state(NewEvent.poster)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Пропустить афишу", callback_data="admin:skip_poster")
    ]])
    await message.answer("<b>6/6 · Афиша</b>\nПришли фото афиши как изображение или нажми «Пропустить афишу».", reply_markup=keyboard)


@router.message(NewEvent.poster, F.photo)
async def new_poster(message: Message, state: FSMContext, bot: Bot):
    await state.update_data(photo_id=message.photo[-1].file_id)
    await publish_event(message, state, bot)


@router.callback_query(F.data == "admin:skip_poster")
async def skip_poster(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if not is_admin(callback.from_user.id) or await state.get_state() != NewEvent.poster.state:
        await callback.answer("Это действие недоступно", show_alert=True)
        return
    await callback.message.answer("Публикую мероприятие без афиши…")
    await publish_event(callback.message, state, bot, creator_id=callback.from_user.id)
    await callback.answer()


@router.message(NewEvent.poster)
async def poster_hint(message: Message):
    await message.answer("Пришли афишу именно как фото или нажми кнопку «Пропустить афишу».")


async def main():
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN. Скопируй .env.example в .env и укажи токен от @BotFather.")
    if not ADMIN_IDS:
        logging.warning("ADMIN_IDS не задан: бот запустится, но панель администратора будет недоступна.")
    init_db()
    from aiohttp import web
    from mini_app.server import create_web_app, ensure_schema

    ensure_schema(DB_PATH)
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    if WEBAPP_URL.startswith("https://"):
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                text="Афиша", web_app=WebAppInfo(url=WEBAPP_URL)
            ))
        except TelegramAPIError as error:
            logging.warning("Не удалось обновить кнопку Mini App в меню Telegram: %s", error)
    dp = Dispatcher()
    dp.include_router(router)
    site_app = create_web_app(bot, BOT_TOKEN, DB_PATH)
    runner = web.AppRunner(site_app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=WEBAPP_PORT)
    await site.start()
    logging.info("Бот «Мероприятия Финашка» и Mini App запущены; HTTP-порт %s", WEBAPP_PORT)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


