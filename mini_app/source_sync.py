"""Conservative importer for public university event announcements.

Imported announcements are held for an administrator's review before students can see them.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup


SOURCES = (
    ("telegram:finuniverchan", "https://t.me/s/finuniverchan"),
    ("telegram:ic_fin_sst", "https://t.me/s/ic_fin_sst"),
    ("telegram:finsportt", "https://t.me/s/finsportt"),
    ("fa.ru:events", "https://www.fa.ru/university/structure/university/uso/event/"),
)
MONTHS = {
    "января": 1, "январь": 1, "февраля": 2, "февраль": 2, "марта": 3,
    "март": 3, "апреля": 4, "апрель": 4, "мая": 5, "май": 5,
    "июня": 6, "июнь": 6, "июля": 7, "июль": 7, "августа": 8,
    "август": 8, "сентября": 9, "сентябрь": 9, "октября": 10,
    "октябрь": 10, "ноября": 11, "ноябрь": 11, "декабря": 12,
    "декабрь": 12,
}
DATE_RE = re.compile(r"\b(\d{1,2})\s+(января|январь|февраля|февраль|марта|март|апреля|апрель|мая|май|июня|июнь|июля|июль|августа|август|сентября|сентябрь|октября|октябрь|ноября|ноябрь|декабря|декабрь)(?:\s+(20\d{2}))?\b", re.I)
TIME_RE = re.compile(r"\b(?:в|с)\s*(\d{1,2})[:.](\d{2})\b", re.I)


def _event_datetime(text: str, posted: datetime | None):
    match = DATE_RE.search(text)
    if not match:
        return None
    day, month_name, year_text = match.groups()
    month = MONTHS[month_name.lower()]
    current = datetime.now()
    year = int(year_text) if year_text else (posted.year if posted else current.year)
    if not year_text and year == current.year and month < current.month and current.month == 12:
        year += 1
    time_match = TIME_RE.search(text[match.end():match.end() + 180]) or TIME_RE.search(text)
    hour, minute = map(int, time_match.groups()) if time_match else (0, 0)
    try:
        event_date = datetime(year, month, int(day), hour, minute)
    except ValueError:
        return None
    return event_date if event_date > current else None


def _clean_text(node) -> str:
    for tag in node.select("a, .tgme_widget_message_via_bot, .tgme_widget_message_forwarded_from"):
        if tag.name == "a" and tag.get_text(strip=True).startswith("#"):
            tag.decompose()
    return node.get_text("\n", strip=True)


def _title(text: str):
    for line in (line.strip(" \t\r\n•▪️▫️✅✨📢🎓🚀💡📎🔗") for line in text.splitlines()):
        if not line or line.startswith("#"):
            continue
        quoted = re.search(r"[«\"]([^»\"]{4,140})[»\"]", line)
        if quoted and any(word in line.lower() for word in ("встреч", "форум", "приглаша", "лекц", "меропр", "конкурс")):
            return quoted.group(1).strip()
        return line.rstrip("!։")[:140]
    return None


def _location(text: str):
    for line in text.splitlines():
        line = line.strip()
        if re.match(r"^(?:📍\s*|где\s*:\s*)", line, re.I):
            return re.sub(r"^(?:📍\s*|где\s*:\s*)", "", line, flags=re.I).strip()[:250]
    return "Уточняется организатором"


def _registration_url(message):
    for link in message.select("a[href]"):
        href = link.get("href", "")
        label = link.get_text(" ", strip=True).lower()
        if ("регистрац" in label or "запис" in label) and href.startswith("http"):
            return href
    return None


def _telegram_candidates(document: str, channel: str):
    soup = BeautifulSoup(document, "html.parser")
    now = datetime.now()
    for card in soup.select(".tgme_widget_message_wrap"):
        message = card.select_one(".tgme_widget_message")
        text_node = card.select_one(".tgme_widget_message_text")
        if not message or not text_node:
            continue
        raw_text = text_node.get_text(" ", strip=True).lower()
        event_words = ("мероприят", "приглашаем", "регистрация", "встреча", "лекция", "форум", "бал", "соревнован", "турнир", "фестиваль", "концерт", "мастер-класс", "день открытых дверей")
        if channel == "finuniverchan":
            if "#мероприятия" not in raw_text:
                continue
        elif not any(word in raw_text for word in event_words):
            continue
        text = _clean_text(text_node)
        lowered = text.lower()
        published = card.select_one(".tgme_widget_message_date time")
        try:
            posted = datetime.fromisoformat(published.get("datetime", "").replace("Z", "+00:00")).replace(tzinfo=None) if published else None
        except ValueError:
            posted = None
        starts_at = _event_datetime(text, posted)
        title = _title(text)
        data_post = message.get("data-post", "")
        if not starts_at or not title or "/" not in data_post:
            continue
        post_channel = data_post.split("/", 1)[0]
        source_id = data_post.rsplit("/", 1)[-1]
        source_url = f"https://t.me/{post_channel}/{source_id}"
        photo = card.select_one(".tgme_widget_message_photo_wrap")
        photo_url = None
        if photo:
            style = photo.get("style", "")
            image_match = re.search(r"url\(['\"]?(.*?)['\"]?\)", style)
            if image_match:
                photo_url = image_match.group(1).replace("\\", "")
        yield {
            "source_key": f"telegram:{channel}", "source_post_id": source_id,
            "source_url": source_url, "registration_url": _registration_url(card),
            "photo_url": photo_url, "title": title, "starts_at": starts_at.strftime("%Y-%m-%d %H:%M"),
            "location": _location(text), "description": text[:2500],
        }


def _fa_candidates(document: str):
    soup = BeautifulSoup(document, "html.parser")
    current = datetime.now()
    for card in soup.select("article, .event-card, .event-item, [class*=event-card], [class*=event-item]"):
        text = card.get_text("\n", strip=True)
        starts_at = _event_datetime(text, None)
        heading = card.select_one("h2, h3, h4")
        if not starts_at or not heading:
            continue
        link = card.select_one("a[href]")
        image = card.select_one("img[src]")
        source_url = urljoin("https://www.fa.ru", link["href"]) if link else "https://www.fa.ru/university/structure/university/uso/event/"
        source_id = re.sub(r"[^a-zA-Z0-9]+", "-", source_url).strip("-")[-100:]
        yield {
            "source_key": "fa.ru:events", "source_post_id": source_id,
            "source_url": source_url, "registration_url": source_url,
            "photo_url": urljoin("https://www.fa.ru", image["src"]) if image else None,
            "title": heading.get_text(" ", strip=True)[:140],
            "starts_at": starts_at.strftime("%Y-%m-%d %H:%M"),
            "location": _location(text), "description": text[:2500],
        }


async def sync_sources(db_path: Path):
    timeout = aiohttp.ClientTimeout(total=18)
    headers = {"User-Agent": "FinashkaEventsBot/1.0 (+public-event-announcements)"}
    candidates = []
    failed = []
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for source_key, url in SOURCES:
            try:
                async with session.get(url) as response:
                    response.raise_for_status()
                    document = await response.text()
                if source_key.startswith("telegram:"):
                    candidates.extend(_telegram_candidates(document, source_key.split(":", 1)[1]))
                else:
                    candidates.extend(_fa_candidates(document))
            except (aiohttp.ClientError, TimeoutError, ValueError) as error:
                failed.append(f"{source_key}: {type(error).__name__}")

    added = 0
    with sqlite3.connect(db_path) as db:
        for event in candidates:
            cursor = db.execute("""
                INSERT OR IGNORE INTO events
                    (title, starts_at, location, description, capacity, photo_id, created_by,
                     status, source_url, source_key, source_post_id, registration_url, photo_url)
                VALUES (?, ?, ?, ?, NULL, NULL, 0, 'review', ?, ?, ?, ?, ?)
            """, (event["title"], event["starts_at"], event["location"], event["description"],
                  event["source_url"], event["source_key"], event["source_post_id"],
                  event["registration_url"], event["photo_url"]))
            added += cursor.rowcount
    return added, failed
