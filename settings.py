"""
每個伺服器各自的設定，存在 settings.json（以伺服器 ID 為 key）。

結構：
{
  "123456789012345678": {
    "welcome": {"enabled": true, "channel_id": 123, "message": "歡迎 {user}！"},
    "echo":    {"enabled": true, "emoji": "➕", "channel_ids": [123, 456]},
    "disabled_commands": ["刪除webhook"]
  }
}

沒有 "echo" 的伺服器會使用 .env 的 TARGET_EMOJI / ALLOWED_CHANNEL_IDS 當預設值。
斜線指令和網頁後台都透過這個模組讀寫，所以兩邊的設定是同一份。
"""

import json
import logging
from pathlib import Path

log = logging.getLogger("reaction-echo")

_DIR = Path(__file__).parent
SETTINGS_FILE = _DIR / "settings.json"
_LEGACY_WELCOME_FILE = _DIR / "welcome.json"  # 舊版只存歡迎詞的檔案

DEFAULT_WELCOME = "歡迎 {user} 加入 **{server}**！你是第 {count} 位成員 🎉"
WELCOME_MAX_LENGTH = 1800


def _load() -> dict[str, dict]:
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
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)  # 先寫暫存檔再取代，避免寫到一半當機導致檔案損毀


_data: dict[str, dict] = _load()


def save() -> None:
    _write(_data)


def get_welcome(guild_id: int) -> dict | None:
    return _data.get(str(guild_id), {}).get("welcome")


def set_welcome(guild_id: int, *, channel_id: int | None = None, message: str | None = None,
                enabled: bool | None = None) -> dict:
    cfg = _data.setdefault(str(guild_id), {}).setdefault("welcome", {})
    if channel_id is not None:
        cfg["channel_id"] = channel_id
    if message is not None:
        cfg["message"] = message[:WELCOME_MAX_LENGTH]
    if enabled is not None:
        cfg["enabled"] = enabled
    cfg.setdefault("message", DEFAULT_WELCOME)
    cfg.setdefault("enabled", False)
    save()
    return cfg


def get_echo(guild_id: int) -> dict | None:
    """回傳這個伺服器的複誦設定；沒設定過則回傳 None（代表使用 .env 預設值）。"""
    return _data.get(str(guild_id), {}).get("echo")


def get_disabled_commands(guild_id: int) -> set[str]:
    """這個伺服器停用的斜線指令名稱（最上層指令，例如 "歡迎"）。"""
    return set(_data.get(str(guild_id), {}).get("disabled_commands", []))


def set_disabled_commands(guild_id: int, names: set[str]) -> None:
    _data.setdefault(str(guild_id), {})["disabled_commands"] = sorted(names)
    save()


def set_echo(guild_id: int, *, emoji: str, channel_ids: list[int], enabled: bool = True) -> None:
    _data.setdefault(str(guild_id), {})["echo"] = {"enabled": enabled, "emoji": emoji, "channel_ids": channel_ids}
    save()
