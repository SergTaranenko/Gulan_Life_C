# -*- coding: utf-8 -*-
"""
sower.py — PATCH-9: житница, семена, «заболел», сериал роликов.
Чистые функции над data/rank, как stones.py. Ядро только вызывает их.

Ключи в path_data.json (добавляются сами, старые не трогаются):
  granary          — житница, руб. (старт 90 000, +3 000 за поле)
  granary_fields   — сколько полей оплачено
  seeds            — сумка семян: [{"d": "2026-10-05", "t": "ТО-3 у дилера 38 тыс"}]
  seeds_rank       — семян за текущий ранг
  waiting_for_seed — ждём текст семени после кнопки
  sick_date        — дата больничного (строка) или None
  video_idx        — {"8": 2} — сколько серий уже показано в ранге (ключ = rank_index)
  video_file_ids   — {"r09_4.mp4": "BAACAg..."} — file_id Telegram после первой отправки
"""
import random
import logging
from datetime import timedelta
from pathlib import Path

MEDIA_DIRS = [Path(__file__).resolve().parent / "media", Path("/app/data/media")]
MEDIA_DIR = MEDIA_DIRS[0]

def find_media(fname: str) -> Path:
    for d in MEDIA_DIRS:
        p = d / fname
        if p.is_file():
            return p
    return MEDIA_DIRS[0] / fname

logger = logging.getLogger(__name__)

GRANARY_START = 90000
FIELD_BONUS   = 3000

KEYS = {
    "granary": GRANARY_START,
    "granary_fields": 0,
    "seeds": [],
    "seeds_rank": 0,
    "waiting_for_seed": False,
    "sick_date": None,
    "video_idx": {},
    "video_file_ids": {},
}

def ensure_keys(data: dict):
    for k, v in KEYS.items():
        if k not in data:
            data[k] = v if not isinstance(v, (dict, list)) else type(v)(v)

def fmt(n) -> str:
    return f"{int(n):,}".replace(",", " ")

# ── Житница ────────────────────────────────────────────────────────────────
def on_done(data: dict, rank: dict):
    """Поле засеяно → +взнос в житницу. Возвращает текст или None (ранг без житницы)."""
    ensure_keys(data)
    bonus = rank.get("field_bonus")
    if not bonus:
        return None
    data["granary"] += bonus
    data["granary_fields"] += 1
    line = random.choice(rank.get("granary_lines", ["🌾 +{bonus} ₽ в житницу → {total} ₽. Переведи сейчас."]))
    return line.format(bonus=fmt(bonus), total=fmt(data["granary"]), fields=data["granary_fields"])

def granary_text(data: dict, rank: dict) -> str:
    ensure_keys(data)
    bonus = rank.get("field_bonus", FIELD_BONUS)
    return (
        f"🌾 ЖИТНИЦА\n\n"
        f"В закромах: {fmt(data['granary'])} ₽\n"
        f"Оплачено полей: {data['granary_fields']} × {fmt(bonus)} ₽\n"
        f"Семян в сумке: {len(data['seeds'])} (за ранг {data['seeds_rank']})\n\n"
        f"Поправить вручную: /granary 95000"
    )

def set_granary(data: dict, amount: int) -> str:
    ensure_keys(data)
    old = data["granary"]
    data["granary"] = int(amount)
    return f"🌾 Житница: {fmt(old)} → {fmt(amount)} ₽."

def status_line(data: dict, rank: dict):
    ensure_keys(data)
    if not rank.get("field_bonus"):
        return None
    return f"🌾 Житница: {fmt(data['granary'])} ₽ · семян {data['seeds_rank']}"

# ── Семена ─────────────────────────────────────────────────────────────────
def seed_prompt(rank: dict):
    cats = rank.get("seed_categories")
    if not cats:
        return None
    return f"🌱 Семя: {random.choice(cats)}\n{rank.get('seed_rule', '15 минут · вопрос с числом · строка в сумку: /seed …')}"

def add_seed(data: dict, text: str, today: str) -> str:
    ensure_keys(data)
    text = text.strip()[:200]
    data["seeds"].append({"d": today, "t": text})
    data["seeds_rank"] += 1
    data["waiting_for_seed"] = False
    return f"🌱 В сумку: «{text}»\nСемян за ранг: {data['seeds_rank']} · всего {len(data['seeds'])}"

def bag_text(data: dict, n: int = 10) -> str:
    ensure_keys(data)
    seeds = data["seeds"]
    if not seeds:
        return "🎒 Сумка пуста. Борозда → 15 минут → /seed вопрос и число."
    lines = [f"🎒 СУМКА СЕМЯН — {len(seeds)} шт., последние {min(n, len(seeds))}:\n"]
    for s in seeds[-n:]:
        lines.append(f"• {s['d'][5:]} — {s['t']}")
    return "\n".join(lines)

def on_rank_change(data: dict):
    ensure_keys(data)
    data["seeds_rank"] = 0

# ── Заболел ────────────────────────────────────────────────────────────────
def mark_sick(data: dict, rank: dict, now, last_deed_time_iso: str, tz) -> tuple:
    """Больничный на сегодня: голод молчит, серия не сбрасывается. Возвращает (текст, новый last_deed_time)."""
    ensure_keys(data)
    from datetime import datetime
    data["sick_date"] = now.date().isoformat()
    data["hunger_notified"] = False
    last = datetime.fromisoformat(last_deed_time_iso) if last_deed_time_iso else now
    if last.tzinfo is None:
        last = tz.localize(last)
    new_last = (max(last, now) + timedelta(hours=24)).isoformat()
    text = rank.get("sick_text", "🤒 Заболел. Сегодня племя тебя не трогает: голод спит, серия цела. Лечись.")
    return text, new_last

def is_sick(data: dict, today: str) -> bool:
    return data.get("sick_date") == today

# ── Сериал роликов ─────────────────────────────────────────────────────────
def next_video(data: dict, rank: dict, rank_index: int):
    """Каждое N-е дело ранга → следующая серия по сюжету. После последней — повтор с пометкой.
    Возвращает (Path, caption) или None."""
    ensure_keys(data)
    videos = rank.get("videos")
    if not videos:
        return None
    every = rank.get("video_every", 2)
    deeds = data.get("rank_deeds", 0)
    if deeds <= 0 or deeds % every != 0:
        return None
    key = str(rank_index)
    i = data["video_idx"].get(key, 0)
    if i < len(videos):
        fname, cap = videos[i]
        data["video_idx"][key] = i + 1
        caption = f"🎬 Серия {i+1}/{len(videos)} · {cap}"
    else:
        fname, cap = random.choice(videos)
        caption = f"🎬 Путь до сих пор · {cap}"
    return find_media(fname), caption

def due_videos(
    data: dict, rank: dict, rank_index: int, max_at_once: int = 2, *, catch_up: bool = False
) -> list:
    """PATCH-10: серии, которые положены к этому делу, включая пропущенные раньше.
    Дело 6 при непоказанной серии 1 → серии 1 и 2 подряд (не больше max_at_once за раз).
    Возвращает [(Path, caption, idx_до)], idx_до — куда откатить счётчик, если отправка не удалась."""
    ensure_keys(data)
    videos = rank.get("videos")
    if not videos:
        return []
    every = rank.get("video_every", 2)
    deeds = data.get("rank_deeds", 0)
    if deeds <= 0 or (not catch_up and deeds % every != 0):
        return []
    key = str(rank_index)
    shown = data["video_idx"].get(key, 0)
    if shown >= len(videos):
        if catch_up or not rank.get("video_repeat", True):
            return []
        fname, cap = random.choice(videos)
        return [(find_media(fname), f"🎬 Путь до сих пор · {cap}", None)]
    target = min(deeds // every, len(videos))
    out = []
    while shown < target and len(out) < max_at_once:
        fname, cap = videos[shown]
        out.append((find_media(fname), f"🎬 Серия {shown + 1}/{len(videos)} · {cap}", shown))
        shown += 1
    data["video_idx"][key] = shown
    return out


def rollback_video(data: dict, rank_index: int):
    """Ролик не ушёл — серию не считаем показанной."""
    key = str(rank_index)
    if data.get("video_idx", {}).get(key, 0) > 0:
        data["video_idx"][key] -= 1

async def send_video(bot, chat_id: int, data: dict, path: Path, caption: str) -> bool:
    """Шлёт ролик: сначала по file_id (мгновенно), иначе файлом с диска и запоминает file_id.
    PATCH-10: file_id можно получить, просто прислав ролик боту с подписью-именем (без сервера и GitHub);
    ролик, присланный файлом, уходит send_document; ошибки пишутся в лог, а не глотаются."""
    ensure_keys(data)
    fid = data["video_file_ids"].get(path.name)
    kind = data.get("video_kinds", {}).get(path.name, "video")
    if fid:
        try:
            if kind == "document":
                await bot.send_document(chat_id=chat_id, document=fid, caption=caption)
            else:
                await bot.send_video(chat_id=chat_id, video=fid, caption=caption)
            return True
        except Exception as e:
            logger.error(f"[VIDEO] by file_id {path.name}: {e}")
    if not path.is_file():
        logger.warning(f"[VIDEO] no file {path} and no file_id")
        return False
    try:
        with open(path, "rb") as f:
            msg = await bot.send_video(chat_id=chat_id, video=f, caption=caption,
                                       supports_streaming=True, read_timeout=120, write_timeout=120)
        if msg and msg.video:
            data["video_file_ids"][path.name] = msg.video.file_id
            data.setdefault("video_kinds", {})[path.name] = "video"
        return True
    except Exception as e:
        logger.error(f"[VIDEO] upload {path.name}: {e}")
        return False
