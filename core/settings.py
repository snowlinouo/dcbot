"""
每個伺服器各自的設定，存在 data/settings.json（以伺服器 ID 為 key）。

結構：
{
  "123456789012345678": {
    "events":  {"join": {...}, "leave": {...}, ...}   成員異動訊息（格式見 services/member_events.py）
    "echo":    {"enabled": true, "emoji": "➕", "channel_ids": [123, 456]},
    "disabled_commands": ["刪除webhook"],
    "features": {"members": false}                    功能總開關（沒寫 = 開啟）；關閉時保留各項設定
    "music":   {"volume": 35}                          音樂音量（沒寫 = 預設值）；下次播放也沿用
  }
}

沒有 "echo" 的伺服器會使用 .env 的 TARGET_EMOJI / ALLOWED_CHANNEL_IDS 當預設值。
斜線指令和網頁後台都透過這個模組讀寫，所以兩邊的設定是同一份。
"""

import json
import logging
from pathlib import Path

from services import member_events

log = logging.getLogger("dcbot")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"  # 執行時產生的資料（不會上傳到 GitHub）
SETTINGS_FILE = DATA_DIR / "settings.json"
_OLD_SETTINGS_FILE = ROOT / "settings.json"  # 舊版放在專案根目錄
_LEGACY_WELCOME_FILE = DATA_DIR / "welcome.json"  # 更舊版只存歡迎詞的檔案

DEFAULT_WELCOME = member_events.DEFAULTS["join"]["content"]
WELCOME_MAX_LENGTH = 1800


def _load() -> dict[str, dict]:
    if not SETTINGS_FILE.exists() and _OLD_SETTINGS_FILE.exists():
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _OLD_SETTINGS_FILE.replace(SETTINGS_FILE)
        log.info("已將 settings.json 搬到 %s", SETTINGS_FILE.parent.name)
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError) as e:
        log.error("讀取 %s 失敗：%s（將使用空白設定）", SETTINGS_FILE.name, e)
        return {}

    # 從舊版 welcome.json 搬過來
    try:
        legacy = json.loads(_LEGACY_WELCOME_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    data = {gid: {"welcome": cfg} for gid, cfg in legacy.items()}
    log.info("已將 %s 的歡迎詞設定搬到 %s", _LEGACY_WELCOME_FILE.name, SETTINGS_FILE.name)
    _write(data)
    return data


def _write(data: dict) -> None:
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)  # 先寫暫存檔再取代，避免寫到一半當機導致檔案損毀


_data: dict[str, dict] = _load()


def save() -> None:
    _write(_data)


def _migrate_welcome(guild: dict) -> None:
    """舊版只有歡迎詞（"welcome"）：搬到「加入」事件，保留原本的文字，Embed 先關閉（行為跟以前一樣）。"""
    old = guild.pop("welcome", None)
    if old is None:
        return
    events = guild.setdefault("events", {})
    if "join" not in events:
        join = member_events.default_config("join")
        join.update(enabled=bool(old.get("enabled")), channel_id=old.get("channel_id"),
                    content=old.get("message") or join["content"], embed_enabled=False)
        events["join"] = join


def get_event(guild_id: int, event: str) -> dict:
    """某個伺服器某個事件的設定（沒設定過就回傳預設值，enabled=False）。"""
    guild = _data.get(str(guild_id), {})
    if "welcome" in guild:
        _migrate_welcome(guild)
        save()
    return member_events.normalize(event, guild.get("events", {}).get(event))


def set_event(guild_id: int, event: str, cfg: dict) -> None:
    guild = _data.setdefault(str(guild_id), {})
    _migrate_welcome(guild)
    guild.setdefault("events", {})[event] = member_events.normalize(event, cfg)
    save()


def get_welcome(guild_id: int) -> dict | None:
    """/歡迎 指令用：「加入」事件的簡化版（enabled / channel_id / message）。"""
    cfg = get_event(guild_id, "join")
    return {"enabled": cfg["enabled"], "channel_id": cfg["channel_id"], "message": cfg["content"],
            "embed_enabled": cfg["embed_enabled"]}


def set_welcome(guild_id: int, *, channel_id: int | None = None, message: str | None = None,
                enabled: bool | None = None) -> dict:
    cfg = get_event(guild_id, "join")
    if channel_id is not None:
        cfg["channel_id"] = channel_id
    if message is not None:
        cfg["content"] = message[:WELCOME_MAX_LENGTH]
    if enabled is not None:
        cfg["enabled"] = enabled
    set_event(guild_id, "join", cfg)
    return get_welcome(guild_id)


def get_echo(guild_id: int) -> dict | None:
    """回傳這個伺服器的複誦設定；沒設定過則回傳 None（代表使用 .env 預設值）。"""
    return _data.get(str(guild_id), {}).get("echo")


def get_disabled_commands(guild_id: int) -> set[str]:
    """這個伺服器停用的斜線指令名稱（最上層指令，例如 "歡迎"）。"""
    return set(_data.get(str(guild_id), {}).get("disabled_commands", []))


def set_disabled_commands(guild_id: int, names: set[str]) -> None:
    _data.setdefault(str(guild_id), {})["disabled_commands"] = sorted(names)
    save()


def get_feature(guild_id: int, feature: str) -> bool:
    """功能總開關（網頁後台「總覽」頁切換）。沒設定過 = 開啟。"""
    return bool(_data.get(str(guild_id), {}).get("features", {}).get(feature, True))


def set_feature(guild_id: int, feature: str, enabled: bool) -> None:
    _data.setdefault(str(guild_id), {}).setdefault("features", {})[feature] = enabled
    save()


def get_music_volume(guild_id: int, default: int) -> int:
    """這個伺服器上次設定的音量（%）；沒設定過就用 default。"""
    return int(_data.get(str(guild_id), {}).get("music", {}).get("volume", default))


def set_music_volume(guild_id: int, percent: int) -> None:
    _data.setdefault(str(guild_id), {}).setdefault("music", {})["volume"] = int(percent)
    save()


def set_echo(guild_id: int, *, emoji: str, channel_ids: list[int], enabled: bool = True) -> None:
    _data.setdefault(str(guild_id), {})["echo"] = {"enabled": enabled, "emoji": emoji, "channel_ids": channel_ids}
    save()
