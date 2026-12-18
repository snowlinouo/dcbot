"""
等級系統的規則（跟 MEE6 相同）：

- 每則訊息隨機得到 15～25 XP（乘上伺服器設定的倍率），同一個人每 60 秒最多計算一次。
- 從 L 級升到 L+1 級需要 5 × L² + 50 × L + 100 XP。
  例：0→1 要 100、1→2 要 155、5→6 要 475、10→11 要 1,100、20→21 要 3,100。

每個伺服器的設定（存在資料庫的 level_config，格式見 DEFAULT_CONFIG）由網頁後台「等級」頁修改；
身分組獎勵另外存在 level_rewards 資料表，成員的經驗值存在 member_levels 資料表。
"""

from __future__ import annotations

import copy
import random

XP_MIN, XP_MAX = 15, 25
COOLDOWN = 60  # 秒
MULTIPLIERS = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0)
MAX_XP = 100_000_000  # 給予經驗值的上限（避免數字大到沒有意義）
MESSAGE_MAX_LENGTH = 2000

ANNOUNCE_MODES = {"off": "停用", "current": "目前頻道", "dm": "私人訊息", "channel": "自訂頻道"}

DEFAULT_CONFIG = {
    "enabled": False,
    "announce": "current",          # ANNOUNCE_MODES 其中一個
    "announce_channel_id": None,     # announce = "channel" 時使用
    "message": "恭喜 {player} 升到 **{level}** 等！🎉",
    "multiplier": 1.0,
    "reward_mode": "stack",         # stack：保留之前的獎勵；highest：只保留最高等級的獎勵
    "remove_on_loss": True,          # 經驗值被移除、等級下降時，拿掉不再符合的身分組獎勵
    "role_mode": "deny",            # deny：這些身分組不會得到經驗值；allow：只有這些身分組會得到經驗值
    "role_ids": [],
    "channel_mode": "deny",         # deny：在這些頻道發言不會得到經驗值；allow：只有這些頻道會
    "channel_ids": [],
    "leaderboard_public": True,      # 排行榜網頁不用登入就能看
}

# 升級訊息可用的參數（網頁後台的插入選單也用這份）
VARIABLES = [
    ("{player}", "提及升級的成員"),
    ("{user_name}", "成員的暱稱"),
    ("{level}", "新的等級"),
    ("{xp}", "目前總經驗值"),
    ("{rank}", "目前排名"),
    ("{server}", "伺服器名稱"),
]


def normalize(cfg: dict | None) -> dict:
    """補齊缺少的欄位、修正不合法的值。"""
    out = copy.deepcopy(DEFAULT_CONFIG)
    if not cfg:
        return out
    for key in DEFAULT_CONFIG:
        if cfg.get(key) is not None:
            out[key] = cfg[key]
    out["enabled"] = bool(out["enabled"])
    if out["announce"] not in ANNOUNCE_MODES:
        out["announce"] = DEFAULT_CONFIG["announce"]
    ch = out["announce_channel_id"]
    out["announce_channel_id"] = int(ch) if str(ch or "").isdigit() else None
    out["message"] = str(out["message"])[:MESSAGE_MAX_LENGTH]
    try:
        mult = float(out["multiplier"])
    except (TypeError, ValueError):
        mult = 1.0
    out["multiplier"] = mult if mult in MULTIPLIERS else 1.0
    if out["reward_mode"] not in ("stack", "highest"):
        out["reward_mode"] = "stack"
    out["remove_on_loss"] = bool(out["remove_on_loss"])
    for key in ("role_mode", "channel_mode"):
        if out[key] not in ("deny", "allow"):
            out[key] = "deny"
    for key in ("role_ids", "channel_ids"):
        out[key] = sorted({int(x) for x in out[key] if str(x).isdigit()})
    out["leaderboard_public"] = bool(out["leaderboard_public"])
    return out


# ---------- 經驗值與等級 ----------

def xp_to_next(level: int) -> int:
    """從 level 升到 level + 1 需要的經驗值。"""
    return 5 * level * level + 50 * level + 100


def total_xp_for(level: int) -> int:
    """到達 level 級需要的總經驗值。"""
    return sum(xp_to_next(n) for n in range(level))


def level_info(total_xp: int) -> tuple[int, int, int]:
    """總經驗值 → (等級, 這一級已累積的經驗值, 升到下一級需要的經驗值)。"""
    level, xp = 0, max(0, int(total_xp))
    while xp >= xp_to_next(level):
        xp -= xp_to_next(level)
        level += 1
    return level, xp, xp_to_next(level)


def level_of(total_xp: int) -> int:
    return level_info(total_xp)[0]


def roll_xp(multiplier: float = 1.0) -> int:
    """一則訊息得到的經驗值。"""
    return max(1, round(random.randint(XP_MIN, XP_MAX) * multiplier))


def can_earn(cfg: dict, channel_id: int, role_ids: set[int]) -> bool:
    """依「無經驗值的頻道 / 身分組」設定，判斷這則訊息能不能得到經驗值。"""
    in_channels = channel_id in cfg["channel_ids"]
    if in_channels if cfg["channel_mode"] == "deny" else not in_channels:
        return False
    has_role = bool(role_ids & set(cfg["role_ids"]))
    if has_role if cfg["role_mode"] == "deny" else not has_role:
        return False
    return True


def reward_changes(rewards: list[tuple[int, int]], level: int, mode: str, remove_on_loss: bool,
                   have: set[int]) -> tuple[set[int], set[int]]:
    """身分組獎勵 [(等級, 身分組 ID)] → (要加上的身分組, 要拿掉的身分組)。"""
    earned = [rid for lv, rid in sorted(rewards) if lv <= level]
    unearned = {rid for lv, rid in rewards if lv > level} - set(earned)
    target = set(earned) if mode == "stack" else set(earned[-1:])
    remove = set()
    if mode == "highest":
        remove |= set(earned) - target
    if remove_on_loss:
        remove |= unearned
    return (target - have), (remove & have) - target


def progress_bar(current: int, needed: int, width: int = 12) -> str:
    filled = round(width * current / needed) if needed else width
    return "▰" * filled + "▱" * (width - filled)


def render(template: str, variables: dict[str, str]) -> str:
    for key, value in variables.items():
        template = template.replace(key, value)
    return template
