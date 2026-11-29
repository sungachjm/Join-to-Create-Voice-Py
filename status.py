"""Đổi trạng thái (presence) của bot luân phiên theo thời gian.

Dùng: start_status(bot, "statuses.json", interval=10, presence="online", extra={"rooms": lambda: 5})
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional

import discord
from discord.ext import tasks

# Các kiểu trạng thái dùng được trong statuses.json
TYPES = {
    "playing": discord.ActivityType.playing,  # Đang chơi ...
    "watching": discord.ActivityType.watching,  # Đang xem ...
    "listening": discord.ActivityType.listening,  # Đang nghe ...
    "competing": discord.ActivityType.competing,  # Đang thi đấu ...
}
PRESENCES = {
    "online": discord.Status.online,
    "idle": discord.Status.idle,
    "dnd": discord.Status.dnd,
    "invisible": discord.Status.invisible,
}
DEFAULTS = [{"type": "custom", "text": "Đang hoạt động"}]
MIN_INTERVAL = 5  # Discord giới hạn khoảng 5 lần đổi trạng thái mỗi 20 giây


def load_statuses(path: str) -> List[dict]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        items = [s for s in raw if isinstance(s, dict) and str(s.get("text", "")).strip()]
        return items or DEFAULTS
    except Exception:
        print("⚠️ Không đọc được statuses.json, dùng trạng thái mặc định.")
        return DEFAULTS


def fill(text: str, bot: discord.Client, extra: Optional[Dict[str, Callable[[], object]]] = None) -> str:
    """Thay {servers}, {members} và các biến thêm (ví dụ {rooms}) bằng số liệu thật."""
    values = {
        "servers": f"{len(bot.guilds):,}".replace(",", "."),
        "members": f"{sum(g.member_count or 0 for g in bot.guilds):,}".replace(",", "."),
    }
    for key, fn in (extra or {}).items():
        try:
            values[key] = str(fn())
        except Exception:
            values[key] = "0"
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text[:128]


def build_activity(entry: dict, text: str) -> discord.BaseActivity:
    kind = str(entry.get("type", "custom")).lower()
    if kind in TYPES:
        return discord.Activity(type=TYPES[kind], name=text)
    return discord.CustomActivity(name=text)  # "custom": hiện đúng dòng chữ, không có chữ "Đang ..."


def start_status(
    bot: discord.Client,
    path: str,
    interval: float = 10,
    presence: str = "online",
    extra: Optional[Dict[str, Callable[[], object]]] = None,
) -> tasks.Loop:
    statuses = load_statuses(path)
    status = PRESENCES.get(presence.lower(), discord.Status.online)
    seconds = max(MIN_INTERVAL, float(interval))
    state = {"index": 0}

    @tasks.loop(seconds=seconds)
    async def rotate() -> None:
        entry = statuses[state["index"] % len(statuses)]
        state["index"] += 1
        try:
            text = fill(str(entry["text"]), bot, extra)
            await bot.change_presence(status=status, activity=build_activity(entry, text))
        except Exception as err:  # lỗi tạm thời không được làm dừng vòng lặp
            print(f"⚠️ Không đổi được trạng thái: {err}")

    @rotate.before_loop
    async def wait_ready() -> None:
        await bot.wait_until_ready()

    rotate.start()
    return rotate
