"""
成員異動訊息：加入、離開、禁言、踢出、停權、加入私訊。

每種事件各自有一份設定（存在 settings.json 的 "events"）：
{
  "enabled": true,                 是否發送
  "channel_id": 123,               發送頻道（加入私訊不需要）
  "content": "歡迎 {user}！",       訊息文字（可留空只送 Embed）
  "embed_enabled": true,           是否附加 Embed 卡片
  "embed": {
    "color": "#57F287",            空字串 = 不設定顏色
    "author_name": "", "author_icon": "", "author_url": "",
    "title": "", "url": "", "description": "",
    "fields": [{"name": "", "value": "", "inline": true}],
    "thumbnail": "", "image": "",
    "footer_text": "", "footer_icon": "",
    "timestamp": true
  }
}
斜線指令、成員事件、網頁後台都透過這個模組產生與發送訊息。
"""

import copy
import datetime
import re

import discord

# (代號, 名稱, 說明)
EVENTS = [
    ("join", "加入", "有人加入伺服器時發送。"),
    ("leave", "離開", "有人離開伺服器時發送。被踢出或停權時會改發「踢出」「停權」訊息，不會重複發送。"),
    ("timeout", "禁言", "有人被禁言時發送，用 /禁言 指令或 Discord 內建的禁言都會發。"),
    ("kick", "踢出", "有人被踢出伺服器時發送。需要 Bot 有「檢視審核日誌」權限才分辨得出踢出與離開。"),
    ("ban", "停權", "有人被停權時發送，用 /停權 指令或 Discord 內建的停權都會發。"),
    ("join_dm", "加入私訊", "新成員加入時私訊給他本人。對方關閉了伺服器成員私訊就收不到。"),
]
EVENT_NAMES = {key: name for key, name, _ in EVENTS}
MOD_EVENTS = {"timeout", "kick", "ban"}

# (變數, 說明)：網頁後台每個輸入框的「插入可用參數」選單
# 文字欄位（訊息文字、標題、內容、作者名稱、頁尾文字、自訂欄位）
TEXT_VARIABLES = [
    ("{user}", "標記成員"),
    ("{user_name}", "使用者名稱"),
    ("{user_display_name}", "顯示名稱（有伺服器暱稱就用暱稱）"),
    ("{user_id}", "使用者 ID"),
    ("{user_created}", "帳號建立日期"),
    ("{server}", "伺服器名稱"),
    ("{member_count}", "目前成員人數"),
    ("{reason}", "原因（禁言、踢出、停權）"),
    ("{moderator}", "執行者（標記）"),
    ("{moderator_name}", "執行者（名稱）"),
    ("{duration}", "禁言時長"),
]
# 網址欄位（作者圖示與連結、標題連結、縮圖、大圖、頁尾圖示）
URL_VARIABLES = [
    ("{user_avatar}", "成員頭像網址"),
    ("{server_icon}", "伺服器圖示網址"),
]
VARIABLES = TEXT_VARIABLES + URL_VARIABLES
# Embed 中屬於網址的欄位
URL_KEYS = {"author_icon", "author_url", "url", "thumbnail", "image", "footer_icon"}
# 只在禁言 / 踢出 / 停權有意義的變數（{duration} 只用在禁言）
MOD_VARIABLES = {"{reason}", "{moderator}", "{moderator_name}", "{duration}"}

# {user_created} 的日期以台灣時間顯示
LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))

COLORS = [("藍紫", "#5865F2"), ("淺藍", "#5DADEC"), ("綠", "#57F287"), ("黃", "#FEE75C"),
          ("紅", "#ED4245"), ("粉紅", "#EB459E"), ("橘", "#FF9900"), ("灰", "#99AAB5")]

# 長度上限（Discord 的限制）
LIMITS = {"content": 2000, "title": 256, "description": 4096, "author_name": 256, "footer_text": 2048,
          "field_name": 256, "field_value": 1024, "url": 512}
MAX_FIELDS = 25

_EMPTY_EMBED = {
    "color": "", "author_name": "", "author_icon": "", "author_url": "",
    "title": "", "url": "", "description": "", "fields": [],
    "thumbnail": "", "image": "", "footer_text": "", "footer_icon": "", "timestamp": True,
}


def _embed(**kw) -> dict:
    return {**copy.deepcopy(_EMPTY_EMBED), **kw}


_MOD_FIELDS = [{"name": "原因", "value": "{reason}", "inline": True},
               {"name": "執行者", "value": "{moderator}", "inline": True}]

DEFAULTS = {
    "join": {
        "content": "歡迎 {user} 加入 **{server}**！",
        "embed_enabled": True,
        "embed": _embed(color="#57F287", author_name="{user_display_name}", author_icon="{user_avatar}",
                        title="歡迎加入 {server}", description="你是第 {member_count} 位成員，先到規則頻道看看吧！",
                        thumbnail="{user_avatar}"),
    },
    "leave": {
        "content": "",
        "embed_enabled": True,
        "embed": _embed(color="#99AAB5", author_name="{user_display_name}", author_icon="{user_avatar}",
                        title="{user_display_name} 離開了 {server}", description="現在還有 {member_count} 位成員。"),
    },
    "timeout": {
        "content": "",
        "embed_enabled": True,
        "embed": _embed(color="#FF9900", title="{user_name} 已被禁言 {duration}", fields=copy.deepcopy(_MOD_FIELDS)),
    },
    "kick": {
        "content": "",
        "embed_enabled": True,
        "embed": _embed(color="#ED4245", title="{user_name} 已被踢出", fields=copy.deepcopy(_MOD_FIELDS)),
    },
    "ban": {
        "content": "",
        "embed_enabled": True,
        "embed": _embed(color="#ED4245", title="{user_name} 已被停權", fields=copy.deepcopy(_MOD_FIELDS)),
    },
    "join_dm": {
        "content": "",
        "embed_enabled": True,
        "embed": _embed(color="#5865F2", author_name="{server}", author_icon="{server_icon}",
                        title="歡迎加入 {server}！",
                        description="嗨 {user_display_name}，很高興見到你！記得先看看伺服器的規則喔。",
                        thumbnail="{server_icon}"),
    },
}


def default_config(event: str) -> dict:
    return {"enabled": False, "channel_id": None, **copy.deepcopy(DEFAULTS[event])}


def normalize(event: str, raw: dict | None) -> dict:
    """補齊缺少的欄位（舊資料或手動修改過的檔案也能用）。"""
    cfg = default_config(event)
    if raw:
        for key in ("enabled", "channel_id", "content", "embed_enabled"):
            if key in raw:
                cfg[key] = raw[key]
        if isinstance(raw.get("embed"), dict):
            cfg["embed"] = {**copy.deepcopy(_EMPTY_EMBED), **raw["embed"]}
    return cfg


# ─────────────────────────── 變數與產生訊息 ───────────────────────────

def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = [f"{days} 天" if days else "", f"{hours} 小時" if hours else "",
             f"{minutes} 分鐘" if minutes else "", f"{secs} 秒" if secs and not days and not hours else ""]
    return " ".join(p for p in parts if p) or "0 秒"


def _date(dt: datetime.datetime) -> str:
    d = dt.astimezone(LOCAL_TZ)
    return f"{d.year} 年 {d.month} 月 {d.day} 日"


def build_vars(user: discord.abc.User, guild: discord.Guild, *, moderator: discord.abc.User | None = None,
               reason: str | None = None, duration: str | None = None) -> dict[str, str]:
    count = guild.member_count or len(getattr(guild, "members", []))
    return {
        "{user}": user.mention,
        "{user_display_name}": user.display_name,
        "{user_name}": user.name,
        "{user_id}": str(user.id),
        "{user_created}": _date(user.created_at),
        "{user_avatar}": user.display_avatar.url,
        "{server}": guild.name,
        "{server_icon}": guild.icon.url if guild.icon else "",
        "{member_count}": str(count),
        "{moderator}": moderator.mention if moderator else "（未知）",
        "{moderator_name}": moderator.display_name if moderator else "（未知）",
        "{reason}": reason or "（未提供）",
        "{duration}": duration or "",
        # 舊版的寫法
        "{name}": user.display_name,
        "{count}": str(count),
    }


def render(text: str, variables: dict[str, str]) -> str:
    """逐一取代變數（不用 str.format，避免訊息中的其他大括號出錯）。"""
    for key, value in variables.items():
        text = text.replace(key, value)
    return text


def _url(text: str, variables: dict[str, str]) -> str | None:
    """網址欄位：取代變數後必須是 http(s) 網址，否則略過（Discord 會拒絕整則訊息）。"""
    value = render(text or "", variables).strip()
    return value[:LIMITS["url"]] if re.match(r"^https?://\S+$", value) else None


def parse_color(value: str) -> int | None:
    value = (value or "").strip().lstrip("#")
    return int(value, 16) if re.fullmatch(r"[0-9a-fA-F]{6}", value) else None


def build_embed(embed_cfg: dict, variables: dict[str, str]) -> discord.Embed | None:
    r = lambda key, limit: render(embed_cfg.get(key) or "", variables).strip()[:limit]
    embed = discord.Embed(
        title=r("title", LIMITS["title"]) or None,
        url=_url(embed_cfg.get("url"), variables),
        description=r("description", LIMITS["description"]) or None,
        color=parse_color(embed_cfg.get("color", "")),
        timestamp=discord.utils.utcnow() if embed_cfg.get("timestamp") else None,
    )
    if embed.title is None:
        embed.url = None  # 沒有標題時連結無效
    author = r("author_name", LIMITS["author_name"])
    if author:
        embed.set_author(name=author, icon_url=_url(embed_cfg.get("author_icon"), variables),
                         url=_url(embed_cfg.get("author_url"), variables))
    for field in (embed_cfg.get("fields") or [])[:MAX_FIELDS]:
        name = render(field.get("name") or "", variables).strip()[:LIMITS["field_name"]]
        value = render(field.get("value") or "", variables).strip()[:LIMITS["field_value"]]
        if name or value:
            embed.add_field(name=name or "​", value=value or "​", inline=bool(field.get("inline")))
    if thumb := _url(embed_cfg.get("thumbnail"), variables):
        embed.set_thumbnail(url=thumb)
    if image := _url(embed_cfg.get("image"), variables):
        embed.set_image(url=image)
    footer = r("footer_text", LIMITS["footer_text"])
    footer_icon = _url(embed_cfg.get("footer_icon"), variables)
    if footer or footer_icon:
        embed.set_footer(text=footer or "​", icon_url=footer_icon)
    # 完全空白的 Embed Discord 不接受
    if not (embed.title or embed.description or embed.fields or author or embed.image.url
            or embed.thumbnail.url or footer):
        return None
    return embed


def build_message(cfg: dict, variables: dict[str, str]) -> tuple[str, discord.Embed | None]:
    content = render(cfg.get("content") or "", variables).strip()[:LIMITS["content"]]
    embed = build_embed(cfg.get("embed") or {}, variables) if cfg.get("embed_enabled") else None
    return content, embed


async def send_event(destination: discord.abc.Messageable, cfg: dict, variables: dict[str, str],
                     mention: discord.abc.User | None = None) -> bool:
    """發送事件訊息；內容和 Embed 都是空的就不送。只允許 @ 到主角本人。"""
    content, embed = build_message(cfg, variables)
    if not content and embed is None:
        return False
    await destination.send(
        content=content or None,
        embed=embed,
        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                                                 users=[mention] if mention else False),
    )
    return True


HELP_TEXT = "可用的變數：" + "　".join(f"`{k}` {v}" for k, v in TEXT_VARIABLES if k not in MOD_VARIABLES)

