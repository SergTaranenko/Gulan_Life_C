"""Расчёт прогресса по выгрузке «Держателя зерна» версии 3."""

import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from random import randrange

PLAN = "Держатель зерна"
RANK_INDEX = 10
STEPS_PER_DEED = 5
INITIAL_DEBT = 23
IMPORT_HINT = "Если ведёшь отметки в HTML, нажми «Сохранить JSON» и пришли файл сюда."
STEP_ID = re.compile(r"([1-9][0-9]?)\.([1-5])")


def deed_limit(rank: dict) -> int:
    return rank["deeds_needed"] + rank["grain"]["reserve_deeds"]


def debt(completed: int, rank: dict) -> int:
    over_norm = min(max(0, completed - rank["deeds_needed"]), rank["grain"]["reserve_deeds"])
    return INITIAL_DEBT - over_norm


def parse_snapshot(raw: bytes, rank: dict) -> dict:
    try:
        source = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Не удалось прочитать JSON.") from exc
    if not isinstance(source, dict) or source.get("plan") != PLAN or source.get("version") != 3:
        raise ValueError("Нужна выгрузка «Держателя зерна» версии 3.")

    try:
        saved = datetime.fromisoformat(source["saved"])
        if saved.tzinfo is None:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("В выгрузке нет корректной даты сохранения.") from exc

    active = source.get("active")
    if not isinstance(active, list) or any(type(n) is not int or not 1 <= n <= 38 for n in active):
        raise ValueError("Повреждён список активных дел.")
    active_ids = set(active)
    if len(active_ids) != len(active) or len(active_ids) != deed_limit(rank) or not set(range(1, 13)) <= active_ids:
        raise ValueError("Выгрузка должна содержать 30 активных дел, включая 12 основных.")

    done = source.get("done")
    if not isinstance(done, list):
        raise ValueError("Повреждён список отметок.")
    checked = set()
    for step in done:
        match = STEP_ID.fullmatch(step) if isinstance(step, str) else None
        if not match:
            raise ValueError("Неверный номер выполненного шага.")
        task = int(match[1])
        if task in active_ids:
            checked.add((task, int(match[2])))
        elif task != 38:
            raise ValueError("В выгрузке отмечен шаг неактивного дела.")

    counts = Counter(task for task, _ in checked)
    completed = [task for task, steps in counts.items() if steps == STEPS_PER_DEED]
    room_count = len(rank["grain"]["rooms"])
    awards = source.get("awards")
    if not isinstance(awards, dict):
        raise ValueError("Повреждён список ключей.")
    keys = Counter()
    for task in completed:
        room = awards.get(str(task))
        if room is None:
            continue
        if type(room) is not int or not 0 <= room < room_count:
            raise ValueError("Некорректный ключ от комнаты.")
        keys[str(room)] += 1

    openings = source.get("openings")
    if not isinstance(openings, list):
        raise ValueError("Повреждён список открытий.")
    for item in openings:
        try:
            date.fromisoformat(item["date"])
            if not isinstance(item["text"], str):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Повреждена запись об открытии запаса.") from exc

    return {
        "saved": saved.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "steps": len(checked),
        "completed": len(completed),
        "rewards": {"earned": len(checked) + len(completed), "keys": dict(keys), "openings": openings},
    }


def state(data: dict) -> dict:
    return data.get("grain_rewards", {"earned": 0, "keys": {}, "openings": []})


def steps(data: dict) -> int:
    return max(
        data.get("grain_progress", {}).get("steps", 0),
        data.get("grain_live_steps", 0),
        data["rank_deeds"] * STEPS_PER_DEED,
    )


def record_step(data: dict):
    data["grain_live_steps"] = steps(data) + 1
    rewards = data.setdefault("grain_rewards", state(data))
    rewards["earned"] = data["grain_live_steps"] + data["rank_deeds"]


def record_deed(data: dict, rank: dict) -> str:
    completed = data["rank_deeds"] + 1
    slots = data.get("stones_in_deed", 0)
    limit = deed_limit(rank) * STEPS_PER_DEED
    live_steps = min(limit, max(completed * STEPS_PER_DEED, steps(data) + max(0, STEPS_PER_DEED - slots)))
    rewards = data.setdefault("grain_rewards", state(data))
    live_keys = data.setdefault("grain_live_keys", {})
    if not data.get("grain_progress") and not live_keys:
        # В старой версии ключи хранились только счётчиками по комнатам.
        old_keys = [room for room, count in rewards["keys"].items() for _ in range(count)]
        live_keys.update((str(i), room) for i, room in enumerate(old_keys, start=1))
    room = str(randrange(len(rank["grain"]["rooms"])))
    live_keys[str(completed)] = room
    rewards["keys"][room] = rewards["keys"].get(room, 0) + 1
    rewards["earned"] = live_steps + completed
    data["grain_live_steps"] = live_steps
    data["grain_live_deeds"] = completed
    data["penalty_pool"] = debt(completed, rank)
    return f"🔑 Ключ: {rank['grain']['rooms'][int(room)]} · права на запасы: {available(rewards)}"


def merge_snapshot(data: dict, snapshot: dict) -> int:
    old = data.get("grain_progress", {})
    manual_deeds = data.get("grain_live_deeds", data["rank_deeds"] if not old else 0)
    manual_steps = data.get("grain_live_steps", manual_deeds * STEPS_PER_DEED)
    imported_deeds = snapshot["completed"]
    if manual_deeds and imported_deeds < old.get("completed", 0):
        raise ValueError("В этой выгрузке закрыто меньше дел, а в боте есть свои отметки. Сверь дела в HTML и боте.")

    completed = max(manual_deeds, imported_deeds)
    rewards = snapshot["rewards"]
    keys = data.get("grain_live_keys")
    if keys is None and not old:
        old_keys = [room for room, count in state(data)["keys"].items() for _ in range(count)]
        keys = {str(i): room for i, room in enumerate(old_keys, start=1)}
    remaining_keys = {number: room for number, room in (keys or {}).items() if int(number) > imported_deeds}
    for room in remaining_keys.values():
        rewards["keys"][room] = rewards["keys"].get(room, 0) + 1

    data["grain_live_keys"] = remaining_keys
    data["grain_live_deeds"] = manual_deeds if manual_deeds > imported_deeds else 0
    data["grain_live_steps"] = manual_steps if manual_steps > snapshot["steps"] else 0
    if imported_deeds > old.get("completed", 0) and not data["grain_live_steps"] and not data["grain_live_deeds"]:
        data["stones_in_deed"] = 0
    rewards["earned"] = max(snapshot["steps"], manual_steps, completed * STEPS_PER_DEED) + completed
    data["grain_rewards"] = rewards
    data["grain_progress"] = {key: snapshot[key] for key in ("saved", "steps", "completed")}
    return completed


def available(rewards: dict) -> int:
    return rewards["earned"] - len(rewards["openings"])


def summary(data: dict) -> str:
    rewards = state(data)
    return (
        f"🏺 Права на запасы: {available(rewards)} · "
        f"🔑 Ключей: {sum(rewards['keys'].values())}"
    )


def stash_text(data: dict) -> str:
    rewards = state(data)
    openings = rewards["openings"]
    lines = [
        "🏺 ЛЕТОПИСЬ ЖИТНИЦЫ",
        f"Заработано: {rewards['earned']} · открыто: {len(openings)} · остаток: {available(rewards)}",
        f"Отмечай открытия в HTML. {IMPORT_HINT}",
    ]
    if openings:
        lines.append("")
        for number, item in enumerate(openings[-8:], max(1, len(openings) - 7)):
            lines.append(f"{number}. {item['date']} · {item['text'][:200] or 'без описания'}")
    return "\n".join(lines)


def keys_text(data: dict, rooms: list) -> str:
    keys = state(data)["keys"]
    lines = ["🔑 КЛЮЧИ ОТ ДВОРЦА", "", "Ключи сохраняются для ранга XII.", ""]
    lines.extend(f"{name} — {keys.get(str(i), 0)}" for i, name in enumerate(rooms))
    return "\n".join(lines)
