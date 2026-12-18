"""
每個伺服器各自的設定，存在 SQLite 資料庫 data/dcbot.db。

資料表：
  guild_events       成員異動訊息：每個伺服器每種事件一列，config 是 JSON（格式見 services/member_events.py）
  guild_echo         反應複誦：enabled、emoji（沒有這一列 = 使用 .env 的 TARGET_EMOJI / ALLOWED_CHANNEL_IDS）
  echo_channels      反應複誦只在這些頻道運作（沒有任何一列 = 所有頻道）
  disabled_commands  停用的斜線指令（最上層指令名稱，例如「歡迎」）
  guild_features     功能總開關（沒有這一列 = 開啟）；關閉時保留各項設定
  guild_music        音樂音量（沒有這一列 = 預設值）；下次播放也沿用
  level_config       等級系統設定：config 是 JSON（格式見 services/levels.py）
  level_rewards      等級的身分組獎勵：到達 level 級時給 role_id
  member_levels      成員的經驗值、訊息數、上次得到經驗值的時間（冷卻用），以及最後看到的暱稱和頭像（排行榜用）

斜線指令和網頁後台都透過這個模組讀寫，所以兩邊的設定是同一份。
舊版的 data/settings.json（或更舊的 welcome.json）會在第一次啟動時自動匯入，
原檔改名成 *.imported 保留備份。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from services import levels as lv
from services import member_events

log = logging.getLogger("dcbot")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"  # 執行時產生的資料（不會上傳到 GitHub）
DB_FILE = DATA_DIR / "dcbot.db"
# 舊版的 JSON 設定檔，依序尋找，找到就匯入
_LEGACY_FILES = [DATA_DIR / "settings.json", ROOT / "settings.json", DATA_DIR / "welcome.json", ROOT / "welcome.json"]

DEFAULT_WELCOME = member_events.DEFAULTS["join"]["content"]
WELCOME_MAX_LENGTH = 1800

SCHEMA_VERSION = 3  # 2：新增等級系統的資料表；3：機器人管理員身分組
SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_events (
    guild_id INTEGER NOT NULL,
    event    TEXT    NOT NULL,
    config   TEXT    NOT NULL,
    PRIMARY KEY (guild_id, event)
);
CREATE TABLE IF NOT EXISTS guild_echo (
    guild_id INTEGER PRIMARY KEY,
    enabled  INTEGER NOT NULL,
    emoji    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS echo_channels (
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, channel_id)
);
CREATE TABLE IF NOT EXISTS disabled_commands (
    guild_id INTEGER NOT NULL,
    command  TEXT    NOT NULL,
    PRIMARY KEY (guild_id, command)
);
CREATE TABLE IF NOT EXISTS guild_features (
    guild_id INTEGER NOT NULL,
    feature  TEXT    NOT NULL,
    enabled  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, feature)
);
CREATE TABLE IF NOT EXISTS guild_music (
    guild_id INTEGER PRIMARY KEY,
    volume   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS level_config (
    guild_id INTEGER PRIMARY KEY,
    config   TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS level_rewards (
    guild_id INTEGER NOT NULL,
    level    INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, level, role_id)
);
CREATE TABLE IF NOT EXISTS member_levels (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    xp         INTEGER NOT NULL DEFAULT 0,
    messages   INTEGER NOT NULL DEFAULT 0,
    last_xp_at REAL    NOT NULL DEFAULT 0,
    name       TEXT    NOT NULL DEFAULT '',
    avatar     TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS bot_admin_roles (
    guild_id INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);
CREATE INDEX IF NOT EXISTS member_levels_rank ON member_levels (guild_id, xp DESC);
"""

_conn: sqlite3.Connection | None = None


def open_db(path: str | Path = DB_FILE) -> sqlite3.Connection:
    """開啟（或建立）資料庫。第一次使用設定時會自動以 DB_FILE 開啟；測試可以傳 ":memory:"。"""
    global _conn
    if _conn is not None:
        _conn.close()
    new = str(path) != ":memory:" and not Path(path).exists()
    if new:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # autocommit：每個寫入函式自己用 with _tx() 包成一筆交易
    _conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    _conn.execute("PRAGMA foreign_keys = ON")
    _conn.executescript(SCHEMA)
    version = _conn.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        _conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    if new and Path(path) == DB_FILE:
        _import_legacy_files()
    return _conn


def close_db() -> None:
    global _conn
    if _conn is not None:
        _conn.close()
        _conn = None


def _db() -> sqlite3.Connection:
    return _conn if _conn is not None else open_db()


class _tx:
    """with _tx() as db: ...  —— 一筆交易，中途出錯就整筆還原。"""

    def __enter__(self) -> sqlite3.Connection:
        self.db = _db()
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb) -> None:
        self.db.execute("ROLLBACK" if exc_type else "COMMIT")


# ---------- 從舊版 JSON 匯入 ----------

def _welcome_to_join(old: dict) -> dict:
    """更舊版只有歡迎詞：變成「加入」事件，保留原本的文字，Embed 先關閉（行為跟以前一樣）。"""
    join = member_events.default_config("join")
    join.update(enabled=bool(old.get("enabled")), channel_id=old.get("channel_id"),
                content=old.get("message") or join["content"], embed_enabled=False)
    return join


def import_json(data: dict[str, dict]) -> None:
    """把舊版 settings.json 的內容（以伺服器 ID 為 key 的 dict）寫進資料庫。"""
    with _tx() as db:
        for gid, guild in data.items():
            gid = int(gid)
            events = dict(guild.get("events", {}))
            if "welcome" in guild and "join" not in events:
                events["join"] = _welcome_to_join(guild["welcome"])
            for event, cfg in events.items():
                if event in member_events.DEFAULTS:
                    _put_event(db, gid, event, cfg)
            if (echo := guild.get("echo")) is not None:
                _put_echo(db, gid, echo.get("emoji", ""), echo.get("channel_ids", []), echo.get("enabled", True))
            db.executemany("INSERT OR IGNORE INTO disabled_commands VALUES (?, ?)",
                           [(gid, c) for c in guild.get("disabled_commands", [])])
            db.executemany("INSERT OR REPLACE INTO guild_features VALUES (?, ?, ?)",
                           [(gid, k, int(bool(v))) for k, v in guild.get("features", {}).items()])
            if "volume" in guild.get("music", {}):
                db.execute("INSERT OR REPLACE INTO guild_music VALUES (?, ?)", (gid, int(guild["music"]["volume"])))


def _import_legacy_files() -> None:
    for path in _LEGACY_FILES:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            log.error("讀取舊設定 %s 失敗：%s（沒有匯入，原檔保留）", path, e)
            return
        if path.stem == "welcome":
            data = {gid: {"welcome": cfg} for gid, cfg in data.items()}
        import_json(data)
        backup = path.with_name(path.name + ".imported")
        path.replace(backup)
        log.info("已把 %s 的設定（%d 個伺服器）匯入 %s，原檔改名為 %s", path.name, len(data), DB_FILE.name, backup.name)
        return


# ---------- 成員異動訊息 ----------

def _put_event(db: sqlite3.Connection, guild_id: int, event: str, cfg: dict) -> None:
    cfg = member_events.normalize(event, cfg)
    db.execute("INSERT OR REPLACE INTO guild_events VALUES (?, ?, ?)",
               (guild_id, event, json.dumps(cfg, ensure_ascii=False)))


def get_event(guild_id: int, event: str) -> dict:
    """某個伺服器某個事件的設定（沒設定過就回傳預設值，enabled=False）。"""
    row = _db().execute("SELECT config FROM guild_events WHERE guild_id = ? AND event = ?",
                        (guild_id, event)).fetchone()
    return member_events.normalize(event, json.loads(row[0]) if row else None)


def set_event(guild_id: int, event: str, cfg: dict) -> None:
    with _tx() as db:
        _put_event(db, guild_id, event, cfg)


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


# ---------- 反應複誦 ----------

def _put_echo(db: sqlite3.Connection, guild_id: int, emoji: str, channel_ids, enabled: bool) -> None:
    db.execute("INSERT OR REPLACE INTO guild_echo VALUES (?, ?, ?)", (guild_id, int(bool(enabled)), emoji))
    db.execute("DELETE FROM echo_channels WHERE guild_id = ?", (guild_id,))
    db.executemany("INSERT OR IGNORE INTO echo_channels VALUES (?, ?)", [(guild_id, int(c)) for c in channel_ids])


def get_echo(guild_id: int) -> dict | None:
    """回傳這個伺服器的複誦設定；沒設定過則回傳 None（代表使用 .env 預設值）。"""
    db = _db()
    row = db.execute("SELECT enabled, emoji FROM guild_echo WHERE guild_id = ?", (guild_id,)).fetchone()
    if row is None:
        return None
    channels = [c for (c,) in db.execute(
        "SELECT channel_id FROM echo_channels WHERE guild_id = ? ORDER BY channel_id", (guild_id,))]
    return {"enabled": bool(row[0]), "emoji": row[1], "channel_ids": channels}


def set_echo(guild_id: int, *, emoji: str, channel_ids: list[int], enabled: bool = True) -> None:
    with _tx() as db:
        _put_echo(db, guild_id, emoji, channel_ids, enabled)


# ---------- 斜線指令開關 ----------

def get_disabled_commands(guild_id: int) -> set[str]:
    """這個伺服器停用的斜線指令名稱（最上層指令，例如 "歡迎"）。"""
    return {c for (c,) in _db().execute("SELECT command FROM disabled_commands WHERE guild_id = ?", (guild_id,))}


def set_disabled_commands(guild_id: int, names: set[str]) -> None:
    with _tx() as db:
        db.execute("DELETE FROM disabled_commands WHERE guild_id = ?", (guild_id,))
        db.executemany("INSERT INTO disabled_commands VALUES (?, ?)", [(guild_id, n) for n in sorted(names)])


# ---------- 功能總開關 ----------

def get_feature(guild_id: int, feature: str) -> bool:
    """功能總開關（網頁後台「總覽」頁切換）。沒設定過 = 開啟。"""
    row = _db().execute("SELECT enabled FROM guild_features WHERE guild_id = ? AND feature = ?",
                        (guild_id, feature)).fetchone()
    return True if row is None else bool(row[0])


def set_feature(guild_id: int, feature: str, enabled: bool) -> None:
    with _tx() as db:
        db.execute("INSERT OR REPLACE INTO guild_features VALUES (?, ?, ?)", (guild_id, feature, int(bool(enabled))))


# ---------- 機器人管理員 ----------

def get_bot_admin_roles(guild_id: int) -> set[int]:
    """額外指定的「機器人管理員」身分組：擁有這些身分組的成員可以進網頁後台管理這個伺服器。"""
    return {r for (r,) in _db().execute("SELECT role_id FROM bot_admin_roles WHERE guild_id = ?", (guild_id,))}


def set_bot_admin_roles(guild_id: int, role_ids: set[int]) -> None:
    with _tx() as db:
        db.execute("DELETE FROM bot_admin_roles WHERE guild_id = ?", (guild_id,))
        db.executemany("INSERT INTO bot_admin_roles VALUES (?, ?)", [(guild_id, r) for r in sorted(role_ids)])


# ---------- 音樂 ----------

def get_music_volume(guild_id: int, default: int) -> int:
    """這個伺服器上次設定的音量（%）；沒設定過就用 default。"""
    row = _db().execute("SELECT volume FROM guild_music WHERE guild_id = ?", (guild_id,)).fetchone()
    return default if row is None else int(row[0])


def set_music_volume(guild_id: int, percent: int) -> None:
    with _tx() as db:
        db.execute("INSERT OR REPLACE INTO guild_music VALUES (?, ?)", (guild_id, int(percent)))


# ---------- 等級系統 ----------

def get_levels(guild_id: int) -> dict:
    """等級系統設定（沒設定過就是預設值，enabled=False）。"""
    row = _db().execute("SELECT config FROM level_config WHERE guild_id = ?", (guild_id,)).fetchone()
    return lv.normalize(json.loads(row[0]) if row else None)


def set_levels(guild_id: int, cfg: dict) -> None:
    with _tx() as db:
        db.execute("INSERT OR REPLACE INTO level_config VALUES (?, ?)",
                   (guild_id, json.dumps(lv.normalize(cfg), ensure_ascii=False)))


def get_level_rewards(guild_id: int) -> list[tuple[int, int]]:
    """身分組獎勵 [(等級, 身分組 ID)]，依等級排序。"""
    return [tuple(r) for r in _db().execute(
        "SELECT level, role_id FROM level_rewards WHERE guild_id = ? ORDER BY level, role_id", (guild_id,))]


def set_level_rewards(guild_id: int, rewards: list[tuple[int, int]]) -> None:
    with _tx() as db:
        db.execute("DELETE FROM level_rewards WHERE guild_id = ?", (guild_id,))
        db.executemany("INSERT OR IGNORE INTO level_rewards VALUES (?, ?, ?)",
                       [(guild_id, int(level), int(role)) for level, role in rewards])


def _member_row(guild_id: int, user_id: int) -> dict:
    row = _db().execute("SELECT xp, messages, last_xp_at, name, avatar FROM member_levels "
                        "WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)).fetchone()
    keys = ("xp", "messages", "last_xp_at", "name", "avatar")
    return dict(zip(keys, row)) if row else dict(zip(keys, (0, 0, 0.0, "", "")))


def get_member_level(guild_id: int, user_id: int) -> dict:
    """成員的 {xp, messages, last_xp_at, name, avatar, rank}；rank 是排名（沒有經驗值則為 None）。"""
    info = _member_row(guild_id, user_id)
    info["rank"] = member_rank(guild_id, user_id) if info["xp"] > 0 else None
    return info


def member_rank(guild_id: int, user_id: int) -> int | None:
    db = _db()
    row = db.execute("SELECT xp FROM member_levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)).fetchone()
    if not row or row[0] <= 0:
        return None
    # 經驗值一樣時，先達到的（user_id 較小的）排前面，跟排行榜的順序一致
    return db.execute("SELECT COUNT(*) FROM member_levels WHERE guild_id = ? AND (xp > ? OR (xp = ? AND user_id < ?))",
                      (guild_id, row[0], row[0], user_id)).fetchone()[0] + 1


def record_message(guild_id: int, user_id: int, *, name: str, avatar: str, now: float,
                   multiplier: float, can_earn: bool) -> tuple[int, int]:
    """記錄一則訊息：訊息數 +1，冷卻時間過了而且可以得到經驗值就加經驗值。回傳 (原本的經驗值, 現在的經驗值)。"""
    with _tx() as db:
        row = db.execute("SELECT xp, last_xp_at FROM member_levels WHERE guild_id = ? AND user_id = ?",
                         (guild_id, user_id)).fetchone()
        old_xp, last = row if row else (0, 0.0)
        gained = lv.roll_xp(multiplier) if can_earn and now - last >= lv.COOLDOWN else 0
        db.execute("""INSERT INTO member_levels (guild_id, user_id, xp, messages, last_xp_at, name, avatar)
                      VALUES (?, ?, ?, 1, ?, ?, ?)
                      ON CONFLICT (guild_id, user_id) DO UPDATE SET
                        xp = xp + excluded.xp, messages = messages + 1,
                        last_xp_at = CASE WHEN excluded.xp > 0 THEN excluded.last_xp_at ELSE last_xp_at END,
                        name = excluded.name, avatar = excluded.avatar""",
                   (guild_id, user_id, gained, now if gained else 0.0, name, avatar))
    return old_xp, old_xp + gained


def add_member_xp(guild_id: int, user_id: int, amount: int, *, name: str = "", avatar: str = "") -> tuple[int, int]:
    """給予（amount > 0）或移除（amount < 0）經驗值，最少 0。回傳 (原本的經驗值, 現在的經驗值)。"""
    with _tx() as db:
        row = db.execute("SELECT xp FROM member_levels WHERE guild_id = ? AND user_id = ?",
                         (guild_id, user_id)).fetchone()
        old = row[0] if row else 0
        new = max(0, min(lv.MAX_XP, old + amount))
        db.execute("""INSERT INTO member_levels (guild_id, user_id, xp, name, avatar) VALUES (?, ?, ?, ?, ?)
                      ON CONFLICT (guild_id, user_id) DO UPDATE SET xp = excluded.xp,
                        name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,
                        avatar = CASE WHEN excluded.avatar != '' THEN excluded.avatar ELSE avatar END""",
                   (guild_id, user_id, new, name, avatar))
    return old, new


def leaderboard(guild_id: int, limit: int = 50, offset: int = 0) -> list[dict]:
    """排行榜：經驗值由高到低（只列出經驗值大於 0 的成員）。"""
    rows = _db().execute("SELECT user_id, xp, messages, name, avatar FROM member_levels "
                         "WHERE guild_id = ? AND xp > 0 ORDER BY xp DESC, user_id LIMIT ? OFFSET ?",
                         (guild_id, limit, offset))
    return [{"rank": offset + i + 1, "user_id": uid, "xp": xp, "messages": msgs, "name": name, "avatar": avatar}
            for i, (uid, xp, msgs, name, avatar) in enumerate(rows)]


def leaderboard_count(guild_id: int) -> int:
    return _db().execute("SELECT COUNT(*) FROM member_levels WHERE guild_id = ? AND xp > 0", (guild_id,)).fetchone()[0]


def reset_levels(guild_id: int, user_id: int | None = None) -> int:
    """清除整個伺服器（或某個成員）的經驗值與訊息數。回傳清除的成員數。"""
    with _tx() as db:
        if user_id is None:
            return db.execute("DELETE FROM member_levels WHERE guild_id = ?", (guild_id,)).rowcount
        return db.execute("DELETE FROM member_levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)).rowcount
