# -*- coding: utf-8 -*-
"""
Бот «12 рангов» v3 — Путь через эпохи.
Ядро — engine. Контент рангов в ranks/rank_01.py … rank_12.py.
"""

import os
import json
import random
import logging
import ssl
import uuid
from datetime import datetime, date, timedelta
from pathlib import Path
from io import BytesIO

import pytz
import aiohttp
from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    filters, ContextTypes
)
import stones                       # PATCH-8: камни/слоты/гимн/шмотка/сцены
from img_cache import cached_image  # PATCH-8: кэш картинок GigaChat
import sower                        # PATCH-9: житница, семена, заболел, сериал
import shutil                       # PATCH-10
import safe_store                   # PATCH-10: защита файлов прогресса
import habits                       # PATCH-10: привычки, дневник, воскресенье, идеи
import grain

# ── Конфигурация ────────────────────────────────────────────────────────────
BOT_TOKEN     = os.environ.get("BOT_TOKEN")
GIGACHAT_AUTH = os.environ.get("GIGACHAT_AUTH")
OWNER_ID      = int(os.environ.get("OWNER_ID", "365149642"))   # PATCH-10: пустой user_id больше не глушит бота
TG_BACKUP_EVERY_DAYS = 3                                        # PATCH-10: копия в Telegram раз в 3 дня (решение 16.10)
DATA_DIR      = Path("/app/data")
RANKS_DIR     = Path(__file__).parent / "ranks"
TIMEZONE      = pytz.timezone("Europe/Moscow")

WAKEUP_HOUR    = 5
WAKEUP_MINUTE  = 30
URGENT_QUESTION = "У тебя есть в «Срочном» хотя бы 4 дела? (есть/нет)"
DOPAMINE_HOURS = [9, 11, 13, 15, 17, 19]
DOPAMINE_CMD_HOURS = [9, 13, 17]  # заповеди в этих пушах

HUNGER_WARNING_HOURS = 18
HUNGER_RIOT_HOURS    = 30

GIGACHAT_OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_API_URL   = "https://gigachat.devices.sberbank.ru/api/v1"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ── Клавиатура ──────────────────────────────────────────────────────────────
def main_keyboard():
    rank = get_rank_data(load_data()["rank_index"])
    if rank.get("grain"):
        return ReplyKeyboardMarkup([
            [rank["step_button"], "⚒️ Сделано", "🤔 Пытался"],
            ["❌ Неудача", "📊 Статус", "🎵 Гимн"],
            ["🏺 Запасы", "🔑 Ключи", "🤒 Заболел"],
            ["📥 Прогресс из HTML", "🎬 Видео", "📊 Баланс"],
            ["🎖 Ранг", "🗺 Путь", "📋 Меню"],
        ], resize_keyboard=True)
    _step = rank.get("step_button", "🧱 Камень")
    if rank.get("coin"):
        _row3 = [rank["coin"].get("button", "🪙 Сеанс"), "🤒 Заболел"]
    elif rank.get("seed_categories") or rank.get("field_bonus"):
        _row3 = ["🌱 Семя", "🌾 Житница", "🤒 Заболел"]
    else:
        _row3 = ["🤒 Заболел"]
    return ReplyKeyboardMarkup([
        [_step, "⚒️ Сделано", "🤔 Пытался"],           # PATCH-8 / PATCH-9
        ["❌ Неудача", "📊 Статус", "🎵 Гимн"],       # PATCH-8
        _row3,                                         # PATCH-9 / PATCH-11
        ["🎖 Ранг", "🗺 Путь"],
        ["🧊 Шаман", "🎁 Награда"],
        ["📜 Расписание", "🔮 Мудрость"],
        ["📊 Баланс"],
        ["📋 Меню"],
    ], resize_keyboard=True)

# ── Расписание рангов ────────────────────────────────────────────────────────
RANK_SCHEDULE = [
    {"rank_idx": 0,  "start": "2026-04-21", "active_from": "2026-04-21"},
    {"rank_idx": 1,  "start": "2026-05-01", "active_from": "2026-05-04"},
    {"rank_idx": 2,  "start": "2026-05-09", "active_from": "2026-05-11"},
    {"rank_idx": 3,  "start": "2026-06-12", "active_from": "2026-06-15"},
    {"rank_idx": 4,  "start": "2026-07-05", "active_from": "2026-07-12"},
    {"rank_idx": 5,  "start": "2026-07-27", "active_from": "2026-07-28"},
    {"rank_idx": 6,  "start": "2026-08-01", "active_from": "2026-08-03"},
    {"rank_idx": 7,  "start": "2026-09-12", "active_from": "2026-09-14"},
    {"rank_idx": 8,  "start": "2026-10-03", "active_from": "2026-10-05"},
    {"rank_idx": 9,  "start": "2026-11-04", "active_from": "2026-11-23"},   # PATCH-10: Мастер обряда, отпуск 4–22.11 = праздник
    {"rank_idx": 10, "start": "2026-12-12", "active_from": "2026-12-14"},   # PATCH-10: Держатель зерна
    {"rank_idx": 11, "start": "2026-12-31", "active_from": "2027-01-02"},   # PATCH-10: Созидатель места, праздник 31.12–01.01
]
VICTORY_DATE = date(2027, 1, 14)    # PATCH-10: финал года — 14.01.2027
BOT_END_DATE = date(2027, 1, 15)    # PATCH-10: после — ранги молчат, привычки идут дальше

# ── Загрузка контента рангов ─────────────────────────────────────────────────
_rank_modules = {}

def load_rank_module(idx: int):
    if idx not in _rank_modules:
        module_name = f"rank_{idx+1:02d}"
        spec_path = RANKS_DIR / f"{module_name}.py"
        if not spec_path.exists():
            logger.warning(f"Rank file {spec_path} not found, using fallback")
            _rank_modules[idx] = None
            return None
        import importlib.util
        spec = importlib.util.spec_from_file_location(module_name, spec_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _rank_modules[idx] = mod
    return _rank_modules[idx]

def get_rank_data(idx: int) -> dict:
    mod = load_rank_module(idx)
    if mod and hasattr(mod, "RANK"):
        return mod.RANK
    return {
        "name": f"Ранг {idx+1}",
        "era": "natuf" if idx < 6 else "neo",
        "deeds_needed": 17 if idx < 6 else 12,
        "short": "Делай дела.",
        "full": "Делай дела. Каждый день.",
        "image_prompt": None,
        "done_phrases": ["Дело сделано.", "Зафиксировано.", "Продолжай."],
        "promotion_text": f"Повышение до ранга {idx+2}.",
    }

def preload_ranks():
    for i in range(12):
        get_rank_data(i)
    logger.info("Все ранги загружены")

# ── Вехи пути ────────────────────────────────────────────────────────────────
MILESTONES = {
    17:  "🏔 Первый ранг Натуфа пройден. 17 дел. Ты поднялся со дна.",
    34:  "⚒️ Второй ранг позади. 34 дела. Ты перестал быть грузом.",
    51:  "🔥 Половина Натуфа. 51 дело. Ты уже не инструмент — ты человек.",
    68:  "🧠 Четвёртый ранг. 68 дел. Твоя память стоит дороже мышц.",
    85:  "📜 Пятый ранг. 85 дел. Ты держишь то, что другие забывают.",
    102: "👑 Натуф пройден. 102 дела. Теперь — путь в другой мир.",
    114: "🏛 Первый ранг Неолита. 114 дел. Ты выжил на чужой земле.",
    126: "🏗 126 дел на пути. Чужой дом стал чуть своим.",
    138: "🌾 Третий ранг. 138 дел. Ты создаёшь еду — это власть.",
    150: "🌟 Четвёртый ранг. 150 дел. Мастер обряда: община собирается у твоего огня.",
    162: "🔑 Пятый ранг Неолита. 162 дела. Ключи от житницы — твои.",
    174: "🗿 174 дела. ПУТЬ ПРОЙДЕН. Ты — Созидатель места.",
}

# ═══════════════════════════════════════════════════════════════════════════════
# ═══ DOPAMINE POOLS v3.1 ══════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════════════════════

DOPAMINE_NATUF = {
    "common": [
        # ── 25 неофисных (выживание / быт) ──
        ("🍬 Вкусняшка сладкая",      "🍯 Мёд диких пчёл — найденный в дупле"),
        ("🍫 Шоколад",                "🌰 Кедровые орехи — редкая находка"),
        ("🍎 Фрукт",                  "🍎 Дикие яблоки с рощи"),
        ("🥪 Сытный бутер",           "🥩 Кусок вяленого мяса — запасы на зиму"),
        ("☕ Кофе",                   "☕ Отвар из желудей — тонизирует"),
        ("🍵 Чай",                    "🍵 Отвар из липового цвета — согревает"),
        ("🧃 Напиток",                "🧃 Берёзовый сок — свежий, сладкий"),
        ("🪥 Почистить зубы",         "🌿 Пожевать веточку осины"),
        ("💧 Умыться",                "💧 Умыться водой из реки"),
        ("🧼 Помыть руки",            "🖐️ Отмыть руки от крови и кремнёвой пыли"),
        ("🧦 Сменить носки",          "🧦 Сменить кожаные обмотки на ногах"),
        ("👕 Сменить футболку",       "🦌 Сменить рубаху из лосиной шкуры"),
        ("🪟 Проветрить",             "🌬️ Выгнать дым из шалаша"),
        ("🧹 Убрать со стола",        "🪵 Убрать стружку с рабочего камня"),
        ("🛏 Заправить кровать",      "🌿 Уложить свежие ветки ели в ложе"),
        ("✨ Порядок",                "✨ Разложить инструменты по костяным чехлам"),
        ("🚶 Пройтись",              "🚶 Прогуляться по берегу — проверить сети"),
        ("🙆 Потянуться",            "🙆 Потянуться после работы над кремнем"),
        ("🏋️ Поприседать",          "🏋️ Приседания с кремнёвым ядрищем"),
        ("🔄 Круги шеей",            "🔄 Размять шею после склонов над инструментами"),
        ("🤸 Разминка",              "🤸 Разминка перед охотой"),
        ("🤫 Три минуты тишины",     "🤫 Три минуты слушать шум леса"),
        ("😌 Самомассаж лица",       "😌 Растереть лицо с медвежьим жиром"),
        ("🔋 Зарядить телефон",      "🎒 Проверить охотничье снаряжение"),
        ("🎧 Зарядить наушники",     "🏹 Проверить тетиву лука и оперение стрел"),
        # ── 25 офисных (древняя метафора) ──
        ("🚰 Выпить стакан воды",     "💧 Глоток из родника — освежает"),
        ("🪟 Посмотреть в окно",      "🌄 Взгляд на горизонт — проверить, нет ли стаи"),
        ("📝 Записать мысль",         "🦴 Зарубка на кости — мысль не уйдёт"),
        ("🗑️ Закрыть лишние вкладки", "🔥 Сжечь хворост — оставить только нужное"),
        ("🧘 Три глубоких вдоха",     "🌬️ Три вдоха ветра — собраться"),
        ("📧 Ответить на одно письмо", "🪶 Отправить весть вестником — одно послание"),
        ("🎯 Выбрать одну задачу",    "🎯 Выбрать одну добычу — остальное подождёт"),
        ("🚶 Пройтись до кулера",     "🏃 Дойти до родника — ноги размять"),
        ("☀️ Встать с кресла",        "🪨 Отойти от рабочего камня — спина отдыхнет"),
        ("📊 Проверить одну цифру",   "🧮 Пересчитать зёрна — одна мера"),
        ("🧹 Убрать 3 файла с рабочего стола", "🪵 Убрать три щепки — место для нового"),
        ("💡 Включить лампу дневного света", "🔥 Развести огонь ярче — видеть лучше"),
        ("🪑 Настроить высоту кресла", "🪨 Подложить камень под сиденье — ровнее"),
        ("🌡️ Проверить температуру в комнате", "🌤️ Проверить ветер — не слишком ли холодно"),
        ("🎵 Включить фоновую музыку", "🎵 Сыграть на костяной флейте — один звук"),
        ("📅 Посмотреть календарь на сегодня", "🌙 Проверить фазу луны — день определён"),
        ("✉️ Написать одно короткое сообщение", "📜 Начертить один знак на глине — связь"),
        ("🧴 Увлажнить руки кремом",   "🐻 Смазать руки медвежьим жиром — трещины заживут"),
        ("🕯️ Зажечь свечу/ароматизатор", "🌿 Бросить травы в огонь — запах для духов"),
        ("🧊 Взять лёд в стакан",      "❄️ Положить снег в кожаный мешок — вода останется холодной"),
        ("📱 Поставить телефон экраном вниз", "🪶 Убрать перо в чехол — не отвлекаться"),
        ("🧵 Поправить шнурок",       "🌿 Завязать ремень из лозы — туже"),
        ("🍵 Заварить чай/кофе",      "🍵 Бросить кору в воду — настой для бодрости"),
        ("🗂️ Сложить бумаги в стопку", "🪵 Сложить дрова ровнее — порядок в шалаше"),
        ("🪞 Посмотреться в зеркало", "💧 Взглянуть в лужу — узнать себя"),
    ],
    "rare": [
        ("💬 Написать жене",          "💬 Поговорить с женой у общего очага"),
        ("🗣 Поболтать с супругой",   "🗣 Обсудить планы на завтрашнюю охоту"),
        ("🐕 Поиграть с собакой",    "🐕 Погладить охотничью собаку — она заслужила"),
        ("📨 Написать другу",         "📨 Обменяться новостями с соседней стоянкой"),
        ("😂 Анекдот",                "😂 Рассказать байку у костра"),
        ("📅 Планы на завтра",        "📅 Посмотреть на фазу луны — она определяет охоту"),
        ("🚿 Душ",                    "🚿 Обмыться в реке — смыть запах перед охотой"),
        ("🌳 Прогулка",               "🌳 Выйти в лес — тихая охота"),
        ("🎵 Любимый трек",           "🎵 Сыграть на костяной флейте у костра"),
        ("🛏 Лечь пораньше",          "🔥 Устроиться ближе к костру — тепло и покой"),
        ("📞 Позвонить родителям",    "📯 Послать гонца к родному племени — весть о жизни"),
        ("🍲 Приготовить что-то вкусное", "🥘 Сварить похлёбку из дичи — угощение для двоих"),
        ("📸 Сделать фото/скриншот",  "🎨 Нарисовать один знак на камне — память о дне"),
        ("🧩 Поразмышлять в тишине",  "🌌 Смотреть на звёзды — искать знаки"),
        ("🎁 Купить/заказать что-то маленькое", "🐚 Обменять ракушку на украшение — дар себе"),
    ],
    "legendary": [
        ("📱 Лента Дзена",            "🔥 Медитация: смотреть на узоры пламени"),
        ("🌍 Заморские каналы",       "🌍 Слушать рассказы про море от странника"),
        ("📚 Толковые каналы",        "📚 Старейшина рассказывает легенды племени"),
        ("💭 Мечтать над целями",     "💭 Загадать желание Духу Леса"),
        ("📈 Саморазвитие",           "⚒️ Придумать новый способ ретуши кремня"),
        ("🛒 Маркетплейсы",           "🏺 Осмотреть товары на обменной ярмарке"),
        ("🍦 Мороженое",              "❄️ Снежок с мёдом и кедровыми орехами"),
        ("🎧 Музыка в наушниках",     "👂 Прислушаться к шуму леса и реки"),
        ("🍦 Редкий вкус из Ледника", "❄️ Особая награда — /шаман раскроет тайну"),
        ("🎬 Посмотреть хорошее кино", "🔥 Смотреть на танец пламени целый час — история без слов"),
    ]
}

DOPAMINE_NEO = {
    "common": [
        # ── 25 неофисных (оседлая жизнь) ──
        ("🍬 Вкусняшка сладкая",      "🌾 Горсть свежемолотой пшеницы — первый урожай"),
        ("🍫 Шоколад",                "🫘 Бобы из хранилища — редкость для чужака"),
        ("🍎 Фрукт",                  "🍇 Дикий инжир с анатолийских склонов"),
        ("🥪 Сытный бутер",           "🫓 Лепёшка из ячменной муки на раскалённом камне"),
        ("☕ Кофе",                   "🌿 Отвар из трав — привычка оседлого человека"),
        ("🍵 Чай",                    "🌾 Настой на злаковых отрубях — согревает"),
        ("🧃 Напиток",                "🍶 Первое брожёное зерно — зачатки пива"),
        ("🪥 Почистить зубы",         "🌾 Пожевать стебель ячменя — чистит зубы"),
        ("💧 Умыться",                "💧 Умыться из каменного корыта"),
        ("🧼 Помыть руки",            "🖐️ Отмыть руки от земли и глины"),
        ("🧦 Сменить носки",          "🧶 Сменить льняные обмотки — ткань уже есть"),
        ("👕 Сменить футболку",       "👘 Сменить грубую льняную рубаху"),
        ("🪟 Проветрить",             "🌬️ Открыть дымовое отверстие в кровле дома"),
        ("🧹 Убрать со стола",        "🌾 Смести зерновую шелуху с тока"),
        ("🛏 Заправить кровать",      "🌾 Заменить солому в матрасе на свежую"),
        ("✨ Порядок",                "✨ Разложить семена по кожаным мешочкам"),
        ("🚶 Пройтись",              "🚶 Обойти поле — проверить всходы"),
        ("🙆 Потянуться",            "🙆 Потянуться после работы с тяжёлым камнем"),
        ("🏋️ Поприседать",          "🏋️ Приседания с мешком зерна"),
        ("🔄 Круги шеей",            "🔄 Размять шею после кладки стен"),
        ("🤸 Разминка",              "🤸 Разминка перед работой в каменоломне"),
        ("🤫 Три минуты тишины",     "🤫 Три минуты смотреть на поле — слышать рост"),
        ("😌 Самомассаж лица",       "😌 Растереть лицо глиняной водой"),
        ("🔋 Зарядить телефон",      "🎒 Проверить запасы семян на завтра"),
        ("🎧 Зарядить наушники",     "🐐 Проверить загон для коз"),
        # ── 25 офисных (древняя метафора) ──
        ("🚰 Выпить стакан воды",     "🏺 Глоток из кувшина — вода из колодца"),
        ("🪟 Посмотреть в окно",      "🏛️ Взгляд на строящуюся стену — проверить ровность"),
        ("📝 Записать мысль",         "📜 Начертить знак на глиняной табличке — мысль останется"),
        ("🗑️ Закрыть лишние вкладки", "🌾 Убрать сорняки — оставить только пшеницу"),
        ("🧘 Три глубоких вдоха",     "🌬️ Три вдоха ветра с поля — собраться"),
        ("📧 Ответить на одно письмо", "📜 Отправить глиняную табличку — одно послание"),
        ("🎯 Выбрать одну задачу",    "🌾 Выбрать одно поле для прополки — остальное завтра"),
        ("🚶 Пройтись до кулера",     "🏃 Выйти во двор — ноги размять у колодца"),
        ("☀️ Встать с кресла",        "🪨 Отойти от верстака — спина отдохнёт"),
        ("📊 Проверить одну цифру",   "🧮 Пересчитать мешок зерна — одна мера"),
        ("🧹 Убрать 3 файла с рабочего стола", "🌾 Убрать три снопа — место для нового урожая"),
        ("💡 Включить лампу дневного света", "🔥 Зажечь лучину — светлее в каменном доме"),
        ("🪑 Настроить высоту кресла", "🪨 Подложить камень под сиденье — ровнее"),
        ("🌡️ Проверить температуру в комнате", "🌤️ Проверить ветер — не слишком ли жарко для зерна"),
        ("🎵 Включить фоновую музыку", "🎵 Сыграть на глиняной флейте — один звук"),
        ("📅 Посмотреть календарь на сегодня", "🌙 Проверить фазу луны — пора сеять или жать"),
        ("✉️ Написать одно короткое сообщение", "📜 Начертить один знак на глине — связь с другим поселением"),
        ("🧴 Увлажнить руки кремом",   "🫒 Смазать руки оливковым маслом — трещины заживут"),
        ("🕯️ Зажечь свечу/ароматизатор", "🌿 Бросить травы в очаг — запах для богов"),
        ("🧊 Взять лёд в стакан",      "❄️ Положить снег в кувшин — вода останется холодной"),
        ("📱 Поставить телефон экраном вниз", "🪶 Убрать перо в глиняный сосуд — не отвлекаться"),
        ("🧵 Поправить шнурок",       "🌿 Завязать ремень из лозы — туже"),
        ("🍵 Заварить чай/кофе",      "🍵 Залить зерно кипятком — настой для бодрости"),
        ("🗂️ Сложить бумаги в стопку", "🌾 Сложить снопы ровнее — порядок в житнице"),
        ("🪞 Посмотреться в зеркало", "💧 Взглянуть в лужу у колодца — узнать себя"),
    ],
    "rare": [
        ("💬 Написать жене",          "💬 Поговорить с женой — оседлая жизнь это позволяет"),
        ("🗣 Поболтать с супругой",   "🗣 Обсудить план следующего посева"),
        ("🐕 Поиграть с собакой",    "🐕 Погладить первую одомашненную собаку"),
        ("📨 Написать другу",         "📨 Отправить весть в Левант — откуда пришёл"),
        ("😂 Анекдот",                "😂 Рассказать байку у общинного очага"),
        ("📅 Планы на завтра",        "📅 Отметить фазу луны — по ней сеют"),
        ("🚿 Душ",                    "🚿 Обмыться в каменном бассейне — роскошь неолита"),
        ("🌳 Прогулка",               "🌾 Пройтись по своему полю — это твоё"),
        ("🎵 Любимый трек",           "🎵 Сыграть на глиняной флейте"),
        ("💑 Время с женой",          "🏠 Вечер в каменном доме вдвоём — у тебя теперь есть стены"),
        ("💆 Массаж от супруги",      "🫒 Она разотрёт плечи оливковым маслом — строитель устал"),
        ("🫂 Обнять жену",            "🫂 Обнять у очага — оседлая жизнь даёт это каждый вечер"),
        ("🍲 Приготовить что-то вкусное", "🥘 Сварить похлёбку из зерна и бобов — угощение для семьи"),
        ("📸 Сделать фото/скриншот",  "🎨 Начертить узор на глине — память о дне"),
        ("🧩 Поразмышлять в тишине",  "🌌 Смотреть на звёзды — искать знаки для посева"),
    ],
    "legendary": [
        ("📱 Лента Дзена",            "🔥 Медитация у ритуального огня Гёбекли-Тепе"),
        ("🌍 Заморские каналы",       "🌍 Слушать рассказы торговца про долину Нила"),
        ("📚 Толковые каналы",        "📚 Жрец объясняет смысл узоров на Т-столбах"),
        ("💭 Мечтать над целями",     "💭 Представить своё имя на камне этого места"),
        ("📈 Саморазвитие",           "🏺 Придумать новую форму глиняного сосуда"),
        ("🛒 Маркетплейсы",           "🏺 Осмотреть товары торговцев с севера"),
        ("🍦 Мороженое",              "🫒 Оливки с анатолийских склонов — они здесь есть"),
        ("🎧 Музыка в наушниках",     "👂 Слушать звуки первого постоянного поселения"),
        ("🍦 Редкий вкус из Ледника", "❄️ Особая награда — /шаман раскроет тайну"),
        ("🎬 Посмотреть хорошее кино", "🔥 Смотреть на танец пламени в ритуальном очаге — история без слов"),
    ]
}

# ── Ранговое обрамление (описательное) ──
RANK_FRAMING = {
    0:  "Тебе бросили кость: {reward}",
    1:  "Старший разрешил: {reward}",
    2:  "Мастер одобрил перерыв: {reward}",
    3:  "Тропа привела к: {reward}",
    4:  "Архив подсказал: {reward}",
    5:  "Старший у очага разрешил: {reward}",
    6:  "Чужак нашёл: {reward}",
    7:  "Строитель заслужил: {reward}",
    8:  "Сеятель увидел всходы и отдыхает: {reward}",
    9:  "Мастер обряда разрешил: {reward}",
    10: "Хранитель зерна открыл: {reward}",
    11: "Созидатель велел себе: {reward}",
}

# ── Генератор награды ──
def get_dopamine_reward(era: str = "natuf", rank_index: int = 0, hour: int = 0) -> str:
    pool = DOPAMINE_NATUF if era == "natuf" else DOPAMINE_NEO

    LEGENDARY_CHANCES = [0, 0, 3, 3, 5, 5, 8, 8, 12, 12, 18, 18]
    leg_chance = LEGENDARY_CHANCES[rank_index] if rank_index < 12 else 18
    if hour not in (19, 21):
        leg_chance = 0

    roll = random.randint(1, 100)
    if roll <= leg_chance:
        cat = "legendary"
    elif roll <= leg_chance + 25:
        cat = "rare"
    else:
        cat = "common"

    modern, ancient = random.choice(pool[cat])
    icon = "🏹" if era == "natuf" else "🌾"

    reward_text = f"{modern}\n{icon} {ancient}"
    frame = RANK_FRAMING.get(rank_index, "Награда: {reward}")
    return frame.format(reward=reward_text)


# ── GigaChat ─────────────────────────────────────────────────────────────────
class GigaChatAPI:
    def __init__(self):
        self.token_cache = {"token": None, "expires": None}

    async def get_token(self):
        if self.token_cache["token"] and self.token_cache["expires"]:
            if datetime.now().timestamp() < self.token_cache["expires"] - 60:
                return self.token_cache["token"]
        if not GIGACHAT_AUTH:
            return None
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(
                    GIGACHAT_OAUTH_URL,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                        "RqUID": str(uuid.uuid4()),
                        "Authorization": f"Basic {GIGACHAT_AUTH}"
                    },
                    data="scope=GIGACHAT_API_PERS",
                    ssl=ssl_ctx
                ) as resp:
                    if resp.status == 200:
                        d = await resp.json()
                        self.token_cache["token"] = d["access_token"]
                        self.token_cache["expires"] = d["expires_at"] / 1000
                        return d["access_token"]
        except Exception as e:
            logger.error(f"GigaChat auth: {e}")
        return None

    async def generate_image(self, prompt: str):
        token = await self.get_token()
        if not token:
            logger.warning("[IMG] No GigaChat token — images disabled")
            return None
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        try:
            timeout = aiohttp.ClientTimeout(total=90)
            async with aiohttp.ClientSession(timeout=timeout) as s:
                logger.info(f"[IMG] Sending prompt: {prompt[:80]}...")
                async with s.post(
                    f"{GIGACHAT_API_URL}/chat/completions",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Authorization": f"Bearer {token}"
                    },
                    json={
                        "model": "GigaChat-Max",
                        "messages": [{"role": "user", "content": prompt}],
                        "function_call": "auto"
                    },
                    ssl=ssl_ctx
                ) as resp:
                    body = await resp.text()
                    if resp.status != 200:
                        logger.error(f"[IMG] HTTP {resp.status}: {body[:300]}")
                        return None
                    d = json.loads(body)
                    content = d["choices"][0]["message"]["content"]
                    if '<img src="' in content:
                        start = content.find('<img src="') + 10
                        end = content.find('"', start)
                        file_id = content[start:end]
                        logger.info(f"[IMG] Got file_id: {file_id}")
                        async with s.get(
                            f"{GIGACHAT_API_URL}/files/{file_id}/content",
                            headers={"Authorization": f"Bearer {token}"},
                            ssl=ssl_ctx
                        ) as img_resp:
                            if img_resp.status == 200:
                                img_bytes = await img_resp.read()
                                logger.info(f"[IMG] Downloaded: {len(img_bytes)} bytes")
                                return img_bytes
                            else:
                                logger.error(f"[IMG] Download HTTP {img_resp.status}")
                    else:
                        logger.warning(f"[IMG] No <img> in response. Content: {content[:200]}")
        except Exception as e:
            logger.error(f"[IMG] Error: {e}")
        return None

    async def generate_text(self, prompt: str, temperature: float = 0.8):
        token = await self.get_token()
        if not token:
            return None
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(
                    f"{GIGACHAT_API_URL}/chat/completions",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Authorization": f"Bearer {token}"
                    },
                    json={
                        "model": "GigaChat-Max",
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": temperature
                    },
                    ssl=ssl_ctx
                ) as resp:
                    if resp.status == 200:
                        d = await resp.json()
                        return d["choices"][0]["message"]["content"]
        except Exception as e:
            logger.error(f"Text gen: {e}")
        return None

gigachat = GigaChatAPI()

async def generate_keeper_success_text(streak: int, rank_name: str) -> str:
    scenarios = [
        "спор за место у костра между двумя охотниками",
        "неравный раздел добычи",
        "долг инструментом — нож затуплен и не возвращён",
        "конфликт поколений — старший не хочет учить молодого",
        "спор о маршруте — север или запад",
        "брачная сделка — обмен навыка на ресурс",
        "чужак просит ночлег у стоянки",
        "кто-то взял чужую долю зерна",
    ]
    scenario = random.choice(scenarios)
    prompt = (
        f"Ты — {rank_name} в первобытном обществе. "
        f"Серия выполненных соглашений: {streak} дней. "
        f"Сегодня ты разрешил ситуацию: {scenario}. "
        f"Опиши коротко (2-3 предложения) конкретные действия: жесты, детали, результат. "
        f"Стиль: сдержанный, деловой, без пафоса. Только факты."
    )
    result = await gigachat.generate_text(prompt)
    return result or "Соглашение сдержано. Порядок восстановлен."

# ── Ледник Шамана ─────────────────────────────────────────────────────────────
try:
    import importlib.util as _ilu, pathlib as _pl
    _at_path = _pl.Path(__file__).parent / "adult_treats.py"
    _at_spec = _ilu.spec_from_file_location("adult_treats", _at_path)
    _at_mod  = _ilu.module_from_spec(_at_spec)
    _at_spec.loader.exec_module(_at_mod)
    get_random_flavor   = _at_mod.get_random_flavor
    get_cipher_text     = _at_mod.get_cipher_text
    GLACIER_AVAILABLE   = True
except Exception as _e:
    logger.warning(f"adult_treats not loaded: {_e}")
    GLACIER_AVAILABLE   = False
    def get_random_flavor(rank_index): return None
    def get_cipher_text(rank_index): return "Ледник Шамана недоступен."


# ── GigaChat генераторы ───────────────────────────────────────────────────────
async def generate_rank_up_story(old_rank: dict, new_rank: dict, total_deeds: int) -> str:
    era = ("мезолитическом племени Натуфа (~11 000 до н.э.)"
           if old_rank["era"] == "natuf"
           else "раннем неолите Анатолии у Гёбекли-Тепе (~9 500 до н.э.)")
    prompt = (
        f"Напиши короткую (3-4 предложения) сцену из жизни первобытного человека. "
        f"Эпоха: {era}. "
        f"Он вырос с ранга «{old_rank['name']}» до «{new_rank['name']}». "
        f"За плечами {total_deeds} выполненных дел. "
        f"Один жест, один взгляд, одна деталь (запах, звук, ощущение). "
        f"Никакой патетики. Только земное, телесное, настоящее. "
        f"Стиль: жёсткий, короткий, без лишних слов."
    )
    return await gigachat.generate_text(prompt) or ""

async def generate_weekly_report_text(rank_name: str, week_deeds: int,
                                       total_deeds: int, era: str) -> str:
    era_label = "Натуфа" if era == "natuf" else "Анатолии"
    prompt = (
        f"Голос племени {era_label}. Итог недели для «{rank_name}»: "
        f"{week_deeds} дел за неделю, всего {total_deeds}. "
        f"2-3 предложения: достойно или нет, что это значит для выживания. "
        f"Стиль: суровый, без похвалы, без жалости. Факты и последствия."
    )
    return await gigachat.generate_text(prompt) or f"Итог недели: {week_deeds} дел."

# ── Утилиты времени ───────────────────────────────────────────────────────────
def now_msk() -> datetime:
    return datetime.now(TIMEZONE)

def today_msk() -> date:
    return now_msk().date()

def today_str() -> str:
    return today_msk().isoformat()

def parse_date(s: str) -> date:
    return date.fromisoformat(s)

# ── Логика рангов и переходов ─────────────────────────────────────────────────
def get_current_schedule_idx() -> int:
    today = today_msk()
    current = 0
    for i, s in enumerate(RANK_SCHEDULE):
        if today >= parse_date(s["start"]):
            current = i
    return current

def is_holiday_mode() -> bool:
    today = today_msk()
    idx = get_current_schedule_idx()
    sched = RANK_SCHEDULE[idx]
    active_from = parse_date(sched["active_from"])
    start = parse_date(sched["start"])
    return start <= today < active_from

def is_habit_vacation() -> bool:
    return get_current_schedule_idx() == 9 and is_holiday_mode()


def morning_plans_question(rank_index: int) -> str:
    if rank_index >= grain.RANK_INDEX:
        return URGENT_QUESTION
    return "У тебя есть 4 дела на сегодня? (есть/нет)"


def is_bot_active() -> bool:
    return today_msk() < BOT_END_DATE

def is_victory_day() -> bool:
    return today_msk() == VICTORY_DATE

def effective_deeds_needed(data: dict) -> int:
    rank = get_rank_data(data["rank_index"])
    base = rank["deeds_needed"]
    if rank.get("grain"):
        return base
    carry = data.get("carry_deeds", 0)
    return max(1, base - carry)


def get_rank_hunger_thresholds(data: dict) -> tuple:
    rank = get_rank_data(data["rank_index"])
    warn = rank.get("hunger_warning_hours", HUNGER_WARNING_HOURS)
    riot = rank.get("hunger_riot_hours", HUNGER_RIOT_HOURS)
    return warn, riot


def get_rank_hunger_text(data: dict, mode: str) -> str:
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    hours = get_hunger_hours(data)

    if mode == "warning":
        template = rank.get("hunger_warning_text",
            "⚠️ {rank_name} — пауза затянулась. Действуй, пока не поздно.")
        return template.format(rank_name=rank["name"], hours=hours)

    if mode == "riot":
        template = rank.get("hunger_riot_text",
            "🔥 {rank_name} — уже {hours:.0f} ч. без дела. Племя теряет терпение.")
        return template.format(rank_name=rank["name"], hours=hours)

    return ""


def progress_bar(current: int, total: int, length: int = 10) -> str:
    if total <= 0:
        return "█" * length
    filled = int(length * min(current, total) / total)
    return "█" * filled + "░" * (length - filled)

# ── Данные ────────────────────────────────────────────────────────────────────
def load_data() -> dict:
    fp = DATA_DIR / "path_data.json"
    default = {
        "user_id": None,
        "rank_index": 0,
        "rank_deeds": 0,
        "carry_deeds": 0,
        "total_deeds": 0,
        "current_date": None,
        "morning_done": False,
        "waiting_for_plans": False,
        "waiting_for_evening": False,
        "evening_streak": 0,
        "hunger_notified": False,
        "last_deed_time": None,
        "last_dopamine_hour": None,
        "goodnight_sent": False,
        "superhero_flag": False,
        "superhero_morning_flag": False,
        "keeper_streak": 0,
        "total_keeper_success": 0,
        "waiting_for_keeper": False,
        "victory_shown": False,
        "week_deeds": 0,
        "week_start": today_str(),
        "weekly_report_sent": False,
        "milestones_shown": [],
        "rank_transitions_shown": [],
        "excess_pool": 0,
        "penalty_pool": 0,
        "rewards_earned": 0,
    }
    # PATCH-10: испорченный файл не превращается молча в «нулевой» прогресс — берём копию
    saved, _status = safe_store.safe_load(fp, lambda: dict(default))
    for k in default:
        if k not in saved:
            saved[k] = default[k]
    if not saved.get("user_id"):
        saved["user_id"] = OWNER_ID
    if initialize_grain_debt(saved):
        save_data(saved)
    return saved


def initialize_grain_debt(data: dict) -> bool:
    if data["rank_index"] == grain.RANK_INDEX and not data.get("grain_debt_initialized"):
        data["penalty_pool"] = grain.debt(data["rank_deeds"], get_rank_data(grain.RANK_INDEX))
        data["grain_debt_initialized"] = True
        return True
    return False

def save_data(data: dict) -> bool:
    # PATCH-10: запись через временный файл; прогресс «назад» (102 → 0) записать нельзя
    return safe_store.guarded_save(DATA_DIR / "path_data.json", data, guard_keys=("total_deeds", "rank_index"))

def load_commandments() -> list:
    for fp in [DATA_DIR / "commandments.json", Path(__file__).parent / "commandments.json"]:
        try:
            if fp.exists():
                with open(fp, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
    return []

def get_hunger_hours(data: dict) -> float:
    if not data.get("last_deed_time"):
        return 0.0
    last = datetime.fromisoformat(data["last_deed_time"])
    if last.tzinfo is None:
        last = TIMEZONE.localize(last)
    return (now_msk() - last).total_seconds() / 3600

def get_hunger_mode(data: dict) -> str:
    h = get_hunger_hours(data)
    warn, riot = get_rank_hunger_thresholds(data)
    if h < warn:
        return "good"
    elif h < riot:
        return "bad"
    return "riot"

def rank_status_text(data: dict) -> str:
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    deeds = data["rank_deeds"]
    needed = effective_deeds_needed(data)
    carry = data.get("carry_deeds", 0)

    era_label = "⚰️ НАТУФ" if idx < 6 else "🏛 НЕОЛИТ"
    era_num = f"Ранг {idx+1}/6" if idx < 6 else f"Ранг {idx-5}/6"
    holiday = " 🎉 ПРАЗДНИК" if is_holiday_mode() else ""

    lines = [
        f"📍 {era_label}  |  {era_num}{holiday}",
        f"🎖 {rank['name']}",
        f"💬 {rank['short']}",
        ""
    ]

    excess = data.get("excess_pool", 0)
    penalty = data.get("penalty_pool", 0)

    if idx == 11:
        lines.append("👑 ТЫ НА ВЕРШИНЕ. Созидатель места.")
        lines.append(f"⚒️ Всего дел: {data['total_deeds']}/174")
    else:
        bar = progress_bar(deeds, needed)
        _dg = rank.get("words", {}).get("deeds_gen", "")       # PATCH-11
        displayed = min(deeds, needed) if rank.get("grain") else deeds
        lines.append(f"⚒️ [{bar}] {displayed}/{needed} {_dg}".rstrip())
        lines.append(f"📊 Всего дел: {data['total_deeds']}/174")
        if deeds < needed:
            goal = "До нормы" if rank.get("grain") else "До следующего ранга"
            lines.append(f"🎯 {goal}: {needed - deeds} {_dg}".rstrip())
        elif rank.get("grain"):
            lines.append(f"🌾 Норма закрыта · погашение долга: {deeds - needed}/{rank['grain']['reserve_deeds']} дел.")
        else:
            over = deeds - needed
            lines.append(f"🔥 Норма выполнена! Сверхдел сверх нормы: {over} — ждём даты перехода.")
        if excess > 0:
            lines.append(f"⚡ Пул сверхдел: {excess}  →  /reward = супернаграда")
        if penalty > 0:
            lines.append(f"🔴 Долг с прошлых рангов: {penalty} дел")
        _gl = sower.status_line(data, rank)                 # PATCH-9
        if _gl:
            lines.append(_gl)
        if rank.get("coin"):                                # PATCH-11
            lines.append(rank["coin"]["status_line"].format(
                coins=int(data.get("coins", 0)), spent=int(data.get("coins_spent_rank", 0))))
        if sower.is_sick(data, today_str()):
            lines.append("🤒 Сегодня больничный — голод спит.")         # PATCH-10: серии больше нет
        try:
            lines.append(habits.status_line(habits.load(), today_msk()))  # PATCH-10
        except Exception as e:
            logger.error(f"habits status: {e}")

    if rank.get("grain"):
        lines.append(f"🌾 Шаги: {grain.steps(data)}/150 · закрыто дел: {deeds}/{grain.deed_limit(rank)}")
        lines.append(f"🌾 Зарубки текущего дела в Telegram: {data.get('stones_in_deed', 0)}/5")
    if rank.get("grain") or data.get("grain_rewards"):
        lines.append(grain.summary(data))

    hours = get_hunger_hours(data)
    mode = get_hunger_mode(data)
    if is_holiday_mode():
        lines.append(f"\n🎉 Праздничный режим. Отдыхай.")
    elif hours < 0:
        lines.append(f"\n⏱️ Сытость: ещё {abs(hours):.1f} ч.")
    elif mode == "good":
        lines.append(f"\n⏱️ Без дела: {hours:.1f} ч.")
    elif mode == "bad":
        lines.append(f"\n⏱️ Без дела: {hours:.1f} ч.")
        lines.append(get_rank_hunger_text(data, "warning"))
    else:
        lines.append(f"\n⏱️ Без дела: {hours:.1f} ч.")
        lines.append(get_rank_hunger_text(data, "riot"))

    lines.append("\n/step · /done · /status · /video" if rank.get("grain") else "\n/done · /status · /rank · /path")
    return "\n".join(lines)

# ── Переход ранга (по дате) ───────────────────────────────────────────────────
ERA_TRANSITION_TEXT = """
🌍 ВЕЛИКИЙ ПЕРЕХОД

Ты прошёл Натуф. Шесть ступеней.
От падальщика до старшего у очага.

Но стоянка закрыта. Система не пускает выше.

На севере, за тремя горными хребтами,
строят из необтёсанного камня.
Сеют дикую пшеницу в борозды.
Собираются на праздники под звёздами Гёбекли-Тепе.

Там другие боги. Другая власть. Другой страх.

Твой натуфийский опыт — багаж, не трон.
Ты приходишь как опытный чужак.
Не с нуля — но и не старшим.

Анатолия не знает тебя.
Ты должен заставить её запомнить.

🏔 ЭПОХА: РАННИЙ НЕОЛИТ ТУРЦИИ (PPN)
~9 500 до н. э. Ты — Пришедший из Леванта.
"""

async def check_date_transitions(bot, user_id: int, data: dict):
    today = today_msk()
    shown = data.get("rank_transitions_shown", [])

    # PATCH-10: больше одного перехода сразу = файл прогресса пустой, а не реальные ранги.
    # 16.10.2026 так начислилось 126 дел долга. Теперь — прыжок без долга и предупреждение.
    pending = [s for s in RANK_SCHEDULE[1:] if today >= parse_date(s["start"]) and s["start"] not in shown]
    if len(pending) > 1:
        for s in pending:
            shown.append(s["start"])
        data["rank_transitions_shown"] = shown
        if pending[-1]["rank_idx"] > data["rank_index"]:
            data["rank_index"] = pending[-1]["rank_idx"]
            data["rank_deeds"] = 0
        initialize_grain_debt(data)
        save_data(data)
        await bot.send_message(
            chat_id=user_id,
            text=(f"⚠️ Пропущено сразу несколько переходов рангов ({len(pending)}) — похоже, файл прогресса пустой.\n"
                  f"Долг за них не начисляю. Если прогресс пропал — перешли боту последнюю копию "
                  f"файла path_data (бот присылает её раз в {TG_BACKUP_EVERY_DAYS} дня).")
        )
        return

    for sched in RANK_SCHEDULE[1:]:
        start_str = sched["start"]
        if today >= parse_date(start_str) and start_str not in shown:
            shown.append(start_str)
            data["rank_transitions_shown"] = shown

            new_idx = sched["rank_idx"]
            old_idx = data["rank_index"]

            if new_idx > old_idx:
                grain_rank = get_rank_data(old_idx).get("grain")
                needed = effective_deeds_needed(data)
                actual = data["rank_deeds"]
                diff = actual - needed
                carry = data.get("carry_deeds", 0) if grain_rank else 0

                if grain_rank:
                    data["grain_final_deeds"] = actual
                elif diff < 0:
                    data["penalty_pool"] = data.get("penalty_pool", 0) + abs(diff)
                else:
                    penalty = data.get("penalty_pool", 0)
                    if penalty > 0:
                        cover = min(diff, penalty)
                        diff -= cover
                        data["penalty_pool"] = penalty - cover
                    data["excess_pool"] = data.get("excess_pool", 0) + diff

                data["carry_deeds"] = data.get("excess_pool", 0) + carry
                data["excess_pool"] = 0
                data["rank_index"] = new_idx
                data["rank_deeds"] = 0
                stones.on_rank_change(data)        # PATCH-8: счётчики камней ранга в ноль
                sower.on_rank_change(data)         # PATCH-9: семена ранга в ноль
                data["coins_spent_rank"] = 0       # PATCH-11
                initialize_grain_debt(data)
                save_data(data)

                new_rank = get_rank_data(new_idx)
                old_rank_data = get_rank_data(old_idx)

                if old_idx == 5:
                    msg = ERA_TRANSITION_TEXT
                else:
                    promo = old_rank_data.get("promotion_text", "")
                    msg = f"🔥 ПЕРЕХОД!\n\n{promo}\n\n⬆️ Теперь ты: {new_rank['name']}"

                active_from = parse_date(sched["active_from"])
                if today < active_from:
                    holiday_days = (active_from - today).days
                    msg += f"\n\n🎉 Праздничный режим: {holiday_days} дн. отдыха."

                excess_pool = data.get("excess_pool", 0)
                penalty_pool = data.get("penalty_pool", 0)
                new_needed = effective_deeds_needed(data)

                if new_idx == grain.RANK_INDEX:
                    msg += "\n\n🌾 Норма — 12 дел. Отмечай шаги кнопкой «Зарубка», целое дело — «Сделано»."
                    msg += f"\n🔴 Остаток долга: {penalty_pool}."
                elif grain_rank:
                    msg += f"\n\n🌾 Закрыто в XI ранге: {actual}/30 · остаток долга: {penalty_pool}."
                elif excess_pool > 0 and penalty_pool > 0:
                    msg += (f"\n\n⚡ Сверхдел в пуле: {excess_pool}"
                            f"\n🔴 Долг закрыт частично. Остаток долга: {penalty_pool}"
                            f"\n🎯 Следующий ранг: {new_needed} дел"
                            f"\n💡 /reward — потратить сверхдело на супернаграду")
                elif excess_pool > 0:
                    msg += (f"\n\n⚡ Сверхдел в пуле: {excess_pool}"
                            f"\n🎯 Следующий ранг: {new_needed} дел"
                            f"\n💡 /reward — потратить сверхдело на супернаграду")
                elif penalty_pool > 0:
                    msg += (f"\n\n🔴 Долг перенесён: {penalty_pool} дел"
                            f"\n🎯 Следующий ранг: {new_needed} дел")

                await bot.send_message(chat_id=user_id, text=msg)

                story = await generate_rank_up_story(old_rank_data, new_rank, data["total_deeds"])
                if story:
                    await bot.send_message(chat_id=user_id, text=f"📖 {story}")

                img_prompt = new_rank.get("image_prompt")
                if img_prompt:
                    img = await cached_image(gigachat, img_prompt)
                    if img:
                        await bot.send_photo(
                            chat_id=user_id, photo=BytesIO(img),
                            caption=f"🎖 {new_rank['name']}"
                        )


# ═══════════════════════════════════════════════════════════════════════════════
# ═══ КОМАНДЫ ══════════════════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Главное меню — список всех команд"""
    if get_rank_data(load_data()["rank_index"]).get("grain"):
        await update.message.reply_text(
            "📋 ДЕРЖАТЕЛЬ ЗЕРНА\n\n"
            "🌾 /step — Зарубка (+4 ч) · ⚒️ /done — закрыть дело (+12 ч)\n"
            f"{grain.IMPORT_HINT}\n"
            "/status — ход ранга · /balance — остаток долга\n"
            "/stash — запасы · /keys — ключи\n"
            "/video — наличие серий · /video retry — дослать открытые · /video test — проверить видео\n"
            "/habit · /habits — привычки · /sick — день восстановления\n"
            "/rank · /path · /schedule — ранг и даты · /backup — сохранить прогресс",
            reply_markup=main_keyboard(),
        )
        return
    msg = (
        "📋 МЕНЮ КОМАНД\n\n"
        "⚒️ /done — Выполнить дело (+картинка)\n"
        "🤔 /tried — Пытался (+2 ч сытости)\n"
        "❌ /penalty — Неудача (-1 ч сытости)\n"
        "💥 /penalty20 — Катастрофа (-20 ч сытости)\n\n"
        "📊 /status — Твой статус\n"
        "🎖 /rank — Описание ранга\n"
        "🗺 /path — Весь путь\n"
        "📜 /schedule — Расписание\n"
        "📊 /balance — Долги и избыток\n"
        "\n"
        "🌱 /step — Борозда (+семя)  ·  /seed текст — семя в сумку  ·  /bag — сумка\n"   # PATCH-9
        "🌾 /granary — Житница  ·  /sick — Заболел\n\n"                                      # PATCH-9
        "🌱 /habit — вопрос о привычке сейчас  ·  /habits — план привычек\n"                    # PATCH-10
        "🎬 /video — ролики ранга  ·  💾 /backup — копия файлов сейчас\n\n"                   # PATCH-10
        "🎁 /reward — Супернаграда\n"
        "💰 /paydebt — Погасить долг\n"
        "📦 /carry — Перенести вперёд\n\n"
        "🧊 /shaman — Ледник Шамана\n"
        "🔮 /wisdom — Мудрость эпохи\n\n"
        "Жми кнопки ниже 👇"
    )
    await update.message.reply_text(msg, reply_markup=main_keyboard())


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Расписание всех рангов"""
    lines = ["📜 РАСПИСАНИЕ 12 РАНГОВ\n"]
    current_idx = get_current_schedule_idx()

    lines.append("═══ НАТУФИЙСКАЯ КУЛЬТУРА ═══")
    for i in range(6):
        r = get_rank_data(i)
        sched = RANK_SCHEDULE[i]
        start = parse_date(sched["start"])
        active = parse_date(sched["active_from"])
        prefix = "👉" if i == current_idx else "✅" if i < current_idx else "⬜"
        date_str = f"{start.strftime('%d.%m')}→{active.strftime('%d.%m')}"
        lines.append(f"{prefix} {i+1}. «{r['name']}» [{date_str}] — {r['deeds_needed']} дел")

    lines.append("\n═══ РАННИЙ НЕОЛИТ ТУРЦИИ ═══")
    for i in range(6):
        idx = i + 6
        r = get_rank_data(idx)
        sched = RANK_SCHEDULE[idx]
        start = parse_date(sched["start"])
        active = parse_date(sched["active_from"])
        prefix = "👉" if idx == current_idx else "✅" if idx < current_idx else "⬜"
        date_str = f"{start.strftime('%d.%m')}→{active.strftime('%d.%m')}"
        lines.append(f"{prefix} {i+1}. «{r['name']}» [{date_str}] — {r['deeds_needed']} дел")

    total_natuf = sum(get_rank_data(i)["deeds_needed"] for i in range(6))
    total_neo = sum(get_rank_data(i)["deeds_needed"] for i in range(6, 12))
    lines.append(f"\n📊 Всего: {total_natuf}+{total_neo} = {total_natuf+total_neo} дел")
    lines.append(f"🏁 Финал: {VICTORY_DATE.strftime('%d.%m.%Y')}")   # PATCH-10
    await update.message.reply_text("\n".join(lines), reply_markup=main_keyboard())


async def cmd_wisdom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Мудрость эпохи: ранг + случайная заповедь = история от GigaChat"""
    data = load_data()
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    commandments = load_commandments()

    if not commandments:
        await update.message.reply_text("📜 Заповеди не загружены.")
        return

    # Случайная заповедь из всех 12
    cmd = random.choice(commandments)

    era_desc = (
        "Натуфийская культура Леванта, ~12000-10500 до н.э. "
        "Люди живут в полуподземных домах, собирают дикую пшеницу, охотятся на газелей."
        if rank["era"] == "natuf" else
        "Ранний неолит Анатолии, ~9500-8000 до н.э. "
        "Люди строят каменные дома, сеют зерно, возводят Гёбекли-Тепе."
    )

    prompt = (
        f"Ты — {rank['name']} в {era_desc}\n\n"
        f"Сегодняшняя заповедь: «{cmd['short']}» — {cmd['full']}\n\n"
        f"Напиши короткую сцену из жизни этого человека (1-3 абзаца). "
        f"Он сталкивается с ситуацией, связанной с этой заповедью. "
        f"Живые детали: запахи, звуки, жесты, ощущения. "
        f"Стиль: земной, телесный, без пафоса. Конкретика, а не общие фразы.\n\n"
        f"Например, если ранг 'Падальщик у края' и заповедь 'Принимай крученые мячи', "
        f"то сцена про риск, шанс, попытку — даже отпугнуть гиен от туши опасно, "
        f"но принести кости и шкуру — это шанс быть замеченным племенем."
    )

    await update.message.reply_text("🔮 Шаман читает кости...", reply_markup=main_keyboard())

    result = await gigachat.generate_text(prompt, temperature=0.9)
    if result:
        await update.message.reply_text(
            f"🔮 МУДРОСТЬ ЭПОХИ\n\n"
            f"🎖 Ранг: «{rank['name']}»\n"
            f"📜 Заповедь {cmd['id']}: «{cmd['short']}»\n\n"
            f"{result}",
            reply_markup=main_keyboard()
        )
    else:
        # Fallback если GigaChat не отвечает
        era = "Натуфа" if rank["era"] == "natuf" else "Анатолия"
        await update.message.reply_text(
            f"🔮 МУДРОСТЬ ЭПОХИ\n\n"
            f"🎖 Ранг: «{rank['name']}» ({era})\n"
            f"📜 Заповедь {cmd['id']}: «{cmd['short']}»\n\n"
            f"{rank['full']}\n\n"
            f"💡 {cmd['full']}",
            reply_markup=main_keyboard()
        )


async def cmd_shaman(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Секретная команда — расшифровка Ледника Шамана"""
    data = load_data()
    rank_index = data.get("rank_index", 0)
    cipher = get_cipher_text(rank_index)
    if len(cipher) <= 4000:
        await update.message.reply_text(cipher, reply_markup=main_keyboard())
    else:
        chunks = [cipher[i:i+4000] for i in range(0, len(cipher), 4000)]
        for i, chunk in enumerate(chunks):
            await update.message.reply_text(
                chunk,
                reply_markup=main_keyboard() if i == len(chunks)-1 else None
            )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    data["user_id"] = update.effective_user.id
    save_data(data)
    rank = get_rank_data(data["rank_index"])
    if rank.get("grain"):
        await cmd_menu(update, context)
        return
    idx = data["rank_index"]
    era = "НАТУФИЙСКАЯ КУЛЬТУРА (~13 000 до н. э.)" if idx < 6 \
          else "РАННИЙ НЕОЛИТ ТУРЦИИ (~9 500 до н. э.)"
    needed = effective_deeds_needed(data)
    await update.message.reply_text(
        f"🏕 ПУТЬ ЧЕРЕЗ ЭПОХИ v3\n\n"
        f"📍 {era}\n"
        f"🎖 {rank['name']}\n\n"
        f"{rank['short']}\n\n"
        f"⚒️ /done — дело сделано\n"
        f"📊 /status — твой статус\n"
        f"🎖 /rank — описание ранга\n"
        f"🗺 /path — весь путь\n"
        f"📜 /schedule — расписание\n"
        f"🔮 /wisdom — мудрость\n\n"
        f"До нормы ранга: {max(0, needed - data['rank_deeds'])} дел.\n"
        f"Переходы по расписанию. Лишние дела — в запас.",
        reply_markup=main_keyboard()
    )


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_bot_active():
        await update.message.reply_text("Путь завершён.")
        return

    data = load_data()
    rank = get_rank_data(data["rank_index"])
    grain_rank = rank.get("grain")
    if grain_rank and data["rank_deeds"] >= grain.deed_limit(rank):
        await update.message.reply_text("🌾 Все 30 дел ранга закрыты.", reply_markup=main_keyboard())
        return

    grain_line = grain.record_deed(data, rank) if grain_rank else None
    data["rank_deeds"] += 1
    data["total_deeds"] += 1
    data["week_deeds"] = data.get("week_deeds", 0) + 1
    last = datetime.fromisoformat(data.get("last_deed_time") or now_msk().isoformat())
    if last.tzinfo is None:
        last = TIMEZONE.localize(last)
    data["last_deed_time"] = (last + timedelta(hours=12)).isoformat()   # PATCH-8: дело = +12ч
    data["hunger_notified"] = False
    stones.on_done(data)                       # PATCH-8: кладка закрыта
    granary_line = sower.on_done(data, rank)   # PATCH-9: поле → взнос в житницу
    if not save_data(data):
        await update.message.reply_text("Не удалось сохранить дело. Проверь /status и повтори.")
        return

    needed = effective_deeds_needed(data)
    deeds = data["rank_deeds"]
    phrase = random.choice(rank["done_phrases"])
    _w = rank.get("words", {})                       # PATCH-11: слова ранга (праздник/обряд)

    # Выбор продукта: каждое 5-е — редкий
    is_rare = (deeds % 5 == 0)
    product_list = rank.get("rare_products" if is_rare else "products")
    if not product_list:
        product_list = rank.get("products", [])

    product_name, product_img_prompt = random.choice(product_list) if product_list else (None, None)

    # Текст
    if grain_rank:
        msg = (
            f"⚒️ {phrase}\n\n"
            f"🌾 Норма: {min(deeds, needed)}/{needed} · закрыто: {deeds}/{grain.deed_limit(rank)}\n"
            f"{grain_line} · долг: {data['penalty_pool']}"
        )
    elif rank["deeds_needed"] > 0:
        remaining = max(0, needed - deeds)
        bar = progress_bar(deeds, needed)
        rare_mark = "🌟 " if is_rare else ""
        if product_name:
            msg = f"⚒️ {phrase}\n\n{rare_mark}{_w.get('deed_done', 'Ты выполнил дело')}: {product_name}\n\n[{bar}] {deeds}/{needed}"
        else:
            msg = f"⚒️ {phrase}\n\n[{bar}] {deeds}/{needed}"
        if remaining > 0:
            msg += f"\nДо ранга: {remaining} {_w.get('deeds_gen', '')}".rstrip()
        else:
            msg += f"\n🔥 Дел накоплено с запасом! Ждём даты перехода."
    else:
        rare_mark = "🌟 " if is_rare else ""
        if product_name:
            msg = f"👑 {phrase}\n\n{rare_mark}Ты выполнил дело: {product_name}"
        else:
            msg = f"👑 {phrase}"

    if is_holiday_mode():
        msg += "\n\n" + _w.get("holiday_done", "🎉 Праздничный режим — дело идёт в запас.")

    await update.message.reply_text(msg, reply_markup=main_keyboard())

    if grain_rank:
        await send_grain_videos(update, context)

    # Картинка GigaChat
    if product_img_prompt:
        img = await cached_image(gigachat, product_img_prompt)
        if img:
            caption = f"{'🌟 ' if is_rare else ''}{product_name}"
            await update.message.reply_photo(
                photo=BytesIO(img), caption=caption,
                reply_markup=main_keyboard()
            )
        else:
            # Fallback: если GigaChat недоступен, показать текстовое описание
            await update.message.reply_text(
                f"🎨 {product_name}\n📝 {product_img_prompt[:200]}...",
                reply_markup=main_keyboard()
            )

    # PATCH-8: шмотка за дело
    shm = stones.shmotka(rank)
    if shm:
        await update.message.reply_text(shm, reply_markup=main_keyboard())

    # PATCH-9: житница за поле
    if granary_line:
        await update.message.reply_text(granary_line, reply_markup=main_keyboard())

    # PATCH-9: сериал ранга — каждое N-е дело следующая серия по сюжету
    _vids = [] if grain_rank else sower.due_videos(data, rank, data["rank_index"])
    for _path, _cap, _idx in _vids:
        ok = await sower.send_video(context.bot, update.effective_chat.id, data, _path, _cap)
        if not ok:
            if _idx is not None:
                data["video_idx"][str(data["rank_index"])] = _idx       # эту и следующие — в следующий раз
            logger.warning(f"[VIDEO] not sent: {_path}")
            await update.message.reply_text(                                    # PATCH-10
                f"🎬 Серия не пришла: ролик {_path.name} не найден в папке media "
                f"или Telegram его не принял (подробности в логе).\n"
                f"Придёт на следующем {rank.get('video_every', 2)}-м деле, когда файл будет на месте. Проверить: /video",
                reply_markup=main_keyboard())
            break
    if _vids:
        save_data(data)

    # Вехи
    total = data["total_deeds"]
    data = load_data()
    shown = data.get("milestones_shown", [])
    if total in MILESTONES and total not in shown:
        shown.append(total)
        data["milestones_shown"] = shown
        save_data(data)
        await update.message.reply_text(MILESTONES[total], reply_markup=main_keyboard())


# PATCH-8 ── /step: камень = шаг. Сытость +4ч (пытался +2, дело +12)
async def cmd_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_bot_active():
        await update.message.reply_text("Путь завершён.")
        return
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    grain_rank = rank.get("grain")
    if grain_rank:
        if grain.steps(data) >= grain.deed_limit(rank) * grain.STEPS_PER_DEED:
            await update.message.reply_text("🌾 Все 150 шагов учтены. Закрытые дела смотри в /status.")
            return
        if data.get("stones_in_deed", 0) >= grain.STEPS_PER_DEED:
            await update.message.reply_text("🌾 Пять зарубок готовы. Нажми «⚒️ Сделано» для этого дела.")
            return
        grain.record_step(data)
    last = datetime.fromisoformat(data.get("last_deed_time") or now_msk().isoformat())
    if last.tzinfo is None:
        last = TIMEZONE.localize(last)
    if rank.get("step_additive") and data.get("last_deed_time"):   # PATCH-11: +4ч к текущему, голод не обнуляется
        data["last_deed_time"] = (last + timedelta(hours=4)).isoformat()
    else:
        data["last_deed_time"] = (max(last, now_msk()) + timedelta(hours=4)).isoformat()   # PATCH-8: камень = +4ч
    data["hunger_notified"] = False
    needed = effective_deeds_needed(data)
    deeds = min(data["rank_deeds"], needed) if grain_rank else data["rank_deeds"]
    msg = stones.add_stone(data, rank, now_msk().hour, deeds, needed)
    if grain_rank:
        msg += f"\n\n🌾 +4 ч сытости · +1 право открыть запас"
    _coin = rank.get("coin")                                   # PATCH-11: обряд = монетка
    if _coin:
        data["coins"] = int(data.get("coins", 0)) + 1
        msg += "\n\n" + _coin["earn_line"].format(coins=data["coins"])
    if not save_data(data):
        await update.message.reply_text("Не удалось сохранить шаг. Проверь /status и повтори.")
        return
    sp = sower.seed_prompt(rank)                                   # PATCH-9: борозда = монетка + семя
    if sp:
        msg += "\n\n" + sp
    await update.message.reply_text(msg, reply_markup=main_keyboard())


# PATCH-11 ── /session: потратить монетку на 15 минут сеанса видений
async def cmd_session(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    coin = rank.get("coin") or {}
    coins = int(data.get("coins", 0))
    if coins <= 0:
        await update.message.reply_text(coin.get("empty_text", "🪙 Монеток нет."), reply_markup=main_keyboard())
        return
    data["coins"] = coins - 1
    data["coins_spent_rank"] = int(data.get("coins_spent_rank", 0)) + 1
    data.setdefault("coins_log", []).append(now_msk().isoformat(timespec="minutes"))
    data["coins_log"] = data["coins_log"][-200:]
    save_data(data)
    if coin.get("letters"):                                    # одно из четырёх: буква и случайное число
        _l, _top = random.choice(coin["letters"])
        topic = f"{_l} {random.randint(0, int(_top))}"
    else:
        topic = random.choice(coin.get("topics") or ["любая страна на карте"])
    await update.message.reply_text(
        coin.get("spend_text", "🔮 Сеанс: 15 минут. {topic}. Осталось {coins}.").format(coins=data["coins"], topic=topic),
        reply_markup=main_keyboard())
    try:                                                    # через 15 минут — «сеанс закрыт»
        context.job_queue.run_once(session_end, int(coin.get("minutes", 20)) * 60,
                                   chat_id=update.effective_chat.id,
                                   data=coin.get("end_text", "⏰ Сеанс закрыт."))
    except Exception as e:
        logger.error(f"session timer: {e}")


async def session_end(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    await context.bot.send_message(chat_id=job.chat_id, text=job.data)


# PATCH-8 ── /hymn: стрела из колчана — включи мотивацию на телефоне
async def cmd_hymn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    await update.message.reply_text(stones.hymn(rank), reply_markup=main_keyboard())


# PATCH-9 ── /seed текст: семя в сумку. Без текста — ждём следующее сообщение.
async def cmd_seed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    text = " ".join(context.args) if getattr(context, "args", None) else ""
    if not text:
        sower.ensure_keys(data)
        data["waiting_for_seed"] = True
        save_data(data)
        await update.message.reply_text(
            "🌱 Напиши семя одной строкой: вопрос и число.\nНапример: «ТО-3 у дилера 38 тыс, у неофициала 24»",
            reply_markup=main_keyboard())
        return
    msg = sower.add_seed(data, text, today_str())
    save_data(data)
    await update.message.reply_text(msg, reply_markup=main_keyboard())


# PATCH-9 ── /bag: сумка семян
async def cmd_bag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    await update.message.reply_text(sower.bag_text(data), reply_markup=main_keyboard())


# PATCH-9 ── /granary [сумма]: житница; с числом — поправить вручную
async def cmd_granary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    args = getattr(context, "args", None) or []
    if args:
        try:
            amount = int(args[0].replace(" ", "").replace("_", ""))
        except ValueError:
            await update.message.reply_text("Напиши число: /granary 95000", reply_markup=main_keyboard())
            return
        msg = sower.set_granary(data, amount)
        save_data(data)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return
    await update.message.reply_text(sower.granary_text(data, rank), reply_markup=main_keyboard())


# PATCH-9 ── /sick: больничный на сегодня
async def cmd_sick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    text, new_last = sower.mark_sick(data, rank, now_msk(), data.get("last_deed_time"), TIMEZONE)
    data["last_deed_time"] = new_last
    save_data(data)
    hst = habits.load(); habits.mark_sick(hst, today_msk()); habits.save(hst)   # PATCH-10: только пометка в журнале
    await update.message.reply_text(text, reply_markup=main_keyboard())


async def cmd_tried(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Попытка даёт +2 часа сытости."""
    data = load_data()
    if data.get("last_deed_time"):
        last = datetime.fromisoformat(data["last_deed_time"])
        if last.tzinfo is None:
            last = TIMEZONE.localize(last)
        data["last_deed_time"] = (last + timedelta(hours=2)).isoformat()   # PATCH-8: пытался = +2ч
    else:
        data["last_deed_time"] = now_msk().isoformat()
    data["hunger_notified"] = False
    save_data(data)
    phrases = [
        "Попытка — не провал. Огонь сохранён. +2ч",
        "Ты старался. Это засчитано в кости. +2ч",
        "Иногда попытка — это всё, что есть. Принято. +2ч",
        "Работа была. Результата нет. Продолжай. +2ч"
    ]
    await update.message.reply_text(random.choice(phrases), reply_markup=main_keyboard())


async def cmd_penalty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Неудача — +1ч голод"""
    data = load_data()
    # +1ч голод: сдвигаем last_deed_time назад на 1 час
    if data.get("last_deed_time"):
        last = datetime.fromisoformat(data["last_deed_time"])
        if last.tzinfo is None:
            last = TIMEZONE.localize(last)
        data["last_deed_time"] = (last - timedelta(hours=1)).isoformat()
    data["hunger_notified"] = False
    save_data(data)
    rank = get_rank_data(data["rank_index"])
    deeds = data["rank_deeds"]
    needed = effective_deeds_needed(data)
    hours = get_hunger_hours(data)
    phrases = [
        f"💀 Ошибка. +1ч голод. Без дела: {hours:.1f}ч.",
        f"❌ Провал. +1ч голод. Без дела: {hours:.1f}ч.",
        f"🩸 Цена неудачи — +1ч голод. Без дела: {hours:.1f}ч.",
        f"⚠️ Племя недовольно. +1ч голод. Без дела: {hours:.1f}ч."
    ]
    bar = progress_bar(deeds, needed) if rank["deeds_needed"] > 0 else ""
    msg = random.choice(phrases)
    if bar:
        msg += f"\n[{bar}] {deeds}/{needed}"
    await update.message.reply_text(msg, reply_markup=main_keyboard())


async def cmd_penalty20(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Катастрофа — +20ч голод"""
    data = load_data()
    # +20ч голод: сдвигаем last_deed_time назад на 20 часов
    if data.get("last_deed_time"):
        last = datetime.fromisoformat(data["last_deed_time"])
        if last.tzinfo is None:
            last = TIMEZONE.localize(last)
        data["last_deed_time"] = (last - timedelta(hours=20)).isoformat()
    data["hunger_notified"] = False
    save_data(data)
    rank = get_rank_data(data["rank_index"])
    deeds = data["rank_deeds"]
    needed = effective_deeds_needed(data)
    hours = get_hunger_hours(data)
    hard_penalties = [
        f"💥 Катастрофа! +20ч голод. Без дела: {hours:.1f}ч.",
        f"🌊 Всё смыло. +20ч голод. Без дела: {hours:.1f}ч.",
        f"❄️ Племя в ярости. +20ч голод. Без дела: {hours:.1f}ч.",
        f"🐻 Разорил всё. +20ч голод. Без дела: {hours:.1f}ч.",
        f"⚡ Удар судьбы. +20ч голод. Без дела: {hours:.1f}ч."
    ]
    bar = progress_bar(deeds, needed) if rank["deeds_needed"] > 0 else ""
    msg = random.choice(hard_penalties)
    if bar:
        msg += f"\n[{bar}] {deeds}/{needed}"
    await update.message.reply_text(msg, reply_markup=main_keyboard())


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Баланс долгов и избытка"""
    data = load_data()
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    needed = effective_deeds_needed(data)
    deeds = data["rank_deeds"]
    excess = data.get("excess_pool", 0)
    penalty = data.get("penalty_pool", 0)
    carry = data.get("carry_deeds", 0)
    rewards = data.get("rewards_earned", 0)

    lines = ["📊 БАЛАНС ДЕЛ\n"]
    lines.append(f"🎖 Ранг: «{rank['name']}»")
    if rank.get("grain"):
        lines.append(f"⚒️ Норма: {min(deeds, needed)}/{needed} · закрыто {deeds}/{grain.deed_limit(rank)}")
    else:
        lines.append(f"⚒️ Прогресс: {deeds}/{needed}")
    lines.append(f"📈 Всего дел: {data['total_deeds']}/174")
    if carry > 0:
        lines.append(f"📦 Кэрриовер: {carry} (уменьшает следующий ранг)")
    if excess > 0:
        lines.append(f"⚡ Сверхдел: {excess} — можно потратить на /reward")
    if penalty > 0:
        if rank.get("grain"):
            lines.append(
                f"🔴 Остаток долга: {penalty} · в XI ранге долг уменьшают "
                f"до {rank['grain']['reserve_deeds']} дел после нормы."
            )
        else:
            lines.append(f"🔴 Долг: {penalty} дел — закрыть через /paydebt")
    if rewards > 0:
        lines.append(f"🎁 Супернаград получено: {rewards}")

    lines.append("\nКоманды:")
    lines.append("/reward — супернаграда (1 сверхдело)")
    if penalty > 0 and not rank.get("grain"):
        lines.append("/paydebt — погасить долг")
    if excess > 0 and idx < 11:
        lines.append("/carry — перенести в следующий ранг")

    await update.message.reply_text("\n".join(lines), reply_markup=main_keyboard())


async def cmd_paydebt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Погасить долг из избытка"""
    data = load_data()
    penalty = data.get("penalty_pool", 0)
    excess = data.get("excess_pool", 0)

    if penalty <= 0:
        await update.message.reply_text("✅ Долгов нет.", reply_markup=main_keyboard())
        return
    if get_rank_data(data["rank_index"]).get("grain"):
        await update.message.reply_text(
            f"🔴 Долг: {penalty}. Каждое закрытое дело после нормы погашает единицу долга.",
            reply_markup=main_keyboard(),
        )
        return
    if excess <= 0:
        await update.message.reply_text(
            f"❌ Нет сверхдел для погашения. Сделай больше нормы.",
            reply_markup=main_keyboard()
        )
        return

    # Погашаем 1 долг за 1 сверхдело
    amount = min(penalty, excess)
    data["penalty_pool"] = penalty - amount
    data["excess_pool"] = excess - amount
    save_data(data)

    await update.message.reply_text(
        f"✅ Долг погашен: {amount}\n"
        f"🔴 Осталось долга: {data['penalty_pool']}\n"
        f"⚡ Сверхдел осталось: {data['excess_pool']}",
        reply_markup=main_keyboard()
    )


async def cmd_carry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Перенести сверхдело в следующий ранг"""
    data = load_data()
    idx = data["rank_index"]
    excess = data.get("excess_pool", 0)

    if idx >= 11:
        await update.message.reply_text("👑 Ты на вершине. Некуда переносить.", reply_markup=main_keyboard())
        return
    if excess <= 0:
        await update.message.reply_text(
            "❌ Нет сверхдел. Сделай больше нормы.",
            reply_markup=main_keyboard()
        )
        return

    data["excess_pool"] = excess - 1
    data["carry_deeds"] = data.get("carry_deeds", 0) + 1
    save_data(data)

    next_rank = get_rank_data(idx + 1)
    new_carry = data["carry_deeds"]
    await update.message.reply_text(
        f"📦 Перенос выполнен!\n"
        f"+1 сверхдело в текущий ранг\n"
        f"📦 Кэрриовер: {new_carry}\n"
        f"⚡ Сверхдел осталось: {data['excess_pool']}",
        reply_markup=main_keyboard()
    )


async def cmd_collection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Музей артефактов — коллекция выполненных дел"""
    data = load_data()
    total = data.get("total_deeds", 0)
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    deeds = data["rank_deeds"]
    needed = effective_deeds_needed(data)

    lines = ["🏛️ МУЗЕЙ АРТЕФАКТОВ\n"]
    lines.append(f"⚒️ Всего дел за путь: {total}/174")
    lines.append(f"🎖 Текущий ранг: «{rank['name']}» — {deeds}/{needed}")

    # Собираем продукты из всех пройденных рангов + текущего
    all_products = []
    for r_idx in range(min(idx + 1, 12)):
        r = get_rank_data(r_idx)
        for pname, _ in r.get("products", []):
            all_products.append(f"{pname} (ранг {r_idx+1})")
        for pname, _ in r.get("rare_products", []):
            all_products.append(f"🌟 {pname} (ранг {r_idx+1})")

    if all_products:
        lines.append(f"\n📦 Артефактов в коллекции: {len(all_products)}")
        lines.append("\n".join(all_products[-10:]))  # последние 10
        if len(all_products) > 10:
            lines.append(f"\n...и ещё {len(all_products) - 10} артефактов")
    else:
        lines.append("\nМузей пуст. Начни собирать — /done")

    milestones = data.get("milestones_shown", [])
    if milestones:
        lines.append(f"\n🏆 Вехи достигнуты: {len(milestones)}")

    await update.message.reply_text("\n".join(lines), reply_markup=main_keyboard())


async def cmd_reward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    excess = data.get("excess_pool", 0)

    if excess <= 0:
        penalty = data.get("penalty_pool", 0)
        if penalty > 0:
            await update.message.reply_text(
                f"❌ Сверхдел нет. У тебя долг: {penalty} дел.\n"
                f"Сначала перекрой долг — потом награды.",
                reply_markup=main_keyboard()
            )
        else:
            await update.message.reply_text(
                "❌ Сверхдел нет. Сделай больше нормы ранга — тогда появятся.",
                reply_markup=main_keyboard()
            )
        return

    data["excess_pool"] = excess - 1
    data["rewards_earned"] = data.get("rewards_earned", 0) + 1
    rewards_total = data["rewards_earned"]
    save_data(data)

    rank = get_rank_data(data["rank_index"])
    remaining = data["excess_pool"]

    if rank["era"] == "natuf":
        flavor = random.choice([
            "Старший стоянки кивнул. Ты знаешь, что взять.",
            "Племя в твоём долгу. Бери что заработал.",
            "Охотник получает трофей. Ты знаешь какой.",
            "Добыча твоя. Ты это заслужил — без объяснений.",
            "Костёр горит для тебя сегодня. Бери своё.",
        ])
    else:
        flavor = random.choice([
            "Хозяин житницы знает свою цену. Бери.",
            "Созидатель берёт то, что ему причитается.",
            "Зерно убрано. Награда заработана. Ты знаешь какая.",
            "Анатолия щедра к тем, кто строит. Возьми своё.",
            "Мастер получает то, что мастер хочет.",
        ])

    msg = (
        f"🎁 СУПЕРНАГРАДА #{rewards_total}\n\n"
        f"{flavor}\n\n"
        f"⚡ Сверхдел в пуле: {remaining}"
    )
    if remaining > 0:
        msg += f"\n💡 /reward — ещё одна супернаграда"

    await update.message.reply_text(msg, reply_markup=main_keyboard())


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    await update.message.reply_text(rank_status_text(data), reply_markup=main_keyboard())


async def cmd_rank(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    idx = data["rank_index"]
    rank = get_rank_data(idx)
    era = "Натуфийская культура" if idx < 6 else "Ранний неолит Турции"
    era_pos = f"Ранг {idx+1}/6" if idx < 6 else f"Ранг {idx-5}/6"
    deeds = data["rank_deeds"]
    needed = effective_deeds_needed(data)
    carry = data.get("carry_deeds", 0)
    if rank.get("grain"):
        bar = f"Норма: {min(deeds, needed)}/{needed} · закрыто дел: {deeds}/{grain.deed_limit(rank)}"
        carry_info = ""
    else:
        bar = f"[{progress_bar(deeds, needed)}] {deeds}/{needed}" if rank["deeds_needed"] > 0 else "👑 Вершина"
        carry_info = f"\n⚡ Кэрриовер из прошлого ранга: -{carry}" if carry > 0 else ""

    sched = RANK_SCHEDULE[idx]
    start = parse_date(sched["start"])
    active = parse_date(sched["active_from"])
    date_info = f"\n📅 {start.strftime('%d.%m')} — {active.strftime('%d.%m.%Y')}"

    await update.message.reply_text(
        f"📜 {era}  |  {era_pos}{date_info}\n"
        f"🎖 {rank['name']}\n\n"
        f"{rank['full']}\n\n"
        f"⚒️ {bar}{carry_info}",
        reply_markup=main_keyboard()
    )


async def cmd_path(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    current_idx = data["rank_index"]
    lines = ["🗺 ПУТЬ ЧЕРЕЗ ЭПОХИ\n", "═══ НАТУФИЙСКАЯ КУЛЬТУРА ═══"]
    for i in range(6):
        r = get_rank_data(i)
        sched = RANK_SCHEDULE[i]
        date_info = f"  [{sched['start']}]"
        if i < current_idx:
            lines.append(f"✅ {i+1}. {r['name']}{date_info}")
        elif i == current_idx:
            d = data["rank_deeds"]
            n = grain.deed_limit(r) if r.get("grain") else effective_deeds_needed(data)
            lines.append(f"▶️ {i+1}. {r['name']} [{d}/{n}]{date_info} ← ТЫ ЗДЕСЬ")
        else:
            lines.append(f"⬜ {i+1}. {r['name']}{date_info}")
    lines.append("\n═══ РАННИЙ НЕОЛИТ ТУРЦИИ ═══")
    for i in range(6):
        idx = i + 6
        r = get_rank_data(idx)
        sched = RANK_SCHEDULE[idx]
        date_info = f"  [{sched['start']}]"
        if idx < current_idx:
            lines.append(f"✅ {i+1}. {r['name']}{date_info}")
        elif idx == current_idx:
            d = data["rank_deeds"]
            n = effective_deeds_needed(data)
            lines.append(f"▶️ {i+1}. {r['name']} [{d}/{n}]{date_info} ← ТЫ ЗДЕСЬ")
        else:
            lines.append(f"⬜ {i+1}. {r['name']}{date_info}")
    lines.append(f"\n📊 Всего дел: {data['total_deeds']}/174")
    await update.message.reply_text("\n".join(lines), reply_markup=main_keyboard())


# ── Главный таймер ────────────────────────────────────────────────────────────
async def main_timer(context: ContextTypes.DEFAULT_TYPE):
    if not is_bot_active():
        # PATCH-10: после финала ранги молчат, а привычки, дневник и копии идут дальше
        now = now_msk()
        await habits_tick(context.bot, OWNER_ID, now)
        if now.hour == WAKEUP_HOUR and now.minute == WAKEUP_MINUTE:
            hst = habits.load(); out = habits.morning_start(hst, now.date()); habits.save(hst)
            await send_out(context.bot, OWNER_ID, out)
        if now.hour == 23 and now.minute == 0:
            await send_night_card(context.bot, OWNER_ID, "🌙 Спокойной ночи.")
        return

    data = load_data()
    user_id = data.get("user_id") or OWNER_ID          # PATCH-10

    now = now_msk()
    h, m = now.hour, now.minute
    wd = now.weekday()

    # PATCH-10: разовое восстановление после сброса 16.10, копии, воскресный вопрос, события защиты
    _restored = restore_after_reset_20261016(data)
    if _restored:
        await context.bot.send_message(chat_id=user_id, text=_restored)
        data = load_data()
    await habits_tick(context.bot, user_id, now)
    data = load_data()                                  # PATCH-10: свежая копия после тика (копия в Telegram пишет дату)

    rank = get_rank_data(data["rank_index"])
    era = rank["era"]
    holiday = is_holiday_mode()

    # PATCH-11: в праздник голод заморожен — после праздника счёт с нуля, без бунта в первую ночь
    if holiday:
        _now = now_msk()
        if not data.get("holiday_week"):                 # неделя с праздником — без «племя недовольно»
            data["holiday_week"] = True
            save_data(data)
        try:
            _last = datetime.fromisoformat(data["last_deed_time"]) if data.get("last_deed_time") else None
            if _last is not None and _last.tzinfo is None:
                _last = TIMEZONE.localize(_last)
        except Exception:
            _last = None
        if _last is None or (_now - _last).total_seconds() > 1800:
            data["last_deed_time"] = _now.isoformat()
            save_data(data)

    # Сброс дня
    if data.get("current_date") != today_str():
        data["current_date"] = today_str()
        data["morning_done"] = False
        data["waiting_for_plans"] = False
        data["waiting_for_evening"] = False
        data["hunger_notified"] = False
        data["last_dopamine_hour"] = None
        data["goodnight_sent"] = False
        data["superhero_flag"] = False
        data["superhero_morning_flag"] = False
        data["waiting_for_keeper"] = False
        data["weekly_report_sent"] = False
        data["scene_sent"] = False                 # PATCH-8
        data["stones_line_sent"] = False           # PATCH-8
        stones.on_day_reset(data)                  # PATCH-8
        data["waiting_for_seed"] = False            # PATCH-9
        save_data(data)

    # Проверка перехода по дате
    await check_date_transitions(context.bot, user_id, data)
    data = load_data()
    rank = get_rank_data(data["rank_index"])
    era = rank["era"]

    # 05:30 — Утро
    if h == WAKEUP_HOUR and m == WAKEUP_MINUTE and not data.get("morning_done"):
        hst = load_habits_for_question()
        hst["waiting_sunday"] = False
        data["morning_done"] = True
        data["waiting_for_plans"] = not holiday
        save_data(data)
        if holiday:
            if is_habit_vacation():
                habits.pause_for_holiday(hst, today_msk())
                questions = [habits.teeth_question(hst, today_msk())]
            else:
                questions = habits.ask_next(hst, today_msk())
            habits.save(hst)
            holiday_text = rank.get("holiday_morning", "🌅 Праздник, {rank_name}. Отдыхай.").format(rank_name=rank["name"])
            if questions:
                questions[0]["text"] = holiday_text + "\n\n" + questions[0]["text"]
            else:
                questions = [{"text": holiday_text, "buttons": None}]
            await send_out(context.bot, user_id, questions)
        else:
            habits.save(hst)
            commandments = load_commandments()
            morning = ""
            if commandments:
                short_list = "\n".join(f"{c['id']}. {c['short']}" for c in commandments)
                morning = f"📜 ЗАПОВЕДИ ДНЯ:\n{short_list}\n\n"
            morning += f"🌅 Рассвет. {rank['name']}.\n{morning_plans_question(data['rank_index'])}"
            await context.bot.send_message(chat_id=user_id, text=morning)

    # 04:00 Пн–Пт — Супергерой
    if h == 4 and m == 0 and wd < 5 and not holiday:
        data["superhero_morning_flag"] = False
        save_data(data)
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                "🌑 Рассвет ещё не пришёл. Племя спит.\n"
                "У тебя 90 минут тишины — до побудки.\n"
                "Одно дело в темноте стоит трёх на свету.\n"
                "Это время Супергероя."
            )
        )

    # 09:00 Пн–Пт
    if h == 9 and m == 0 and wd < 5 and not holiday:   # PATCH-11: в праздник молчим
        if holiday:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"🎉 Праздничное утро. {rank['name']} отдыхает — но не теряет форму."
            )
        else:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"⚒️ Дневная смена. {rank['name']}.\n"
                    "Делай рабочие дела крепко и спокойно.\n"
                    "Если будет окно — один денежный шаг: цифры, идея, стратегия."
                )
            )

    # 18:00 Пн–Пт
    if h == 18 and m == 0 and wd < 5 and not holiday:   # PATCH-11
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                "🏕️ Очаг семьи уже горит.\n"
                "Возвращайся не только телом — и сердцем.\n"
                "Одно живое действие для близких."
            )
        )

    # PATCH-8 ── 13:00 — зарисовка эпохи (текст + картинка из пула ранга)
    if h == 13 and m == 0 and not data.get("scene_sent") and not holiday:
        data["scene_sent"] = True
        save_data(data)
        sc_text, sc_prompt = stones.scene(rank)
        if sc_text:
            img = await cached_image(gigachat, sc_prompt) if sc_prompt else None
            if img:
                await context.bot.send_photo(chat_id=user_id, photo=BytesIO(img), caption=sc_text)
            else:
                await context.bot.send_message(chat_id=user_id, text=sc_text)

    # PATCH-8 ── 23:00 — строка камней ранга (утро/день/вечер)
    if h == 23 and m == 0 and not data.get("stones_line_sent") and not holiday:
        data["stones_line_sent"] = True
        save_data(data)
        await context.bot.send_message(
            chat_id=user_id,
            text=stones.evening_line(
                data, rank, min(data["rank_deeds"], effective_deeds_needed(data)) if rank.get("grain") else data["rank_deeds"],
                effective_deeds_needed(data),
            )
        )

    # 21:00 — Вечерний чек
    # PATCH-10: вечерний вопрос «сдержал/сорвал» убран (ТЗ привычек, п. 3)

    # 21:30 Пн–Пт — Мультимиллионер
    if h == 21 and m == 30 and wd < 5 and not holiday:   # PATCH-11
        if data.get("superhero_morning_flag"):
            msg = (
                "🔥 Ночная мастерская открыта. Есть искра — выходит Мультимиллионер.\n"
                "Один денежный шаг: идея, таблица, план, контроль.\n"
                "Не строй империю за ночь. Положи один слиток в будущее."
            )
        else:
            msg = (
                "🦶 Утренний выход Супергероя пропущен.\n"
                "Сначала — знание, потом — золото.\n"
                "15 минут на главное дело. Сначала копьё, потом сундук."
            )
        await context.bot.send_message(chat_id=user_id, text=msg)

    # 08:00 Суббота — Супергерой
    if h == 8 and m == 0 and wd == 5 and not holiday:   # PATCH-11
        data["superhero_flag"] = True
        save_data(data)
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"📜 День большой охоты. {rank['name']}.\n"
                "Суббота — день Супергероя. Не обязательно тащить всего мамонта.\n"
                "Но нужен настоящий заход: текст, таблица, правка, источники.\n"
                "Сегодня добываешь не мясо — а будущее имя."
            )
        )

    # 09:00 Воскресенье
    if h == 9 and m == 0 and wd == 6 and not holiday:   # PATCH-11
        await context.bot.send_message(
            chat_id=user_id,
            text="💰 Утро Мультимиллионера. Один денежный шаг сегодня важнее десяти фантазий."
        )

    # 15:00 Воскресенье
    if h == 15 and m == 0 and wd == 6 and not holiday:   # PATCH-11
        await context.bot.send_message(
            chat_id=user_id,
            text="🌿 Воскресный очаг зовёт. После обеда главное — семья, тепло и присутствие."
        )

    # 23:00 — Спокойной ночи
    if h == 23 and m == 0 and not data.get("goodnight_sent"):
        data["goodnight_sent"] = True
        save_data(data)
        deeds = data["rank_deeds"]
        needed = effective_deeds_needed(data)
        remaining = max(0, needed - deeds) if rank["deeds_needed"] > 0 else 0
        if remaining > 0:
            night_msg = f"🌙 Спокойной ночи. {rank['name']}. До повышения: {remaining} {rank.get('words', {}).get('deeds_gen', 'дел')}."   # PATCH-11
        elif rank["deeds_needed"] == 0:
            night_msg = "🌙 Спокойной ночи, Созидатель."
        else:
            night_msg = f"🌙 Спокойной ночи. {rank['name']}. Запас дел создан — ждём дату перехода."

        if holiday:                                                    # PATCH-11: в праздник ночью — ничего
            return
        if await send_night_card(context.bot, user_id, night_msg):     # PATCH-10: карточка перед сном
            return
        img_prompt = rank.get("image_prompt")
        if rank.get("scenes"):                     # PATCH-8: ночная картинка из пула сцен ранга
            img_prompt = random.choice(rank["scenes"])[1]
        if img_prompt:
            img = await cached_image(gigachat, img_prompt + ", ночное небо, звёзды, тихо")
            if img:
                await context.bot.send_photo(
                    chat_id=user_id, photo=BytesIO(img), caption=night_msg
                )
                return
        await context.bot.send_message(chat_id=user_id, text=night_msg)

    # Пн 08:00 — Недельный отчёт
    if (wd == 0 and h == 8 and m == 0 and not data.get("weekly_report_sent")
            and (holiday or (data.get("holiday_week") and data.get("week_deeds", 0) == 0))):   # PATCH-11: неделя праздника — без отчёта
        data["weekly_report_sent"] = True
        data["holiday_week"] = False
        data["week_deeds"] = 0
        data["week_start"] = today_str()
        save_data(data)
    if wd == 0 and h == 8 and m == 0 and not data.get("weekly_report_sent"):
        data["weekly_report_sent"] = True
        data["holiday_week"] = False                    # PATCH-11
        week_deeds = data.get("week_deeds", 0)
        data["week_deeds"] = 0
        data["week_start"] = today_str()
        save_data(data)
        report_text = await generate_weekly_report_text(
            rank["name"], week_deeds, data["total_deeds"], era
        )
        if week_deeds == 0:
            header = "📉 НЕДЕЛЯ\n⚒️ Дел: 0. Племя недовольно."
        elif week_deeds < 5:
            header = f"📊 НЕДЕЛЯ\n⚒️ Дел: {week_deeds}. Слабая неделя."
        elif week_deeds < 10:
            header = f"📊 НЕДЕЛЯ\n⚒️ Дел: {week_deeds}. Рабочая неделя."
        else:
            header = f"📊 НЕДЕЛЯ\n⚒️ Дел: {week_deeds}. Сильная неделя."

        await context.bot.send_message(
            chat_id=user_id,
            text=f"{header}\n\n{report_text}\n\n📈 Путь: {data['total_deeds']}/174"
        )

        if week_deeds >= 7:
            img_prompt = rank.get("image_prompt")
            if img_prompt:
                img = await cached_image(gigachat, 
                    img_prompt + ", итог недели, семь дел, стойкость"
                )
                if img:
                    await context.bot.send_photo(
                        chat_id=user_id, photo=BytesIO(img),
                        caption=f"🏆 {week_deeds} дел за неделю."
                    )

    # Дофамин-пуши в фиксированные часы
    if m == 55 and h in DOPAMINE_HOURS and not holiday:   # PATCH-11
        if data.get("last_dopamine_hour") != h:
            data["last_dopamine_hour"] = h
            save_data(data)

            with_commandment = h in DOPAMINE_CMD_HOURS
            reward = get_dopamine_reward(
                era=era,
                rank_index=data["rank_index"],
                hour=h
            )

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("⚡ Выполнил (+0.25ч)", callback_data="micro_done")]
            ])

            msg = reward
            if with_commandment:
                commandments = load_commandments()
                if commandments:
                    cmd = random.choice(commandments)
                    msg += f"\n\n📜 {cmd['id']}. {cmd['short']} — {cmd['full']}"

            await context.bot.send_message(chat_id=user_id, text=msg, reply_markup=keyboard)

    # Голод / бунт
    data = load_data()
    if not holiday and not sower.is_sick(data, today_str()):
        mode = get_hunger_mode(data)
        if mode == "riot" and m in [0, 30]:
            hours = get_hunger_hours(data)
            msg = get_rank_hunger_text(data, "riot")
            await context.bot.send_message(chat_id=user_id, text=msg)
        elif mode == "bad" and not data.get("hunger_notified"):
            data["hunger_notified"] = True
            save_data(data)
            msg = get_rank_hunger_text(data, "warning")
            await context.bot.send_message(chat_id=user_id, text=msg)

    # 31 декабря — победа
    if is_victory_day() and h == 10 and m == 0 and not data.get("victory_shown"):
        data["victory_shown"] = True
        save_data(data)
        rank12 = get_rank_data(11)
        vtexts = rank12.get("victory_texts", [])
        msg1 = vtexts[0] if vtexts else "🗿 31 ДЕКАБРЯ. ПУТЬ ЗАВЕРШЁН."
        msg2 = (vtexts[1] if len(vtexts) > 1 else "") + f"\n\n⚒️ Всего дел за путь: {data['total_deeds']}"   # PATCH-10
        await context.bot.send_message(chat_id=user_id, text=msg1)
        await context.bot.send_message(chat_id=user_id, text=msg2)
        final_prompt = rank12.get("image_prompt")
        if final_prompt:
            img = await cached_image(gigachat, final_prompt)
            if img:
                await context.bot.send_photo(
                    chat_id=user_id, photo=BytesIO(img),
                    caption="🗿 Созидатель места. Конец пути."
                )

    # PATCH-10: «ранний финал» при входе в ранг 12 убран — финал только 14.01.2027


async def handle_micro_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = load_data()
    if data.get("last_deed_time"):
        last = datetime.fromisoformat(data["last_deed_time"])
        if last.tzinfo is None:
            last = TIMEZONE.localize(last)
        data["last_deed_time"] = (last + timedelta(hours=0.25)).isoformat()
    else:
        data["last_deed_time"] = now_msk().isoformat()

    data["hunger_notified"] = False
    save_data(data)

    phrases = [
        "⚡ Микро-награда выполнена. +0.25ч к сытости.",
        "⚡ Действие засчитано. Голод отодвинут на 15 минут.",
        "⚡ Мелочь, но в Натуфе мелочи спасают. +0.25ч.",
        "⚡ Отвар выпит / рубаха сменена. +0.25ч сытости."
    ]
    await query.edit_message_reply_markup(reply_markup=None)
    await context.bot.send_message(chat_id=query.message.chat_id, text=random.choice(phrases))


# ═══ PATCH-10: привычки, копилка идей, защита данных, ролики по file_id ═══════
async def send_out(bot, chat_id, items):
    for it in items or []:
        markup = None
        if it.get("buttons"):
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(l, callback_data=d) for l, d in it["buttons"]]])
        await bot.send_message(chat_id=chat_id, text=it["text"], reply_markup=markup)


def load_habits_for_question() -> dict:
    hst = habits.load()
    if is_habit_vacation():
        return hst
    old_prompt = hst.get("teeth_for")
    changed = old_prompt is not None
    hst["teeth_for"] = None
    last_for = hst.get("last_for")
    habit = habits.current(hst)
    if last_for and habit:
        last = date.fromisoformat(last_for)
        yesterday = (last - timedelta(days=1)).isoformat()
        had_old_question = old_prompt == yesterday or yesterday in hst.get("holiday_teeth", {})
        if had_old_question:
            for period in RANK_SCHEDULE[grain.RANK_INDEX:]:
                start = date.fromisoformat(period["start"])
                active = date.fromisoformat(period["active_from"])
                if start <= last < active:
                    real_dates = [
                        rec["for"] for rec in hst["log"]
                        if rec["habit"] == habit["key"] and len(rec["for"]) == 10
                        and start.isoformat() <= rec["for"] <= last_for
                    ]
                    corrected = max(real_dates, default=(start - timedelta(days=1)).isoformat())
                    if corrected != last_for:
                        hst["last_for"] = corrected
                        changed = True
                    break
    if changed:
        habits.save(hst)
    return hst


def habits_text(text: str, allow_diary: bool = True):
    hst = load_habits_for_question()
    today = today_msk()
    out = habits.teeth_text(hst, text) if is_habit_vacation() else None
    if out is None:
        value = habits.text_as_answer(hst, text)
        if value is not None:
            out = habits.answer(hst, value, hst["asking_for"], today)
        elif allow_diary:
            out = habits.morning_text(hst, text, today, ask=not is_habit_vacation())
            if out is None:
                out = habits.sunday_text(hst, text)
    if out is not None:
        habits.save(hst)
    return out


async def habits_tick(bot, user_id, now):
    """Каждую минуту: копии на сервере, воскресный вопрос, копия в Telegram, события защиты."""
    today = now.date()
    try:
        for p in (DATA_DIR / "path_data.json", habits.HABITS_FILE):
            safe_store.daily_backup(p, today)
        hst = habits.load()
        if habits.sunday_due(hst, now) and not is_holiday_mode():   # PATCH-11
            out = habits.sunday_message(hst, today)
            habits.save(hst)
            await send_out(bot, user_id, out)
        if now.hour == 23 and now.minute == 10:
            data = load_data()
            last = data.get("tg_backup_date")
            if not last or (today - date.fromisoformat(last)).days >= TG_BACKUP_EVERY_DAYS:
                sent = await send_backup(bot, user_id, silent=True)
                if len(sent) == 2:
                    data = load_data()
                    data["tg_backup_date"] = today.isoformat()
                    save_data(data)
        if now.hour == 12 and now.minute == 0:
            free = safe_store.disk_free_mb(DATA_DIR)
            if 0 <= free < 100:
                await bot.send_message(chat_id=user_id,
                                       text=f"⚠️ На сервере осталось {free} МБ. Если место кончится, файлы не запишутся.")
    except Exception as e:
        logger.error(f"habits_tick: {e}")
    for ev in safe_store.pop_events():
        try:
            await bot.send_message(chat_id=user_id, text=ev)
        except Exception as e:
            logger.error(f"event send: {e}")


async def send_backup(bot, chat_id, silent=True) -> list[str]:
    stamp = today_msk()
    sent = []
    for name, raw in safe_store.bundle([DATA_DIR / "path_data.json", habits.HABITS_FILE]):
        bio = BytesIO(raw)
        fname = f"{Path(name).stem}_{stamp.isoformat()}.json"
        try:
            await bot.send_document(
                chat_id=chat_id, document=bio, filename=fname, disable_notification=silent,
                caption=f"💾 Копия на {stamp.strftime('%d.%m')}. Если прогресс пропадёт — перешли этот файл боту.")
        except TelegramError as exc:
            logger.warning("Backup delivery failed for %s: %s", name, type(exc).__name__)
        else:
            sent.append(name)
    return sent


NIGHT_CARD_FILES = [Path("/app/media/night_card.jpg"), Path("/app/data/media/night_card.jpg")]

async def send_night_card(bot, chat_id, caption, silent: bool = False) -> bool:
    """PATCH-10: карточка «Мой день окончен…» в 23:00 (решение 16.10). Берётся по file_id —
    его бот запоминает, когда картинку прислали ему с подписью «сон». Нет карточки — False."""
    data = load_data()
    fid = data.get("night_card_file_id")
    try:
        if fid:
            if data.get("night_card_kind") == "document":
                await bot.send_document(chat_id=chat_id, document=fid, caption=caption, disable_notification=silent)
            else:
                await bot.send_photo(chat_id=chat_id, photo=fid, caption=caption, disable_notification=silent)
            return True
        for p in NIGHT_CARD_FILES:
            if p.exists():
                with open(p, "rb") as f:
                    m = await bot.send_photo(chat_id=chat_id, photo=f, caption=caption, disable_notification=silent)
                if m and getattr(m, "photo", None):
                    data["night_card_file_id"] = m.photo[-1].file_id
                    save_data(data)
                return True
    except Exception as e:
        logger.error(f"night card: {e}")
    return False


RESTORE_FLAG = "restored_20261016"

def restore_after_reset_20261016(data: dict):
    """Разово: вернуть прогресс на 15.10 поверх сброса 16.10 (долг 126 = 6×17 + 2×12 за пустой файл).
    Было на 14–15.10 (скрины): Сеятель 5/12, всего 102, долг 29, вехи 6, борозды ранга 44 (8/16/20)."""
    if data.get(RESTORE_FLAG):
        return None
    if not (data.get("rank_index") == 8 and data.get("penalty_pool", 0) >= 126 and data.get("total_deeds", 0) < 102):
        data[RESTORE_FLAG] = "skip"
        save_data(data)
        return None
    stones.ensure_keys(data)
    sower.ensure_keys(data)
    data["rank_deeds"] += 5
    data["total_deeds"] += 102
    data["penalty_pool"] -= 97
    data["milestones_shown"] = sorted(set(data.get("milestones_shown", [])) | {17, 34, 51, 68, 85, 102})
    data["stones_total"] += 44
    data["stones_rank"] += 44
    for k, v in (("morning", 8), ("day", 16), ("evening", 20)):
        data["stones_slots"][k] = data["stones_slots"].get(k, 0) + v
    data["granary_fields"] += 5
    data["waiting_for_keeper"] = False
    data[RESTORE_FLAG] = today_str()
    save_data(data)
    return (f"♻️ Прогресс восстановлен после сброса 16.10:\n"
            f"Сеятель {data['rank_deeds']}/12 · всего {data['total_deeds']}/174 · долг {data['penalty_pool']}\n"
            f"Борозд за ранг: {data['stones_rank']} · житница {sower.fmt(data['granary'])} ₽\n"
            f"Тексты семян 14–15.10 вернуть нечем — копий тогда не было. Теперь копии есть.")


async def handle_habit_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parsed = habits.parse_callback(query.data)
    if not parsed:
        return
    value, for_iso = parsed
    hst = habits.load()
    out = habits.answer(hst, value, for_iso, today_msk())
    habits.save(hst)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    await send_out(context.bot, query.message.chat_id, out)


async def handle_teeth_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):   # PATCH-11
    query = update.callback_query
    await query.answer()
    parsed = habits.parse_teeth_callback(query.data)
    if not parsed:
        return
    hst = load_habits_for_question()
    if is_habit_vacation():
        out = habits.teeth_answer(hst, parsed[0], parsed[1])
        habits.save(hst)
    else:
        out = [{"text": "Отпускной вопрос закрыт. /habit — вопрос о текущей привычке."}]
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    await send_out(context.bot, query.message.chat_id, out)


async def cmd_habit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/habit — задать вопрос о привычке сейчас; /habit N — выставить счёт (разово, при запуске)."""
    hst = load_habits_for_question()
    today = today_msk()
    if context.args and context.args[0].isdigit():
        msg = habits.set_count(hst, int(context.args[0]), today)
        habits.save(hst)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return
    out = habits.ask_next(hst, today)
    habits.save(hst)
    if not out:
        out = [{"text": habits.status_line(hst, today) + "\n" + habits.quiet_line(hst, today), "buttons": None}]
    await send_out(context.bot, update.effective_chat.id, out)


async def cmd_habits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(habits.plan_text(habits.load(), today_msk()), reply_markup=main_keyboard())


async def cmd_idea_archive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Новые идеи — в «Бортовой журнал». Старые записи сохранились в habits_data из /backup."
    )


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        sent = await send_backup(context.bot, update.effective_chat.id, silent=False)
    except OSError as exc:
        logger.warning("Backup read failed: %s", type(exc).__name__)
        sent = []
    missing = [name for name in ("path_data.json", "habits_data.json") if name not in sent]
    if missing:
        await update.message.reply_text(f"⚠️ Не удалось отправить копии: {', '.join(missing)}.")


async def cmd_stash(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID or update.effective_chat.type != "private":
        return
    data = load_data()
    await update.message.reply_text(grain.stash_text(data), reply_markup=main_keyboard())


async def cmd_keys(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID or update.effective_chat.type != "private":
        return
    rooms = get_rank_data(grain.RANK_INDEX)["grain"]["rooms"]
    await update.message.reply_text(grain.keys_text(load_data(), rooms), reply_markup=main_keyboard())


async def cmd_open_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Отмечай открытия запасов в HTML. {grain.IMPORT_HINT}")


async def import_grain_progress(update: Update, context: ContextTypes.DEFAULT_TYPE, raw: bytes):
    msg = update.message
    data = load_data()
    if data["rank_index"] != grain.RANK_INDEX or get_current_schedule_idx() != grain.RANK_INDEX:
        await msg.reply_text("Выгрузку можно загрузить во время XI ранга, до перехода в «Созидателя места».")
        return

    rank = get_rank_data(grain.RANK_INDEX)
    try:
        snapshot = grain.parse_snapshot(raw, rank)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return

    old = data.get("grain_progress", {})
    if old and snapshot["saved"] <= old["saved"]:
        await msg.reply_text("Этот JSON уже загружен или сохранён раньше последней выгрузки. Для серий — /video retry.")
        return

    old_steps = grain.steps(data)
    try:
        completed = grain.merge_snapshot(data, snapshot)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return
    delta = completed - data["rank_deeds"]
    old_total = data["total_deeds"]
    data["total_deeds"] = max(0, old_total + delta)
    data["rank_deeds"] = completed
    data["week_deeds"] = max(0, data.get("week_deeds", 0) + delta)
    data["penalty_pool"] = grain.debt(completed, rank)
    added_deeds = max(0, delta)
    added_steps = max(0, grain.steps(data) - old_steps - grain.STEPS_PER_DEED * added_deeds)
    hours = 12 * added_deeds + 4 * added_steps
    if hours:
        last = datetime.fromisoformat(data.get("last_deed_time") or now_msk().isoformat())
        if last.tzinfo is None:
            last = TIMEZONE.localize(last)
        data["last_deed_time"] = (last + timedelta(hours=hours)).isoformat()
        data["hunger_notified"] = False

    shown = data.get("milestones_shown", [])
    milestones = [n for n in MILESTONES if old_total < n <= data["total_deeds"] and n not in shown]
    data["milestones_shown"] = shown + milestones

    # При снятии отметки только этот импорт вправе уменьшить общий счёт на разницу XI ранга.
    guard_keys = ("rank_index",) if delta < 0 else ("total_deeds", "rank_index")
    if not safe_store.guarded_save(DATA_DIR / "path_data.json", data, guard_keys=guard_keys):
        await msg.reply_text("Выгрузка не сохранилась. Проверь /status и пришли файл ещё раз.")
        return

    await msg.reply_text(
        f"🌾 Загружено из HTML: {snapshot['steps']} шагов · {snapshot['completed']} дел.\n"
        f"В боте: {grain.steps(data)}/150 шагов · {completed}/30 дел.\n"
        f"Норма: {min(completed, rank['deeds_needed'])}/{rank['deeds_needed']} · долг: {data['penalty_pool']}.\n"
        f"{grain.summary(data)}",
        reply_markup=main_keyboard(),
    )
    await send_grain_videos(update, context)
    for milestone in milestones:
        await msg.reply_text(MILESTONES[milestone])


async def send_grain_videos(update: Update, context: ContextTypes.DEFAULT_TYPE, retry=False):
    data = load_data()
    rank_index = grain.RANK_INDEX
    rank = get_rank_data(rank_index)
    completed = data["rank_deeds"] if data["rank_index"] == rank_index else data.get("grain_final_deeds", 0)
    sower.ensure_keys(data)
    series = sower.due_videos(
        {**data, "rank_deeds": completed, "video_idx": data["video_idx"].copy()},
        rank, rank_index, max_at_once=len(rank["videos"]), catch_up=True,
    )
    if retry and not series:
        await update.message.reply_text("🎬 Нет открытых серий XI ранга, ожидающих отправки.")
    for path, caption, index in series:
        if not await sower.send_video(context.bot, update.effective_chat.id, data, path, caption):
            await update.message.reply_text(
                f"🎬 Серия {path.name} не отправилась. Проверь /video и повтори через /video retry."
            )
            return
        latest = load_data()
        sower.ensure_keys(latest)
        rank_key = str(rank_index)
        latest["video_idx"][rank_key] = index + 1
        if path.name in data["video_file_ids"]:
            latest["video_file_ids"][path.name] = data["video_file_ids"][path.name]
            latest.setdefault("video_kinds", {})[path.name] = data.get("video_kinds", {}).get(path.name, "video")
        if not save_data(latest):
            await update.message.reply_text("⚠️ Ролик отправлен, но статус серии не сохранился.")
            return


async def cmd_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Какие ролики нужны рангу и какие бот уже знает."""
    data = load_data()
    action = (context.args or [""])[0].lower()
    if action in ("retry", "test"):
        if update.effective_user.id != OWNER_ID or update.effective_chat.type != "private":
            return
        if action == "retry":
            await send_grain_videos(update, context, retry=True)
        else:
            path = sower.find_media(get_rank_data(grain.RANK_INDEX)["videos"][0][0])
            if not await sower.send_video(context.bot, update.effective_chat.id, data, path, "🎬 Проверка видео XI ранга"):
                await update.message.reply_text(f"🎬 {path.name} не отправился. Проверь /video и журнал BotHost.")
        return
    sower.ensure_keys(data)
    lines = []
    for idx in range(min(data["rank_index"], grain.RANK_INDEX), 12):
        r = get_rank_data(idx)
        if not r.get("videos"):
            continue
        lines.append(f"🎬 «{r['name']}» — серия на каждом {r.get('video_every', 2)}-м деле:")
        for fname, cap in r["videos"]:
            p = sower.find_media(fname)
            size = f" ({p.stat().st_size / 1048576:.0f} МБ)" if p.exists() else ""
            if fname in data["video_file_ids"]:
                mark = "✅"
            elif p.exists() and p.stat().st_size > 50 * 1048576:
                mark = "⚠️"
            elif p.exists():
                mark = "📁"
            else:
                mark = "❌"
            lines.append(f"{mark} {fname}{size} — {cap}")
        lines.append("")
    if not lines:
        lines = ["🎬 В оставшихся рангах роликов не задано."]
    lines.append("✅ есть сохранённый Telegram ID · 📁 файл найден · ⚠️ файл больше 50 МБ · ❌ файла нет.\n"
                 "Храни ролики в media/ репозитория или /app/data/media на BotHost. "
                 "Для пропущенной серии XI ранга — /video retry.")
    await update.message.reply_text("\n".join(lines), reply_markup=main_keyboard())


async def handle_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Видео с подписью → ролик сериала по file_id. Файл .json → восстановление прогресса из копии."""
    msg = update.message
    if update.effective_user and update.effective_user.id != OWNER_ID:
        return
    cap = (msg.caption or "").strip()
    is_img_doc = bool(msg.document and (msg.document.mime_type or "").startswith("image/"))
    if msg.photo or is_img_doc:                                         # PATCH-10: карточка перед сном
        if not cap.lower().startswith("сон"):
            return
        data = load_data()
        if msg.photo:
            data["night_card_file_id"] = msg.photo[-1].file_id
            data["night_card_kind"] = "photo"
        else:
            data["night_card_file_id"] = msg.document.file_id
            data["night_card_kind"] = "document"
        save_data(data)
        await msg.reply_text("🌙 Запомнил. Буду присылать эту картинку каждый вечер в 23:00, перед сном.",
                             reply_markup=main_keyboard())
        return
    if msg.video or (msg.document and (msg.document.mime_type or "").startswith("video/")):
        if not cap:
            await msg.reply_text("🎬 Нужна подпись — имя ролика, например r09_4. Пришли ещё раз с подписью.")
            return
        name = cap.split()[0]
        if not name.lower().endswith(".mp4"):
            name += ".mp4"
        data = load_data()
        sower.ensure_keys(data)
        if msg.video:
            data["video_file_ids"][name] = msg.video.file_id
            data.setdefault("video_kinds", {})[name] = "video"
        else:
            data["video_file_ids"][name] = msg.document.file_id
            data.setdefault("video_kinds", {})[name] = "document"
        save_data(data)
        await msg.reply_text(f"🎬 Запомнил {name}. Придёт на своём деле. Проверить: /video",
                             reply_markup=main_keyboard())
        return
    doc = msg.document
    if doc and (doc.file_name or "").lower().endswith(".json"):
        f = await doc.get_file()
        raw = bytes(await f.download_as_bytearray())
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeError, ValueError):
            payload = None
        is_grain_export = isinstance(payload, dict) and payload.get("plan") == grain.PLAN
        if is_grain_export or doc.file_name.lower().startswith("derzhatel-zerna-"):
            if update.effective_chat.type == "private":
                await import_grain_progress(update, context, raw)
            return
        allowed = {"path_data.json": DATA_DIR / "path_data.json", "habits_data.json": habits.HABITS_FILE}
        try:
            target, d = safe_store.parse_restore(doc.file_name, raw, allowed)
        except ValueError as e:
            await msg.reply_text(f"Не восстановил: {e}")
            return
        if target.exists():
            shutil.copy2(target, target.with_name(f"{target.stem}.before-restore-{now_msk():%Y%m%d-%H%M%S}.json"))
        safe_store.guarded_save(target, d, force=True)
        if target.name == "path_data.json":
            d2 = load_data()
            txt = (f"♻️ Прогресс восстановлен из {doc.file_name}:\n"
                   f"ранг {d2['rank_index'] + 1}, {d2['rank_deeds']} дел за ранг, всего {d2['total_deeds']}/174, "
                   f"долг {d2.get('penalty_pool', 0)}.")
        else:
            txt = f"♻️ Привычки восстановлены из {doc.file_name}. {habits.status_line(habits.load(), today_msk())}"
        await msg.reply_text(txt, reply_markup=main_keyboard())


# ── Обработка текста и кнопок ─────────────────────────────────────────────────
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    text_lower = text.lower().strip()
    data = load_data()
    if not data.get("user_id"):
        data["user_id"] = update.effective_user.id
        save_data(data)

    # Обработка кнопок клавиатуры
    if (text in ("🧱 Камень", "🌱 Борозда", "🔥 Обряд", "🌾 Шаг", "🌾 Зарубка")
            or text_lower in ("зарубка", "шаг", "шаг сделан")):
        await cmd_step(update, context)
        return
    elif text in ("💡 Идея", "🗂 Копилка") or text_lower in ("копилка", "идеи", "копилка идей"):
        await cmd_idea_archive(update, context)
        return
    elif text == "📥 Прогресс из HTML":
        await update.message.reply_text(grain.IMPORT_HINT, reply_markup=main_keyboard())
        return
    elif text == "🎬 Видео":
        context.args = []
        await cmd_video(update, context)
        return
    elif text == "🏺 Запасы":
        await cmd_stash(update, context)
        return
    elif text == "🔑 Ключи":
        await cmd_keys(update, context)
        return
    elif text == "🪙 Сеанс":                      # PATCH-11
        await cmd_session(update, context)
        return
    elif text == "🌱 Семя":                       # PATCH-9
        context.args = []
        await cmd_seed(update, context)
        return
    elif text == "🌾 Житница":                    # PATCH-9
        context.args = []
        await cmd_granary(update, context)
        return
    elif text == "🤒 Заболел":                    # PATCH-9
        await cmd_sick(update, context)
        return
    elif text == "🎵 Гимн":                      # PATCH-8
        await cmd_hymn(update, context)
        return
    elif text == "⚒️ Сделано" or text_lower in ("сделано", "сделал дело", "дело сделано"):
        await cmd_done(update, context)
        return
    elif text == "🤔 Пытался":
        await cmd_tried(update, context)
        return
    elif text == "❌ Неудача":
        await cmd_penalty(update, context)
        return
    elif text == "📊 Статус":
        await cmd_status(update, context)
        return
    elif text == "🎖 Ранг":
        await cmd_rank(update, context)
        return
    elif text == "🗺 Путь":
        await cmd_path(update, context)
        return
    elif text == "🧊 Шаман":
        await cmd_shaman(update, context)
        return
    elif text == "🎁 Награда":
        await cmd_reward(update, context)
        return
    elif text == "📜 Расписание":
        await cmd_schedule(update, context)
        return
    elif text == "🔮 Мудрость":
        await cmd_wisdom(update, context)
        return
    elif text == "📊 Баланс":
        await cmd_balance(update, context)
        return
    elif text == "📋 Меню":
        await cmd_menu(update, context)
        return

    # PATCH-9: ждём текст семени после кнопки «🌱 Семя»
    if data.get("waiting_for_seed"):
        msg = sower.add_seed(data, text, today_str())
        save_data(data)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return

    # Ответ на явно заданный вопрос о привычке имеет приоритет над вопросом о планах.
    out = habits_text(text, allow_diary=not data.get("waiting_for_plans"))
    if out is not None:
        await send_out(context.bot, update.effective_chat.id, out)
        return

    if data.get("waiting_for_plans"):
        answer = text_lower.split(maxsplit=1)[0].strip(".,!?") if text_lower else ""
        if answer in ("есть", "да", "yes", "готово"):
            data["waiting_for_plans"] = False
            data["superhero_morning_flag"] = True
            save_data(data)
            rank = get_rank_data(data["rank_index"])
            await update.message.reply_text(
                f"✅ Отлично, {rank['name']}! План есть — племя будет сыто.",
                reply_markup=main_keyboard()
            )
            # Рассветная картинка через GigaChat
            rank_img = rank.get("image_prompt", "")
            if rank.get("scenes"):                 # PATCH-8: рассветная картинка из пула сцен ранга
                rank_img = random.choice(rank["scenes"])[1]
            if rank_img:
                sunrise_prompt = rank_img.replace("ночь", "рассвет").replace("ночное", "рассветное")
            else:
                sunrise_prompt = f"Рассвет у стоянки первобытного человека, {rank['name']}, начало нового дня, оптимизм, реализм"
            img = await cached_image(gigachat, sunrise_prompt + ", золотой свет, новый день")
            if img:
                await update.message.reply_photo(
                    photo=BytesIO(img), caption="🌅 Рассвет. День начат.",
                    reply_markup=main_keyboard()
                )
            else:
                await update.message.reply_text("🌅 Рассвет. Начинай.", reply_markup=main_keyboard())
        elif answer in ("нет", "no", "не", "нету"):
            data["waiting_for_plans"] = False
            save_data(data)
            await update.message.reply_text(
                "📝 Добавь хотя бы 4 дела в «Срочное»." if data["rank_index"] >= grain.RANK_INDEX
                else "📝 Запиши 4 дела прямо сейчас.",
                reply_markup=main_keyboard()
            )
        else:
            await update.message.reply_text(morning_plans_question(data["rank_index"]))
            return
        hst = habits.load()                                     # PATCH-10: дальше — дневник и привычка
        out = habits.morning_start(hst, today_msk())
        habits.save(hst)
        await send_out(context.bot, update.effective_chat.id, out)
        return

    # Свободный текст
    has_done = any(w in text_lower for w in ["сделал", "готово", "сделала", "done"])
    has_not_done = any(n in text_lower for n in ["не сделал", "не готово", "не сделала", "не done", "not done"])

    has_tried = any(w in text_lower for w in ["попробовал", "старался", "tried", "пыт"])
    has_not_tried = any(n in text_lower for n in ["не попробовал", "не старался", "not tried", "не пыт"])

    has_penalty = "неудач" in text_lower or "плохо" in text_lower or "провал" in text_lower
    has_not_penalty = any(n in text_lower for n in ["не плохо", "не провал", "не неудач"])

    if "сеанс" in text_lower or "монетк" in text_lower:                       # PATCH-11
        await cmd_session(update, context)
    elif any(w in text_lower for w in ["камень", "шаг", "step", "борозд", "обряд", "зарубк"]):     # PATCH-8 / PATCH-9 / PATCH-11
        await cmd_step(update, context)
    elif any(w in text_lower for w in ["заболел", "болею", "больничн"]):     # PATCH-9
        await cmd_sick(update, context)
    elif text_lower.startswith("семя") or text_lower.startswith("семечко"):  # PATCH-9
        context.args = text.split(maxsplit=1)[1:]
        await cmd_seed(update, context)
    elif any(w in text_lower for w in ["житниц", "сумка"]):                 # PATCH-9
        context.args = []
        await (cmd_bag if "сумка" in text_lower else cmd_granary)(update, context)
    elif any(w in text_lower for w in ["гимн", "песн", "стрел"]):    # PATCH-8
        await cmd_hymn(update, context)
    elif has_done and not has_not_done:
        await cmd_done(update, context)
    elif has_tried and not has_not_tried:
        await cmd_tried(update, context)
    elif has_penalty and not has_not_penalty:
        await cmd_penalty(update, context)
    elif any(w in text_lower for w in ["статус", "status"]):
        await cmd_status(update, context)


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not BOT_TOKEN:
        logger.error("No BOT_TOKEN!")
        return

    preload_ranks()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("done",    cmd_done))
    app.add_handler(CommandHandler("step",    cmd_step))    # PATCH-8
    app.add_handler(CommandHandler("hymn",    cmd_hymn))    # PATCH-8
    app.add_handler(CommandHandler("session", cmd_session)) # PATCH-11
    app.add_handler(CommandHandler("seed",    cmd_seed))    # PATCH-9
    app.add_handler(CommandHandler("bag",     cmd_bag))     # PATCH-9
    app.add_handler(CommandHandler("granary", cmd_granary)) # PATCH-9
    app.add_handler(CommandHandler("sick",    cmd_sick))    # PATCH-9
    app.add_handler(CommandHandler("tried",   cmd_tried))
    app.add_handler(CommandHandler("penalty", cmd_penalty))
    app.add_handler(CommandHandler("penalty20", cmd_penalty20))
    app.add_handler(CommandHandler("reward",   cmd_reward))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("paydebt", cmd_paydebt))
    app.add_handler(CommandHandler("carry",   cmd_carry))
    app.add_handler(CommandHandler("status",  cmd_status))
    app.add_handler(CommandHandler("rank",    cmd_rank))
    app.add_handler(CommandHandler("path",    cmd_path))
    app.add_handler(CommandHandler("shaman",  cmd_shaman))
    app.add_handler(CommandHandler("menu",    cmd_menu))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("wisdom",  cmd_wisdom))
    app.add_handler(CallbackQueryHandler(handle_micro_done, pattern="^micro_done$"))
    app.add_handler(CallbackQueryHandler(handle_habit_cb, pattern=r"^hab\|"))          # PATCH-10
    app.add_handler(CallbackQueryHandler(handle_teeth_cb, pattern=r"^tth\|"))          # PATCH-11
    app.add_handler(CommandHandler("habit",   cmd_habit))                               # PATCH-10
    app.add_handler(CommandHandler("habits",  cmd_habits))                              # PATCH-10
    app.add_handler(CommandHandler(["idea", "ideas"], cmd_idea_archive))
    app.add_handler(CommandHandler("backup",  cmd_backup))                              # PATCH-10
    app.add_handler(CommandHandler("video",   cmd_video))                               # PATCH-10
    app.add_handler(CommandHandler("stash", cmd_stash))
    app.add_handler(CommandHandler("keys", cmd_keys))
    app.add_handler(CommandHandler("open", cmd_open_stock))
    app.add_handler(MessageHandler(filters.VIDEO | filters.PHOTO | filters.Document.ALL, handle_upload))  # PATCH-10
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.job_queue.run_repeating(main_timer, interval=60, first=10)

    logger.info("Путь через эпохи v3.0 + PATCH-12 запущен")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
