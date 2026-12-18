"""
網頁後台：用 Discord 帳號登入（OAuth2），管理 Bot 所在伺服器的設定。

- 只有在該伺服器擁有「管理伺服器」或「管理員」權限的成員才能修改設定。
  權限每次都以 Bot 看到的即時成員資料檢查，不是只看登入當下的資料。
- 跟 Bot 跑在同一個程式裡（discord.py 本身就附帶 aiohttp），不需要另外啟動。
- 登入狀態存在記憶體中，Bot 重開後需要重新登入。
- 介面採用 Google 的 Material Design 3 設計語言，會跟著系統自動切換淺色 / 深色。
"""

import hashlib
import html
import json
import logging
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import aiohttp
import discord
from aiohttp import web

from services import levels as lv
from services import member_events
from services import music_sources as ms
from core import settings

log = logging.getLogger("dcbot")

API = "https://discord.com/api/v10"
SESSION_COOKIE = "dcbot_session"
STATE_COOKIE = "dcbot_oauth_state"
NEXT_COOKIE = "dcbot_login_next"  # 登入後要回到的頁面（例如排行榜）
SESSION_TTL = 7 * 24 * 3600
STATIC_DIR = Path(__file__).resolve().parent / "static"  # CSS、JS、圖片


def asset(path: str) -> str:
    """static 裡檔案的網址，加上內容雜湊當版本號：檔案改了瀏覽器就會重新下載，沒改就沿用快取。"""
    v = _ASSET_VERSIONS.get(path)
    if v is None:
        v = _ASSET_VERSIONS[path] = hashlib.sha1((STATIC_DIR / path).read_bytes()).hexdigest()[:10]
    return f"/static/{path}?v={v}"


_ASSET_VERSIONS: dict[str, str] = {}

# Bot 需要的權限（邀請連結用）
BOT_PERMISSIONS = discord.Permissions(
    view_channel=True,
    send_messages=True,
    send_messages_in_threads=True,
    read_message_history=True,
    manage_webhooks=True,
    manage_roles=True,         # 等級：身分組獎勵
    connect=True,  # 音樂：加入語音頻道
    speak=True,    # 音樂：播放
    embed_links=True,          # Embed 卡片
    view_audit_log=True,       # 分辨踢出、禁言與執行者
    moderate_members=True,     # /禁言
    kick_members=True,         # /踢出
    ban_members=True,          # /停權
)

ECHO_CHANNEL_TYPES = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)
LEADERBOARD_PAGE_SIZE = 50

# 左側導覽列的功能頁：(網址代號, Material Symbols 圖示, 名稱, 說明)
SECTIONS = [
    ("", "dashboard", "總覽", ""),
    ("members", "group", "成員異動訊息", "成員加入、離開、被禁言、踢出、停權時自動發送訊息，可附加 Embed 卡片。"),
    ("echo", "add_reaction", "反應複誦", "成員對訊息按指定表情時，Bot 用該成員的頭像與暱稱把訊息再發一次。"),
    ("levels", "military_tech", "等級", "成員發訊息得到經驗值升級，到達指定等級自動給身分組，還有公開的排行榜。"),
    ("music", "music_note", "音樂", "查看和控制正在播放的音樂與播放佇列，也可以直接搜尋歌曲點播。"),
    ("webhooks", "webhook", "Webhook 管理", "反應複誦是透過 Webhook 發送訊息的。可以在這裡刪除 Bot 建立的 Webhook 或清除快取。"),
    ("bot", "settings", "機器人設定", "設定誰可以管理機器人，以及這個伺服器可以使用哪些斜線指令。"),
]
SECTION_DESC = {key: desc for key, _, _, desc in SECTIONS}

# 各頁面完成動作後顯示的提示（Snackbar）
NOTICES = {
    "saved": "設定已儲存",
    "tested": "已儲存並發送測試訊息（以你自己當主角）",
    "test_failed": "發送失敗：Bot 在發送頻道沒有發言或嵌入連結權限",
    "no_channel": "請先選擇發送頻道並儲存",
    "saved_no_channel": "已儲存，但還沒選擇發送頻道，所以先不啟用",
    "dm_failed": "私訊失敗：你可能關閉了這個伺服器的成員私訊",
    "test_error": "發送失敗，請查看 Bot 的視窗紀錄（可能是圖片網址無效）",
    "empty": "訊息文字和 Embed 都是空的，沒有東西可以發送",
    "reset": "已換回預設內容",
    "deleted": "已刪除 {n} 個 Webhook，之後有人按反應時 Bot 會自動重新建立",
    "cache_cleared": "已清除 {n} 筆 Webhook 快取",
    "no_perm": "Bot 缺少「管理 Webhook」權限",
    "feature_on": "已啟用「{n}」",
    "feature_off": "已停用「{n}」，各項設定都會保留，重新啟用就會恢復",
    "pick_event": "請先開啟至少一種訊息（選一個分頁，勾選「啟用」並選擇發送頻道後儲存）",
    "commands_saved": "指令設定已儲存，Discord 的指令列表已更新（用戶端可能要幾秒才會刷新）",
    "levels_reset": "已清除 {n} 位成員的經驗值",
    "sync_failed": "設定已儲存，但更新 Discord 指令列表失敗，請稍後再儲存一次",
}

e = html.escape


def safe_next(path: str) -> str | None:
    """只接受站內路徑（/ 開頭、不是 // 開頭），避免登入後被導到別的網站。"""
    if path.startswith("/") and not path.startswith("//") and "\\" not in path and len(path) <= 300:
        return path
    return None


def login_link(next_path: str | None) -> str:
    return "/login" + (f"?{urlencode({'next': next_path})}" if next_path else "")


def redirect(url: str) -> web.Response:
    """需要同時設定 cookie 的轉址用這個（回傳 Response，而不是 raise）。"""
    return web.Response(status=302, headers={"Location": url})


def icon(name: str, extra: str = "") -> str:
    return f'<span class="ms{" " + extra if extra else ""}" aria-hidden="true">{name}</span>'


def avatar(url: str | None, name: str, cls: str = "gicon") -> str:
    if url:
        return f'<img class="{cls}" src="{e(url)}" alt="">'
    return f'<span class="{cls}">{e(name[:1])}</span>'


def compact(n: int) -> str:
    """排行榜用的精簡數字：12345 → 1.2萬、123456789 → 1.2億。"""
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}".rstrip("0").rstrip(".") + "億"
    if n >= 10_000:
        return f"{n / 10_000:.1f}".rstrip("0").rstrip(".") + "萬"
    return f"{n:,}"


def channel_kind(ch) -> str:
    """頻道類型，選擇器用來顯示對應的圖示。"""
    if isinstance(ch, discord.VoiceChannel):
        return "voice"
    if isinstance(ch, discord.StageChannel):
        return "stage"
    if isinstance(ch, discord.ForumChannel):
        return "forum"
    return "text"


def category_label(ch) -> str:
    return f"{ch.category.name} / " if getattr(ch, "category", None) else ""


def field_item_html(f: dict) -> str:
    inline = bool(f.get("inline"))
    return f"""<div class="field-item">
      <div class="field-head"><span class="title-s field-label">欄位</span>
        <label class="check-inline"><input type="checkbox" class="inline-toggle"{" checked" if inline else ""}>並排顯示</label>
        <input type="hidden" name="field_inline" value="{"1" if inline else "0"}">
        <span class="spacer"></span>
        <button type="button" class="icon-btn sm" data-move="-1" title="上移" aria-label="上移">{icon("arrow_upward")}</button>
        <button type="button" class="icon-btn sm" data-move="1" title="下移" aria-label="下移">{icon("arrow_downward")}</button>
        <button type="button" class="icon-btn sm danger" data-remove title="移除" aria-label="移除">{icon("close")}</button>
      </div>
      <div class="grid-2">
        <div class="field"><label>名稱</label><input type="text" class="var-target" data-vars="text" name="field_name" value="{e(f.get("name") or "")}" maxlength="256"></div>
        <div class="field"><label>內容</label><input type="text" class="var-target" data-vars="text" name="field_value" value="{e(f.get("value") or "")}" maxlength="1024"></div>
      </div>
    </div>"""


class Dashboard:
    def __init__(self, client: discord.Client, *, client_id: str, client_secret: str, base_url: str,
                 default_emoji: str, default_channels: set[int], webhook_cache: dict | None = None,
                 command_list=None, sync_commands=None):
        self.client = client
        self._client_id = client_id
        self.client_secret = client_secret
        self.base_url = base_url.rstrip("/")
        self.redirect_uri = f"{self.base_url}/callback"
        self.secure_cookies = self.base_url.startswith("https://")
        self.default_emoji = default_emoji
        self.default_channels = default_channels
        # 跟 bot.py 共用同一個「頻道 ID -> Webhook」快取
        self.webhook_cache = webhook_cache if webhook_cache is not None else {}
        # bot.py 提供：取得斜線指令清單、重新同步某個伺服器的指令
        self.command_list = command_list or (lambda: [])
        self.sync_commands = sync_commands
        # session token -> {"user": {...}, "guilds": [...], "csrf": str, "expires": float}
        self.sessions: dict[str, dict] = {}

    @property
    def client_id(self) -> str:
        return self._client_id or str(self.client.application_id)

    # ───────────── 工具 ─────────────

    def get_session(self, request: web.Request) -> dict | None:
        token = request.cookies.get(SESSION_COOKIE)
        sess = self.sessions.get(token) if token else None
        if sess and sess["expires"] < time.time():
            self.sessions.pop(token, None)
            return None
        return sess

    def require_session(self, request: web.Request) -> dict:
        sess = self.get_session(request)
        if sess is None:
            raise web.HTTPFound("/")
        return sess

    def check_csrf(self, sess: dict, form) -> None:
        if not secrets.compare_digest(str(form.get("csrf", "")), sess["csrf"]):
            raise web.HTTPForbidden(text="表單已過期，請重新整理頁面後再試一次。")

    async def get_member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                return None
        return member

    @staticmethod
    def is_server_manager(member: discord.Member | None) -> bool:
        """有 Discord 的「管理伺服器」權限（管理員權限也包含在內）。"""
        return bool(member) and member.guild_permissions.manage_guild

    @classmethod
    def can_manage(cls, member: discord.Member | None) -> bool:
        """可以進網頁後台管理這個伺服器：有「管理伺服器」權限，或擁有指定的機器人管理員身分組。"""
        if member is None:
            return False
        if cls.is_server_manager(member):
            return True
        admin_roles = settings.get_bot_admin_roles(member.guild.id)
        return any(r.id in admin_roles for r in member.roles)

    async def list_guilds(self, sess: dict) -> tuple[list[discord.Guild], list[dict]]:
        """回傳（可以管理的伺服器, 有管理權限但 Bot 尚未加入的伺服器）。"""
        user_id = int(sess["user"]["id"])
        managed, invitable = [], []
        for g in sess["guilds"]:
            guild = self.client.get_guild(int(g["id"]))
            if guild is not None:
                member = await self.get_member(guild, user_id)
                if self.can_manage(member):
                    managed.append(guild)
            elif int(g.get("permissions", 0)) & (0x8 | 0x20):  # 管理員 / 管理伺服器
                invitable.append(g)
        return managed, invitable

    async def manageable_guild(self, request: web.Request, sess: dict) -> tuple[discord.Guild, discord.Member]:
        """取得網址中的伺服器，並確認登入者真的有權限管理它。"""
        try:
            guild_id = int(request.match_info["guild_id"])
        except ValueError:
            raise web.HTTPNotFound()
        guild = self.client.get_guild(guild_id)
        if guild is None:
            raise web.HTTPNotFound(text="Bot 不在這個伺服器中。")
        member = await self.get_member(guild, int(sess["user"]["id"]))
        if not self.can_manage(member):
            raise web.HTTPForbidden(text="你沒有管理這個伺服器的權限。")
        return guild, member

    def invite_url(self, guild_id: str) -> str:
        return "https://discord.com/oauth2/authorize?" + urlencode({
            "client_id": self.client_id,
            "scope": "bot applications.commands",
            "permissions": BOT_PERMISSIONS.value,
            "guild_id": guild_id,
            "disable_guild_select": "true",
        })

    def echo_effective(self, guild_id: int) -> tuple[bool, str, set[int]]:
        cfg = settings.get_echo(guild_id)
        if cfg is None:
            return True, self.default_emoji, self.default_channels
        return cfg.get("enabled", True), cfg.get("emoji", ""), set(cfg.get("channel_ids", []))

    async def bot_webhooks(self, guild: discord.Guild) -> list[discord.Webhook]:
        """這個伺服器中由本 Bot 建立的 Webhook（沒有權限會丟出 discord.Forbidden）。"""
        return [wh for wh in await guild.webhooks() if wh.user and wh.user.id == self.client.user.id]

    def guild_cache_ids(self, guild: discord.Guild) -> list[int]:
        return [cid for cid in self.webhook_cache if guild.get_channel(cid) is not None]

    # ───────────── 版面 ─────────────

    def page(self, title: str, body: str, sess: dict | None = None, *, notice: str = "",
             drawer: str = "", extra_js: str = "", login_next: str | None = None) -> web.Response:
        """login_next：沒登入時右上角顯示「登入」按鈕，登入後回到這個網址。"""
        user_area = ""
        if not sess and login_next:
            user_area = (f'<div class="topbar-user"><a class="btn text sm all-guilds" href="/command" title="指令介紹">'
                         f'{icon("menu_book")}<span>指令</span></a>'
                         f'<a class="btn filled sm" href="{e(login_link(login_next))}">{icon("login")}登入</a></div>')
        if sess:
            u = sess["user"]
            user_area = f"""
            <div class="topbar-user">
              <a class="btn text sm all-guilds" href="/command" title="指令介紹">{icon("menu_book")}<span>指令</span></a>
              <a class="btn text sm all-guilds" href="/" title="所有伺服器">{icon("apps")}<span>所有伺服器</span></a>
              <span class="topbar-divider"></span>
              <img class="avatar" src="{e(u['avatar_url'])}" alt="">
              <span class="user-name">{e(u['name'])}</span>
              <form method="post" action="/logout">
                <input type="hidden" name="csrf" value="{sess['csrf']}">
                <button class="icon-btn" title="登出" aria-label="登出">{icon("logout")}</button>
              </form>
            </div>"""
        snackbar = ""
        if notice:
            snackbar = f'<div class="snackbar" role="status">{e(notice)}</div>'
        layout = (f'<div class="layout">{drawer}<main class="content">{body}</main></div>'
                  if drawer else f'<main class="content solo">{body}</main>')
        return web.Response(content_type="text/html", charset="utf-8", text=f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · 機器人後台</title>
<link rel="icon" type="image/png" sizes="32x32" href="{asset("img/favicon-32.png")}">
<link rel="icon" type="image/png" sizes="256x256" href="{asset("img/favicon.png")}">
<link rel="apple-touch-icon" href="{asset("img/apple-touch-icon.png")}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&family=Roboto+Mono:wght@400;700&family=Noto+Sans+TC:wght@400;500;700&family=Noto+Sans+SC:wght@400;500;700&family=Noto+Sans+JP:wght@400;500;700&family=Noto+Sans+KR:wght@400;500;700&display=swap">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Material+Symbols+Rounded:opsz,wght,FILL,GRAD@24,400,0..1,0&display=block">
<link rel="stylesheet" href="{asset("css/style.css")}">
</head>
<body>
<header class="topbar">
  <a class="brand" href="/"><img class="brand-icon" src="{asset("img/favicon.png")}" alt="" width="36" height="36"><span>機器人後台</span></a>
  {user_area}
</header>
{layout}
{snackbar}
<script src="{asset("js/common.js")}"></script>
{f'<script src="{asset(f"js/{extra_js}.js")}"></script>' if extra_js else ""}
</body>
</html>""")

    async def guild_page(self, request: web.Request, sess: dict, guild: discord.Guild, section: str,
                         body: str, extra_js: str = "") -> web.Response:
        """伺服器內的頁面：左側導覽列（伺服器切換 + 功能列表）＋右側內容。"""
        managed, _ = await self.list_guilds(sess)
        sub = f"/{section}" if section else ""
        switch_items = "".join(
            f'<a class="switch-item{" current" if g.id == guild.id else ""}" href="/guild/{g.id}{sub}">'
            f'{avatar(g.icon.url if g.icon else None, g.name, "gicon sm")}<span class="si-name">{e(g.name)}</span>'
            f'{icon("check") if g.id == guild.id else ""}</a>'
            for g in managed)
        nav_items = "".join(
            f'<a class="nav-item{" active" if key == section else ""}" href="/guild/{guild.id}{"/" + key if key else ""}">'
            f'{icon(ic)}<span>{e(label)}</span></a>'
            + ('<div class="nav-label">工具</div>' if key == "music" else "")
            for key, ic, label, _ in SECTIONS)
        title, cur_icon = next((label, ic) for key, ic, label, _ in SECTIONS if key == section)
        drawer = f"""
        <nav class="drawer" aria-label="功能列表">
          <details class="guild-switch">
            <summary>
              {avatar(guild.icon.url if guild.icon else None, guild.name, "gicon sm")}
              <span class="gs-name">{e(guild.name)}</span>
              {icon("unfold_more")}
            </summary>
            <div class="switch-menu">
              {switch_items}
              <a class="switch-item all" href="/"><span class="si-icon">{icon("apps")}</span><span class="si-name">所有伺服器</span></a>
            </div>
          </details>
          <div class="nav-label">功能</div>
          <div class="nav-wrap">
            <button type="button" class="nav-toggle" aria-expanded="false" aria-controls="nav-list">
              {icon(cur_icon)}<span class="nt-name">{e(title)}</span>{icon("expand_more")}
            </button>
            <div class="nav-list" id="nav-list">{nav_items}</div>
          </div>
        </nav>"""
        n = request.query.get("n", "")
        allowed = n.isdigit() or n in {label for _, _, label, _ in SECTIONS}  # 只接受數字或功能名稱
        notice = NOTICES.get(request.query.get("msg", ""), "").replace("{n}", n if allowed else "")
        return self.page(f"{title} · {guild.name}", body, sess, drawer=drawer, notice=notice, extra_js=extra_js)

    # ───────────── 登入 / 登出 / 伺服器列表 ─────────────

    async def index(self, request: web.Request) -> web.Response:
        sess = self.get_session(request)
        if sess is None:
            return self.page("登入", f"""
            <section class="card hero">
              <img class="hero-icon" src="{asset("img/favicon.png")}" alt="" width="120" height="120">
              <h1 class="display">機器人後台</h1>
              <p class="supporting">用 Discord 帳號登入，管理你擁有「管理伺服器」權限，或是被設為機器人管理員的伺服器設定。</p>
              <a class="btn filled" href="/login">{icon("login")}使用 Discord 登入</a>
              <a class="btn text hero-link" href="/command">{icon("menu_book")}查看指令介紹</a>
            </section>""")

        managed, invitable = await self.list_guilds(sess)
        info = {g["id"]: g for g in sess["guilds"]}

        def role_badge(gid: str) -> str:
            g = info.get(gid, {})
            if g.get("owner"):
                label, cls = "擁有者", "owner"
            elif int(g.get("permissions", 0)) & 0x8:
                label, cls = "管理員", "admin"
            elif int(g.get("permissions", 0)) & 0x20:
                label, cls = "管理伺服器", "manager"
            else:
                label, cls = "機器人管理員", "bot-admin"
            return f'<span class="gl-role {cls}">{label}</span>'

        def row(gid: str, name: str, icon_url: str | None, href: str, action: str, joined: bool) -> str:
            ext = "" if joined else ' target="_blank" rel="noopener"'
            return f"""
            <a class="gl-row{"" if joined else " invite"}" href="{e(href)}"{ext}>
              {avatar(icon_url, name, "gl-icon")}
              <span class="gl-text"><span class="gl-name">{e(name)}</span>{role_badge(gid)}</span>
              {action}
            </a>"""

        joined = "".join(row(str(g.id), g.name, g.icon.with_size(128).url if g.icon else None, f"/guild/{g.id}",
                             f'<span class="gl-action manage">{icon("settings")}管理</span>', True)
                         for g in managed) or '<p class="supporting gl-empty">Bot 還沒加入你能管理的伺服器。</p>'
        pending = "".join(row(g["id"], g["name"],
                              f"https://cdn.discordapp.com/icons/{g['id']}/{g['icon']}.png?size=128" if g.get("icon") else None,
                              self.invite_url(g["id"]), f'<span class="gl-action invite">{icon("add")}邀請機器人</span>', False)
                          for g in invitable)
        invites = (f'<hr class="gl-divider"><h2 class="gl-heading">還沒加入<span class="gl-count">{len(invitable)}</span></h2>'
                   f'<div class="gl-grid">{pending}</div>') if invitable else ""

        return self.page("選擇伺服器", f"""
            <div class="gl-page">
              <div class="gl-top">
                <h1 class="headline">選擇伺服器</h1>
                <a class="btn outlined sm" href="/login" title="重新從 Discord 讀取伺服器列表">{icon("refresh")}重新讀取</a>
              </div>
              <h2 class="gl-heading">Bot 已加入<span class="gl-count">{len(managed)}</span></h2>
              <div class="gl-grid">{joined}</div>
              {invites}
            </div>""", sess)

    async def login(self, request: web.Request) -> web.Response:
        state = secrets.token_urlsafe(24)
        url = "https://discord.com/oauth2/authorize?" + urlencode({
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "identify guilds",
            "state": state,
            "prompt": "none",
        })
        resp = redirect(url)
        resp.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, samesite="Lax",
                        secure=self.secure_cookies)
        if next_path := safe_next(request.query.get("next", "")):
            resp.set_cookie(NEXT_COOKIE, next_path, max_age=600, httponly=True, samesite="Lax",
                            secure=self.secure_cookies)
        else:
            resp.del_cookie(NEXT_COOKIE)
        return resp

    async def callback(self, request: web.Request) -> web.Response:
        state = request.query.get("state", "")
        if not state or not secrets.compare_digest(state, request.cookies.get(STATE_COOKIE, "")):
            raise web.HTTPBadRequest(text="登入驗證失敗（state 不符），請回首頁重新登入。")
        code = request.query.get("code")
        if not code:
            raise web.HTTPFound("/")  # 使用者按了取消

        async with aiohttp.ClientSession() as http:
            async with http.post(f"{API}/oauth2/token", data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
            }, auth=aiohttp.BasicAuth(self.client_id, self.client_secret)) as r:
                if r.status != 200:
                    log.error("OAuth 換取 token 失敗（%s）：%s", r.status, await r.text())
                    raise web.HTTPBadRequest(text="登入失敗，請確認 .env 的 DISCORD_CLIENT_SECRET 與 Redirect 網址設定正確。")
                access_token = (await r.json())["access_token"]
            headers = {"Authorization": f"Bearer {access_token}"}
            async with http.get(f"{API}/users/@me", headers=headers) as r:
                user = await r.json()
            async with http.get(f"{API}/users/@me/guilds", headers=headers) as r:
                guilds = await r.json()

        avatar_url = (f"https://cdn.discordapp.com/avatars/{user['id']}/{user['avatar']}.png?size=64"
                      if user.get("avatar") else "https://cdn.discordapp.com/embed/avatars/0.png")
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {
            "user": {"id": user["id"], "name": user.get("global_name") or user["username"], "avatar_url": avatar_url},
            "guilds": [{"id": g["id"], "name": g["name"], "icon": g.get("icon"), "permissions": g.get("permissions", 0),
                        "owner": bool(g.get("owner"))}
                       for g in guilds] if isinstance(guilds, list) else [],
            "csrf": secrets.token_urlsafe(24),
            "expires": time.time() + SESSION_TTL,
        }
        log.info("網頁後台登入：%s (%s)", self.sessions[token]["user"]["name"], user["id"])

        resp = redirect(safe_next(request.cookies.get(NEXT_COOKIE, "")) or "/")
        resp.del_cookie(NEXT_COOKIE)
        resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, httponly=True, samesite="Lax",
                        secure=self.secure_cookies)
        resp.del_cookie(STATE_COOKIE)
        return resp

    async def logout(self, request: web.Request) -> web.Response:
        sess = self.get_session(request)
        if sess:
            self.check_csrf(sess, await request.post())
            self.sessions.pop(request.cookies.get(SESSION_COOKIE), None)
        resp = redirect("/")
        resp.del_cookie(SESSION_COOKIE)
        return resp

    # ───────────── 總覽 ─────────────

    async def overview(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, _ = await self.manageable_guild(request, sess)

        on_events = [n for k, n, _ in member_events.EVENTS if settings.get_event(guild.id, k)["enabled"]]
        members_master = settings.get_feature(guild.id, "members")
        if not on_events:
            m_detail = "還沒開啟任何訊息"
        elif not members_master:
            m_detail = f"已暫停（保留設定：{'、'.join(on_events)}）"
        else:
            m_detail = f"已開啟：{'、'.join(on_events)}"

        echo_on, emoji, channels = self.echo_effective(guild.id)
        echo_detail = f"觸發表情：{e(emoji) if emoji else '任何表情'}　·　{f'{len(channels)} 個頻道' if channels else '所有頻道'}"

        music = self.music
        if not music:
            music_detail = "音樂功能沒有載入"
        elif not (ms_state := music.web_state(guild))["ffmpeg"]:
            music_detail = "主機沒有安裝 ffmpeg，暫時無法播放"
        elif not ms_state["active"]:
            music_detail = "目前沒有在播放"
        else:
            cur, queue = ms_state["current"], ms_state["queue"]
            parts = [f"正在播放：{e(cur['title'])}" if cur else "沒有正在播放的歌曲"]
            if ms_state.get("channel"):
                parts.append(f"🔊 {e(ms_state['channel']['name'])}")
            parts.append(f"佇列 {len(queue)} 首")
            music_detail = "　·　".join(parts)

        levels_cfg = settings.get_levels(guild.id)
        levels_detail = f"{settings.leaderboard_count(guild.id):,} 位成員上榜　·　經驗值倍率 x{levels_cfg['multiplier']:g}"

        status = {
            "members": (bool(on_events) and members_master, e(m_detail)),
            "echo": (echo_on, echo_detail),
            "levels": (levels_cfg["enabled"], e(levels_detail)),
            "music": (None, music_detail),  # None：沒有啟用開關
        }
        cards = ""
        for key, ic, label, desc in SECTIONS[1:]:
            if key not in status:
                continue
            on, detail = status[key]
            # 點狀態標籤就能切換啟用 / 停用（沒有開關的功能不顯示）
            chip = "" if on is None else f"""
              <form method="post" action="/guild/{guild.id}/toggle/{key}" class="chip-form">
                <input type="hidden" name="csrf" value="{sess["csrf"]}">
                <button class="chip status toggle{" on" if on else ""}" aria-pressed="{"true" if on else "false"}"
                        title="{"點擊停用" if on else "點擊啟用"}「{e(label)}」">
                  {icon("check_circle" if on else "radio_button_unchecked")}
                  <span class="label-on">{"已啟用" if on else "未啟用"}</span>
                  <span class="label-hover">{"停用" if on else "啟用"}</span>
                </button>
              </form>"""
            cards += f"""
            <article class="card feature">
              <div class="feature-icon">{icon(ic)}</div>
              <h2 class="title-m">{e(label)}</h2>
              <p class="body-m supporting">{e(desc)}</p>
              <p class="body-s detail">{detail}</p>
              <div class="feature-foot">{chip}
                <a class="btn tonal sm" href="/guild/{guild.id}/{key}">{icon("tune")}設定</a></div>
            </article>"""

        body = f"""
        <div class="page-head">
          {avatar(guild.icon.url if guild.icon else None, guild.name, "gicon lg")}
          <div><h1 class="headline">{e(guild.name)}</h1>
          <p class="supporting">{guild.member_count or len(guild.members)} 位成員</p></div>
        </div>
        <h2 class="title-l section-gap">功能</h2>
        <div class="grid features">{cards}</div>"""
        return await self.guild_page(request, sess, guild, "", body)

    async def feature_toggle(self, request: web.Request) -> web.Response:
        """總覽頁：點狀態標籤切換功能啟用 / 停用。"""
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        self.check_csrf(sess, await request.post())
        feature = request.match_info["feature"]
        label = next((lbl for key, _, lbl, _ in SECTIONS if key == feature), feature)
        back = f"/guild/{guild.id}"

        if feature == "echo":
            enabled, emoji, channels = self.echo_effective(guild.id)
            settings.set_echo(guild.id, emoji=emoji, channel_ids=sorted(channels), enabled=not enabled)
            now_on = not enabled
        elif feature == "levels":
            cfg = settings.get_levels(guild.id)
            cfg["enabled"] = now_on = not cfg["enabled"]
            settings.set_levels(guild.id, cfg)
        elif feature == "members":
            any_event = any(settings.get_event(guild.id, k)["enabled"] for k, _, _ in member_events.EVENTS)
            master = settings.get_feature(guild.id, "members")
            if master and any_event:
                settings.set_feature(guild.id, "members", False)
                now_on = False
            else:
                settings.set_feature(guild.id, "members", True)
                if not any_event:  # 還沒有任何訊息可以發 → 帶去設定頁
                    raise web.HTTPFound(f"/guild/{guild.id}/members?msg=pick_event")
                now_on = True
        else:
            raise web.HTTPNotFound()
        log.info("%s 在網頁後台%s了 %s 的「%s」", member, "啟用" if now_on else "停用", guild.name, label)
        raise web.HTTPFound(back + f"?msg={'feature_on' if now_on else 'feature_off'}&n={quote(label)}")

    # ───────────── 成員異動訊息 ─────────────

    def event_url(self, guild_id: int, event: str, msg: str = "") -> str:
        return f"/guild/{guild_id}/members?event={event}" + (f"&msg={msg}" if msg else "")

    async def welcome_redirect(self, request: web.Request) -> web.Response:
        """舊網址 /welcome 轉到新的成員異動訊息頁。"""
        raise web.HTTPFound(f"/guild/{request.match_info['guild_id']}/members")

    async def members_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        me = guild.me
        event = request.query.get("event", "join")
        if event not in member_events.EVENT_NAMES:
            event = "join"
        name = member_events.EVENT_NAMES[event]
        desc = next(d for k, _, d in member_events.EVENTS if k == event)
        cfg = settings.get_event(guild.id, event)
        emb = cfg["embed"]

        tabs = "".join(
            f'<a class="tab{" active" if k == event else ""}" href="{self.event_url(guild.id, k)}">'
            f'<span class="dot{" on" if settings.get_event(guild.id, k)["enabled"] else ""}"></span>{e(n)}</a>'
            for k, n, _ in member_events.EVENTS)

        warnings = ""
        if not settings.get_feature(guild.id, "members"):
            warnings += (f'<form method="post" action="/guild/{guild.id}/toggle/members" class="banner info">'
                         f'<input type="hidden" name="csrf" value="{sess["csrf"]}">{icon("pause_circle")}'
                         f'<span>成員異動訊息目前<b>已暫停</b>，以下設定都會保留，但不會發送任何訊息。</span>'
                         f'<button class="btn tonal sm">{icon("play_arrow")}重新啟用</button></form>')
        perms = getattr(me, "guild_permissions", None)
        if event in ("kick", "timeout") and perms is not None and not perms.view_audit_log:
            warnings += (f'<div class="banner warn">{icon("warning")}<span>Bot 沒有「檢視審核日誌」權限，'
                         f'偵測不到{e(name)}。請到「伺服器設定 → 身分組」給 Bot 這個權限。</span></div>')

        channel_field = ""
        if event != "join_dm":
            options = ['<option value="">（請選擇頻道）</option>']
            for ch in guild.text_channels:
                p = ch.permissions_for(me)
                ok = p.view_channel and p.send_messages
                options.append(
                    f'<option value="{ch.id}"{" selected" if ch.id == cfg["channel_id"] else ""}{"" if ok else " disabled"}>'
                    f'{e(category_label(ch))}#{e(ch.name)}{"" if ok else "（Bot 無法發言）"}</option>')
            channel_field = f"""
            <div class="field">
              <label for="f_channel">發送頻道</label>
              <select id="f_channel" name="channel_id">{"".join(options)}</select>
            </div>"""

        def text_input(key: str, label: str, placeholder: str = "", maxlength: int = 256) -> str:
            kind = "url" if key in member_events.URL_KEYS else "text"
            return (f'<div class="field"><label for="f_{key}">{label}</label>'
                    f'<input type="text" class="var-target" data-vars="{kind}" id="f_{key}" name="{key}"'
                    f' value="{e(str(emb.get(key) or ""))}" placeholder="{e(placeholder)}" maxlength="{maxlength}"'
                    f' autocomplete="off"></div>')

        url_ph = "https://…"
        swatches = "".join(
            f'<button type="button" class="swatch" data-color="{c}" title="{n}" aria-label="{n}" style="background:{c}"></button>'
            for n, c in member_events.COLORS)
        color = emb.get("color") or ""
        field_items = "".join(field_item_html(f) for f in emb.get("fields") or [])

        def show_var(key: str) -> bool:
            if key == "{duration}":
                return event == "timeout"
            if key in member_events.MOD_VARIABLES:
                return event in member_events.MOD_EVENTS
            return True

        sample = member_events.build_vars(member, guild, moderator=member, reason="（範例）洗版", duration="10 分鐘")
        preview_data = {
            "vars": sample,
            "names": {"{user}": "@" + member.display_name, "{moderator}": "@" + member.display_name},
            # 每個輸入框的「插入可用參數」選單
            "menu": {"text": [[k, v] for k, v in member_events.TEXT_VARIABLES if show_var(k)],
                     "url": [[k, v] for k, v in member_events.URL_VARIABLES]},
            "bot": {"name": getattr(me, "display_name", "Bot"),
                    "avatar": me.display_avatar.url if hasattr(me, "display_avatar") else ""},
        }
        preview_json = json.dumps(preview_data, ensure_ascii=False).replace("</", "<\\/")

        csrf = f'<input type="hidden" name="csrf" value="{sess["csrf"]}">'
        base = f"/guild/{guild.id}/members/{event}"
        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("group")}</div>
          <div><h1 class="headline">成員異動訊息</h1>
          <p class="supporting">{e(SECTION_DESC["members"])}</p></div>
        </div>
        <nav class="tabs" aria-label="事件">{tabs}</nav>
        {warnings}
        <div class="two-col">
          <form method="post" action="{base}" id="event-form" class="col-main" data-savebar>
            {csrf}
            <section class="card">
              <label class="switch-row">
                <span><span class="title-m">發送「{e(name)}」訊息</span>
                <span class="body-m supporting block">{e(desc)}</span></span>
                <input type="checkbox" class="switch" name="enabled" role="switch"{" checked" if cfg["enabled"] else ""}>
              </label>
            </section>
            <section class="card">
              {channel_field}
              <div class="field">
                <label for="f_content">訊息文字</label>
                <textarea class="var-target" data-vars="text" id="f_content" name="content" rows="3" maxlength="2000"
                          placeholder="留空就只送 Embed">{e(cfg["content"] or "")}</textarea>
              </div>
              <span class="helper flush">點選任一輸入框，下方會出現可插入的參數，點一下就會插入到游標位置。</span>
            </section>
            <section class="card">
              <label class="switch-row">
                <span class="title-m">附加 Embed 卡片</span>
                <input type="checkbox" class="switch" id="f_embed_enabled" name="embed_enabled" role="switch"{" checked" if cfg["embed_enabled"] else ""}>
              </label>
              <div id="embed-editor">
                <h3 class="sub-title">顏色</h3>
                <div class="swatches">
                  <button type="button" class="swatch none" data-color="" title="不設定顏色" aria-label="不設定顏色">{icon("block")}</button>
                  {swatches}
                  <label class="swatch custom" title="自訂顏色">{icon("palette")}<input type="color" id="f_color_picker" value="{e(color or "#5865F2")}"></label>
                  <code id="color-label">{e(color or "未設定")}</code>
                  <input type="hidden" id="f_color" name="color" value="{e(color)}">
                </div>

                <h3 class="sub-title">作者</h3>
                <div class="grid-2">{text_input("author_name", "名稱", "例：{user_display_name}")}{text_input("author_icon", "圖示網址", url_ph, 512)}</div>
                {text_input("author_url", "連結", "https://…", 512)}

                <h3 class="sub-title">標題與內容</h3>
                <div class="grid-2">{text_input("title", "標題")}{text_input("url", "標題連結", "https://…", 512)}</div>
                <div class="field"><label for="f_description">內容</label>
                  <textarea class="var-target" data-vars="text" id="f_description" name="description" rows="4" maxlength="4096">{e(emb.get("description") or "")}</textarea></div>

                <h3 class="sub-title">欄位</h3>
                <div id="fields">{field_items}</div>
                <button type="button" class="btn tonal sm" id="add-field">{icon("add")}新增欄位</button>

                <h3 class="sub-title">圖片</h3>
                <div class="grid-2">{text_input("thumbnail", "右上角縮圖", url_ph, 512)}{text_input("image", "大圖", url_ph, 512)}</div>

                <h3 class="sub-title">頁尾</h3>
                <div class="grid-2">{text_input("footer_text", "文字", "", 2048)}{text_input("footer_icon", "圖示網址", url_ph, 512)}</div>
                <label class="switch-row compact">
                  <span>顯示發送時間</span>
                  <input type="checkbox" class="switch" id="f_timestamp" name="timestamp" role="switch"{" checked" if emb.get("timestamp") else ""}>
                </label>
              </div>
            </section>
            <div class="actions">
              <button class="btn filled" data-savebar-hide="event-form">{icon("save")}儲存設定</button>
              <button class="btn outlined" formaction="{base}/test">{icon("send")}儲存並發送測試</button>
              <button class="btn text" formaction="{base}/reset" data-confirm="確定要把「{e(name)}」的訊息文字和 Embed 換回預設內容嗎？（頻道和開關不會變）">{icon("restart_alt")}換回預設內容</button>
            </div>
          </form>
          <aside class="col-side">
            <div class="preview-sticky">
              <h2 class="title-m">預覽</h2>
              <div class="dc-preview" id="dc-preview"></div>
              <p class="body-s supporting">預覽用你自己當主角。{"私訊會發給新成員本人。" if event == "join_dm" else ""}</p>
            </div>
          </aside>
        </div>
        <template id="field-template">{field_item_html({"name": "", "value": "", "inline": False})}</template>
        <script type="application/json" id="preview-data">{preview_json}</script>"""
        return await self.guild_page(request, sess, guild, "members", body, extra_js="members")

    def parse_event_form(self, guild: discord.Guild, event: str, form) -> dict:
        def text(key: str, limit: int) -> str:
            return str(form.get(key, "")).replace("\r\n", "\n").strip()[:limit]

        channel_id = None
        raw = str(form.get("channel_id", ""))
        if event != "join_dm" and raw.isdigit() and isinstance(guild.get_channel(int(raw)), discord.TextChannel):
            channel_id = int(raw)
        color = str(form.get("color", ""))
        names, values = form.getall("field_name", []), form.getall("field_value", [])
        inlines = form.getall("field_inline", [])
        fields = []
        for i, (n, v) in enumerate(zip(names, values)):
            n = str(n).strip()[:member_events.LIMITS["field_name"]]
            v = str(v).replace("\r\n", "\n").strip()[:member_events.LIMITS["field_value"]]
            if n or v:
                fields.append({"name": n, "value": v, "inline": i < len(inlines) and str(inlines[i]) == "1"})
        return {
            "enabled": form.get("enabled") == "on",
            "channel_id": channel_id,
            "content": text("content", member_events.LIMITS["content"]),
            "embed_enabled": form.get("embed_enabled") == "on",
            "embed": {
                "color": color if member_events.parse_color(color) is not None else "",
                "author_name": text("author_name", 256), "author_icon": text("author_icon", 512),
                "author_url": text("author_url", 512),
                "title": text("title", 256), "url": text("url", 512),
                "description": text("description", 4096),
                "fields": fields[:member_events.MAX_FIELDS],
                "thumbnail": text("thumbnail", 512), "image": text("image", 512),
                "footer_text": text("footer_text", 2048), "footer_icon": text("footer_icon", 512),
                "timestamp": form.get("timestamp") == "on",
            },
        }

    async def _event_request(self, request: web.Request):
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        event = request.match_info["event"]
        if event not in member_events.EVENT_NAMES:
            raise web.HTTPNotFound()
        form = await request.post()
        self.check_csrf(sess, form)
        return guild, member, event, form

    def _save_event(self, guild: discord.Guild, member, event: str, form) -> str:
        """儲存表單；回傳要顯示的提示代號。"""
        cfg = self.parse_event_form(guild, event, form)
        msg = "saved"
        if cfg["enabled"] and event != "join_dm" and cfg["channel_id"] is None:
            cfg["enabled"] = False
            msg = "saved_no_channel"
        settings.set_event(guild.id, event, cfg)
        log.info("%s 在網頁後台更新了 %s 的「%s」訊息", member, guild.name, member_events.EVENT_NAMES[event])
        return msg

    async def event_save(self, request: web.Request) -> web.Response:
        guild, member, event, form = await self._event_request(request)
        raise web.HTTPFound(self.event_url(guild.id, event, self._save_event(guild, member, event, form)))

    async def event_test(self, request: web.Request) -> web.Response:
        guild, member, event, form = await self._event_request(request)
        self._save_event(guild, member, event, form)
        cfg = settings.get_event(guild.id, event)
        variables = member_events.build_vars(member, guild, moderator=member, reason="（測試）", duration="10 分鐘")
        if event == "join_dm":
            destination = member
        else:
            destination = guild.get_channel(cfg["channel_id"] or 0)
            if destination is None:
                raise web.HTTPFound(self.event_url(guild.id, event, "no_channel"))
        try:
            sent = await member_events.send_event(destination, cfg, variables, mention=member)
        except discord.Forbidden:
            raise web.HTTPFound(self.event_url(guild.id, event, "dm_failed" if event == "join_dm" else "test_failed"))
        except discord.HTTPException as ex:
            log.error("發送測試訊息失敗：%s", ex)
            raise web.HTTPFound(self.event_url(guild.id, event, "test_error"))
        raise web.HTTPFound(self.event_url(guild.id, event, "tested" if sent else "empty"))

    async def event_reset(self, request: web.Request) -> web.Response:
        guild, member, event, _ = await self._event_request(request)
        cfg = settings.get_event(guild.id, event)
        fresh = member_events.default_config(event)
        fresh.update(enabled=cfg["enabled"], channel_id=cfg["channel_id"])
        settings.set_event(guild.id, event, fresh)
        log.info("%s 把 %s 的「%s」訊息換回預設內容", member, guild.name, member_events.EVENT_NAMES[event])
        raise web.HTTPFound(self.event_url(guild.id, event, "reset"))

    # ───────────── 反應複誦 ─────────────

    async def echo_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, _ = await self.manageable_guild(request, sess)
        enabled, emoji, channels = self.echo_effective(guild.id)

        emoji_list = "".join(f'<option value="{e(em.name)}">' for em in guild.emojis)
        custom_emojis = "".join(
            f'<button type="button" class="emoji" data-name="{e(em.name)}" title=":{e(em.name)}:">'
            f'<img src="{e(em.url)}" alt="{e(em.name)}"></button>' for em in guild.emojis[:60])
        if custom_emojis:
            custom_emojis = f'<span class="helper">伺服器自訂表情（點一下選擇）</span><div class="emojis">{custom_emojis}</div>'

        boxes = "".join(
            f'<label class="check"><input type="checkbox" name="echo_channels" value="{ch.id}"'
            f'{" checked" if ch.id in channels else ""}><span>{e(category_label(ch))}#{e(ch.name)}</span></label>'
            for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES))

        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("add_reaction")}</div>
          <div><h1 class="headline">反應複誦</h1>
          <p class="supporting">{e(SECTION_DESC["echo"])}</p></div>
        </div>
        <form method="post" action="/guild/{guild.id}/echo" id="echo-form" data-savebar>
          <input type="hidden" name="csrf" value="{sess["csrf"]}">
          <section class="card">
            <label class="switch-row">
              <span><span class="title-m">啟用反應複誦</span>
              <span class="body-m supporting block">關閉後成員按表情時 Bot 不會複誦訊息。</span></span>
              <input type="checkbox" class="switch" name="echo_enabled" role="switch"{" checked" if enabled else ""}>
            </label>
          </section>
          <section class="card">
            <h2 class="title-m">觸發表情</h2>
            <div class="field">
              <label for="echo_emoji">表情</label>
              <input id="echo_emoji" name="echo_emoji" list="emoji_list" value="{e(emoji)}" maxlength="100"
                     placeholder="留空 = 任何表情都觸發">
              <datalist id="emoji_list">{emoji_list}</datalist>
              <span class="helper">Unicode 表情直接貼上（例如 ➕）；自訂表情填名稱或 ID。</span>
            </div>
            {custom_emojis}
          </section>
          <section class="card">
            <div class="row-between">
              <div><h2 class="title-m">運作頻道</h2>
              <p class="body-m supporting">只在勾選的頻道運作；都不勾 = 所有頻道。</p></div>
              <button type="button" class="btn text sm" id="clear-channels">{icon("deselect")}全部取消</button>
            </div>
            <div class="checks">{boxes}</div>
          </section>
        </form>
        <div class="actions">
          <button class="btn filled" form="echo-form" data-savebar-hide="echo-form">{icon("save")}儲存設定</button>
        </div>"""
        return await self.guild_page(request, sess, guild, "echo", body)

    async def echo_save(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)

        valid_ids = {ch.id for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES)}
        echo_ids = sorted({int(v) for v in form.getall("echo_channels", []) if str(v).isdigit()} & valid_ids)
        settings.set_echo(guild.id, emoji=str(form.get("echo_emoji", "")).strip()[:100], channel_ids=echo_ids,
                          enabled=form.get("echo_enabled") == "on")

        log.info("%s 在網頁後台更新了 %s 的反應複誦設定", member, guild.name)
        raise web.HTTPFound(f"/guild/{guild.id}/echo?msg=saved")

    # ───────────── 等級 ─────────────

    def level_role_options(self, guild: discord.Guild, selected: int | None) -> str:
        """身分組獎勵的下拉選單：Bot 不能指派的身分組（在 Bot 之上、整合身分組）不能選。"""
        opts = ['<option value="">選擇身分組…</option>']
        for role in reversed(guild.roles):
            if role.is_default():
                continue
            ok = role.is_assignable()
            opts.append(f'<option value="{role.id}"{" selected" if role.id == selected else ""}{"" if ok else " disabled"}>'
                        f'@{e(role.name)}{"" if ok else "（Bot 無法指派）"}</option>')
        return "".join(opts)

    def reward_row(self, guild: discord.Guild, level: int | str = "", role_id: int | None = None) -> str:
        return f"""<div class="reward-row">
          <div class="field reward-level"><label>等級</label>
            <input type="number" name="reward_level" min="1" max="1000" value="{e(str(level))}" placeholder="例：5"></div>
          <div class="field reward-role"><label>身分組</label>
            <select name="reward_role">{self.level_role_options(guild, role_id)}</select></div>
          <button type="button" class="icon-btn danger" data-remove-reward title="移除" aria-label="移除">{icon("close")}</button>
        </div>"""

    async def levels_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, _ = await self.manageable_guild(request, sess)
        cfg = settings.get_levels(guild.id)
        me = guild.me
        csrf = f'<input type="hidden" name="csrf" value="{sess["csrf"]}">'

        def radio(name: str, value: str, current: str, title: str, desc: str = "") -> str:
            return (f'<label class="radio-row"><input type="radio" name="{name}" value="{value}"'
                    f'{" checked" if value == current else ""}><span><span class="title-s">{title}</span>'
                    + (f'<span class="body-s supporting block">{desc}</span>' if desc else "") + "</span></label>")

        announce_opts = "".join(f'<option value="{k}"{" selected" if k == cfg["announce"] else ""}>{n}</option>'
                                for k, n in lv.ANNOUNCE_MODES.items())
        channel_opts = ['<option value="">選擇頻道…</option>']
        for ch in guild.text_channels:
            p = ch.permissions_for(me)
            ok = p.view_channel and p.send_messages
            channel_opts.append(f'<option value="{ch.id}"{" selected" if ch.id == cfg["announce_channel_id"] else ""}'
                                f'{"" if ok else " disabled"}>{e(category_label(ch))}#{e(ch.name)}'
                                f'{"" if ok else "（Bot 無法發言）"}</option>')
        var_chips = "".join(f'<button type="button" class="chip assist var-chip" data-insert="{k}" title="{e(d)}">'
                            f'<code>{k}</code>{e(d)}</button>' for k, d in lv.VARIABLES)

        rewards = settings.get_level_rewards(guild.id)
        reward_rows = "".join(self.reward_row(guild, level, role) for level, role in rewards)
        warns = ""
        if rewards and not me.guild_permissions.manage_roles:
            warns = (f'<div class="banner warn">{icon("warning")}<span>Bot 沒有「管理身分組」權限，沒辦法發身分組獎勵。'
                     f'請到「伺服器設定 → 身分組」給 Bot 這個權限，並把 Bot 的身分組拉到獎勵身分組之上。</span></div>')

        step = lv.MULTIPLIERS.index(cfg["multiplier"])
        last = len(lv.MULTIPLIERS) - 1
        mult_labels = "".join(f'<span class="{"on" if i == step else ""}" style="left:{100 * i / last:g}%">x{m:g}</span>'
                              for i, m in enumerate(lv.MULTIPLIERS))
        role_boxes = "".join(
            f'<label class="check" data-kind="role" data-label="{e(r.name)}"'
            f'{f' data-color="{r.color}"' if r.color.value else ""}><input type="checkbox" name="role_ids" value="{r.id}"'
            f'{" checked" if r.id in cfg["role_ids"] else ""}><span>@{e(r.name)}</span></label>'
            for r in reversed(guild.roles) if not r.is_default())
        channel_boxes = "".join(
            f'<label class="check" data-kind="{channel_kind(ch)}" data-label="{e(ch.name)}"'
            f' data-group="{e(ch.category.name) if getattr(ch, "category", None) else ""}">'
            f'<input type="checkbox" name="channel_ids" value="{ch.id}"'
            f'{" checked" if ch.id in cfg["channel_ids"] else ""}><span>{e(category_label(ch))}#{e(ch.name)}</span></label>'
            for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES))
        ranked = settings.leaderboard_count(guild.id)
        board = f"/leaderboard/{guild.id}"

        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("military_tech")}</div>
          <div><h1 class="headline">等級</h1>
          <p class="supporting">{e(SECTION_DESC["levels"])}</p></div>
        </div>
        {warns}
        <form method="post" action="/guild/{guild.id}/levels" id="levels-form" data-savebar>
          {csrf}
          <section class="card">
            <label class="switch-row">
              <span><span class="title-m">啟用等級系統</span>
              <span class="body-m supporting block">成員每則訊息得到 15～25 經驗值（每分鐘最多一次），從 L 級升到下一級需要 5L² + 50L + 100 經驗值。</span></span>
              <input type="checkbox" class="switch" name="enabled" role="switch"{" checked" if cfg["enabled"] else ""}>
            </label>
            <div class="row-actions">
              <a class="btn tonal sm" href="{board}" target="_blank" rel="noopener">{icon("leaderboard")}查看排行榜（{ranked} 人）</a>
            </div>
          </section>

          <section class="card">
            <h2 class="title-m">升級公告</h2>
            <p class="body-m supporting">成員升級時發送的訊息。</p>
            <div class="grid-2">
              <div class="field"><label for="f_announce">發送到</label>
                <select id="f_announce" name="announce">{announce_opts}</select></div>
              <div class="field" id="announce-channel-field"><label for="f_announce_channel">頻道</label>
                <select id="f_announce_channel" name="announce_channel_id">{"".join(channel_opts)}</select></div>
            </div>
            <div class="field"><label for="f_level_message">公告訊息</label>
              <textarea id="f_level_message" name="message" rows="3" maxlength="{lv.MESSAGE_MAX_LENGTH}">{e(cfg["message"])}</textarea></div>
            <span class="helper flush">點一下插入參數：</span>
            <div class="var-chips">{var_chips}</div>
          </section>

          <section class="card">
            <h2 class="title-m">身分組獎勵</h2>
            <p class="body-m supporting">成員到達指定等級時自動得到身分組。</p>
            <div class="radio-group">
              {radio("reward_mode", "stack", cfg["reward_mode"], "累積之前的獎勵", "成員可以同時擁有多個獎勵身分組")}
              {radio("reward_mode", "highest", cfg["reward_mode"], "移除之前的獎勵", "成員只保留最高等級的獎勵身分組")}
            </div>
            <div id="rewards">{reward_rows}</div>
            <button type="button" class="btn tonal sm" id="add-reward">{icon("add")}新增獎勵</button>
            <label class="switch-row compact">
              <span>成員失去經驗值、等級下降後，移除不再符合的獎勵（通常是使用 /移除經驗值 後）</span>
              <input type="checkbox" class="switch" name="remove_on_loss" role="switch"{" checked" if cfg["remove_on_loss"] else ""}>
            </label>
          </section>

          <section class="card">
            <h2 class="title-m">經驗值倍率</h2>
            <p class="body-m supporting">調整成員得到經驗值的速度，改變升級難度。</p>
            <div class="mult-slider" style="--f:{step / last:g}">
              <div class="mult-labels" aria-hidden="true">{mult_labels}</div>
              <input type="range" name="multiplier_step" min="0" max="{last}" step="1" value="{step}"
                     aria-label="經驗值倍率" aria-valuetext="x{cfg["multiplier"]:g}"
                     data-values="{",".join(f"{m:g}" for m in lv.MULTIPLIERS)}">
            </div>
          </section>

          <section class="card">
            <h2 class="title-m">無經驗值身分組</h2>
            <p class="body-m supporting">設定哪些身分組的成員不會得到經驗值。</p>
            <div class="radio-group">
              {radio("role_mode", "deny", cfg["role_mode"], "允許所有身分組得到經驗值，除了勾選的")}
              {radio("role_mode", "allow", cfg["role_mode"], "只有勾選的身分組會得到經驗值")}
            </div>
            <div class="checks" data-picker="身分組">{role_boxes}</div>
          </section>

          <section class="card">
            <h2 class="title-m">無經驗值的頻道</h2>
            <p class="body-m supporting">設定在哪些頻道發言不會得到經驗值（討論串跟著它所在的頻道）。</p>
            <div class="radio-group">
              {radio("channel_mode", "deny", cfg["channel_mode"], "允許所有頻道，除了勾選的")}
              {radio("channel_mode", "allow", cfg["channel_mode"], "只有勾選的頻道")}
            </div>
            <div class="checks" data-picker="頻道">{channel_boxes}</div>
          </section>

          <section class="card">
            <label class="switch-row">
              <span><span class="title-m">公開排行榜</span>
              <span class="body-m supporting block">開啟：任何人用連結就能看排行榜。關閉：要用 Discord 登入、而且是這個伺服器的成員才能看。</span></span>
              <input type="checkbox" class="switch" name="leaderboard_public" role="switch"{" checked" if cfg["leaderboard_public"] else ""}>
            </label>
          </section>
        </form>
        <div class="actions">
          <button class="btn filled" form="levels-form" data-savebar-hide="levels-form">{icon("save")}儲存設定</button>
        </div>

        <section class="card danger-zone">
          <h2 class="title-m">重設經驗值</h2>
          <p class="body-m supporting">清除這個伺服器所有成員的經驗值和訊息數，排行榜會清空。已經發出的身分組獎勵不會自動拿掉。</p>
          <form method="post" action="/guild/{guild.id}/levels/reset" data-confirm="確定要清除 {e(guild.name)} 所有成員的經驗值嗎？這個動作無法復原。">
            {csrf}
            <button class="btn outlined danger">{icon("restart_alt")}清除所有經驗值</button>
          </form>
        </section>
        <template id="reward-template">{self.reward_row(guild)}</template>"""
        return await self.guild_page(request, sess, guild, "levels", body, "levels")

    async def levels_save(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)

        def ids(name: str, valid: set[int]) -> list[int]:
            return sorted({int(v) for v in form.getall(name, []) if str(v).isdigit()} & valid)

        channel_raw = str(form.get("announce_channel_id", ""))
        announce_channel = int(channel_raw) if channel_raw.isdigit() and guild.get_channel(int(channel_raw)) else None
        step = str(form.get("multiplier_step", ""))
        multiplier = lv.MULTIPLIERS[int(step)] if step.isdigit() and int(step) < len(lv.MULTIPLIERS) else 1.0
        cfg = {
            "enabled": form.get("enabled") == "on",
            "announce": str(form.get("announce", "")),
            "announce_channel_id": announce_channel,
            "message": str(form.get("message", "")).replace("\r\n", "\n").strip()[:lv.MESSAGE_MAX_LENGTH],
            "multiplier": multiplier,
            "reward_mode": str(form.get("reward_mode", "")),
            "remove_on_loss": form.get("remove_on_loss") == "on",
            "role_mode": str(form.get("role_mode", "")),
            "role_ids": ids("role_ids", {r.id for r in guild.roles if not r.is_default()}),
            "channel_mode": str(form.get("channel_mode", "")),
            "channel_ids": ids("channel_ids", {ch.id for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES)}),
            "leaderboard_public": form.get("leaderboard_public") == "on",
        }
        settings.set_levels(guild.id, cfg)

        rewards = set()
        for level, role in zip(form.getall("reward_level", []), form.getall("reward_role", [])):
            level, role = str(level).strip(), str(role)
            if level.isdigit() and 1 <= int(level) <= 1000 and role.isdigit() and guild.get_role(int(role)):
                rewards.add((int(level), int(role)))
        settings.set_level_rewards(guild.id, sorted(rewards))
        log.info("%s 在網頁後台更新了 %s 的等級設定", member, guild.name)
        raise web.HTTPFound(f"/guild/{guild.id}/levels?msg=saved")

    async def levels_reset(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        self.check_csrf(sess, await request.post())
        n = settings.reset_levels(guild.id)
        log.info("%s 在網頁後台清除了 %s 的所有經驗值（%d 人）", member, guild.name, n)
        raise web.HTTPFound(f"/guild/{guild.id}/levels?msg=levels_reset&n={n}")

    # ───────────── 排行榜（公開頁面） ─────────────

    async def leaderboard_page(self, request: web.Request) -> web.Response:
        try:
            guild = self.client.get_guild(int(request.match_info["guild_id"]))
        except ValueError:
            guild = None
        if guild is None:
            raise web.HTTPNotFound(text="找不到這個伺服器的排行榜。")
        cfg = settings.get_levels(guild.id)
        sess = self.get_session(request)
        if not cfg["leaderboard_public"]:
            in_guild = sess and any(str(g["id"]) == str(guild.id) for g in sess["guilds"])
            if not in_guild:
                body = f"""
                <section class="card hero">
                  {avatar(guild.icon.url if guild.icon else None, guild.name, "gicon xl")}
                  <h1 class="headline">{e(guild.name)} 排行榜</h1>
                  <p class="supporting">這個排行榜只開放給伺服器成員，請先用 Discord 登入。</p>
                  {"" if sess else f'<a class="btn filled" href="{e(login_link(request.path))}">{icon("login")}使用 Discord 登入</a>'}
                </section>"""
                return self.page(f"{guild.name} 排行榜", body, sess, login_next=request.path)

        per_page = LEADERBOARD_PAGE_SIZE
        total = settings.leaderboard_count(guild.id)
        pages = max(1, -(-total // per_page))
        try:
            page_no = min(pages, max(1, int(request.query.get("page", "1"))))
        except ValueError:
            page_no = 1
        rows = settings.leaderboard(guild.id, per_page, (page_no - 1) * per_page)

        viewer = await self.get_member(guild, int(sess["user"]["id"])) if sess else None
        viewer_id = viewer.id if viewer else None

        items = []
        for row in rows:
            m = guild.get_member(row["user_id"])
            name = m.display_name if m else (row["name"] or "已離開的成員")
            avatar_url = m.display_avatar.replace(size=128).url if m else row["avatar"]
            level, current, needed = lv.level_info(row["xp"])
            pct = round(100 * current / needed)
            rank = row["rank"]
            cls = "lb-row" + (f" top top{rank}" if rank <= 3 else "") + (" me" if row["user_id"] == viewer_id else "")
            items.append(f"""
            <li class="{cls}">
              <span class="lb-rank">{rank}</span>
              {avatar(avatar_url or None, name, "lb-avatar")}
              <span class="lb-name">{e(name)}</span>
              <span class="lb-stat" title="{row["messages"]:,} 則訊息">{compact(row["messages"])}</span>
              <span class="lb-stat" title="{row["xp"]:,} 經驗值">{compact(row["xp"])}</span>
              <span class="lb-level" style="--p:{pct}" title="等級 {level}：{current:,} / {needed:,} XP">{level}</span>
            </li>""")
        if not items:
            items.append('<li class="lb-empty">還沒有人得到經驗值，在伺服器多聊天就會出現在這裡！</li>')

        pager = ""
        if pages > 1:
            prev_link = (f'<a class="btn text sm" href="?page={page_no - 1}">{icon("chevron_left")}上一頁</a>'
                         if page_no > 1 else '<span></span>')
            next_link = (f'<a class="btn text sm" href="?page={page_no + 1}">下一頁{icon("chevron_right")}</a>'
                         if page_no < pages else '<span></span>')
            pager = f'<nav class="lb-pager">{prev_link}<span class="body-m supporting">第 {page_no} / {pages} 頁</span>{next_link}</nav>'

        def side_card(title: str, inner: str, open_: bool = True, cls: str = "") -> str:
            """右側欄的可收合卡片（點標題收合 / 展開）。"""
            return (f'<details class="card lb-side{" " + cls if cls else ""}"{" open" if open_ else ""}>'
                    f'<summary><span class="lb-side-title">{title}</span>{icon("expand_more", "lb-chevron")}</summary>'
                    f'<div class="lb-side-body">{inner}</div></details>')

        side = ""
        if self.can_manage(viewer):
            side += side_card("管理員工具", f"""
              <div class="lb-tools">
              <a class="lb-tool" href="/guild/{guild.id}/levels">
                <span class="lb-tool-icon">{icon("tune")}</span>
                <span class="lb-tool-text"><span class="lb-tool-title">等級設定</span>
                  <span class="lb-tool-desc">升級公告、身分組獎勵、倍率</span></span>
                {icon("chevron_right", "lb-tool-go")}</a>
              <form method="post" action="/guild/{guild.id}/levels/reset"
                    data-confirm="確定要清除 {e(guild.name)} 所有成員的經驗值嗎？這個動作無法復原。">
                <input type="hidden" name="csrf" value="{sess["csrf"]}">
                <button class="lb-tool danger">
                  <span class="lb-tool-icon">{icon("restart_alt")}</span>
                  <span class="lb-tool-text"><span class="lb-tool-title">重設所有經驗值</span>
                    <span class="lb-tool-desc">清空排行榜，無法復原</span></span>
                  {icon("chevron_right", "lb-tool-go")}</button>
              </form>
              </div>""")
        if viewer:
            info = settings.get_member_level(guild.id, viewer.id)
            level, current, needed = lv.level_info(info["xp"])
            side += side_card("我的等級", f"""
              <div class="rank-card">
                {avatar(viewer.display_avatar.replace(size=128).url, viewer.display_name, "rank-avatar")}
                <div class="rank-main">
                  <div class="rank-top"><span class="rank-name">{e(viewer.display_name)}</span>
                    <span class="rank-nums"><span class="lb-label">排名</span><b>#{info["rank"] or "-"}</b>
                    <span class="lb-label">等級</span><b class="rank-level">{level}</b></span></div>
                  <div class="rank-bar"><span style="width:{round(100 * current / needed)}%"></span></div>
                  <div class="rank-xp">{current:,} / {needed:,} XP</div>
                </div>
              </div>""")
        rate = "" if cfg["multiplier"] == 1 else f"（目前經驗值倍率 x{cfg['multiplier']:g}）"
        side += side_card("如何運作", f"""
              <p>當你在傳訊息時，每分鐘將隨機給予你 15～25 經驗值{rate}。</p>
              <p>為了防止洗版，每位使用者每分鐘只能獲得一次經驗值。</p>
              <p>在這個伺服器內，你可以輸入 <code>/等級</code> 來看你的等級和排行。</p>""",
                          open_=not viewer, cls="lb-help")

        status = "" if cfg["enabled"] else '<p class="body-s supporting">等級系統目前已停用，暫時不會累積經驗值。</p>'
        # 橫幅：有伺服器橫幅就用；沒有的話用伺服器圖示模糊放大當背景
        if guild.banner:
            banner_cls, banner_url = "lb-banner image", guild.banner.with_size(1024).url
        elif guild.icon:
            banner_cls, banner_url = "lb-banner blur", guild.icon.with_size(256).url
        else:
            banner_cls, banner_url = "lb-banner", ""
        banner_style = f' style="--banner:url(&quot;{e(banner_url)}&quot;)"' if banner_url else ""
        body = f"""
        <div class="lb">
          <div class="{banner_cls}"{banner_style}>
            {'<div class="lb-banner-bg"></div>' if banner_url else ""}
            {avatar(guild.icon.url if guild.icon else None, guild.name, "lb-guild-icon")}
          </div>
          <div class="lb-title"><h1 class="headline">{e(guild.name)}</h1>
            <p class="supporting">等級排行榜 · {total:,} 位成員上榜</p>{status}</div>
          <div class="lb-cols">
            <div class="lb-main">
              <div class="lb-header">
                <span class="lb-h-member" title="成員">{icon("person")}</span>
                <span class="lb-stat" title="訊息數">{icon("chat_bubble")}</span>
                <span class="lb-stat" title="經驗值">{icon("bolt")}</span>
                <span class="lb-h-level" title="等級">{icon("military_tech")}</span>
              </div>
              <ol class="lb-list">{"".join(items)}</ol>
              {pager}
            </div>
            <aside class="lb-aside">{side}</aside>
          </div>
        </div>"""
        return self.page(f"{guild.name} 排行榜", body, sess, login_next=request.path_qs)

    # ───────────── 指令介紹（公開頁面） ─────────────

    async def commands_redirect(self, request: web.Request) -> web.Response:
        raise web.HTTPFound("/command")

    async def commands_page(self, request: web.Request) -> web.Response:
        sess = self.get_session(request)
        cmds = self.command_list()
        groups: dict[str, list[dict]] = {}
        for c in cmds:
            groups.setdefault(c.get("category", "其他"), []).append(c)

        nav = [f'<button type="button" class="cmd-mod active" data-cat="all">{icon("apps")}'
               f'<span class="cmd-mod-name">全部分類</span><span class="cmd-mod-count">{len(cmds)}</span></button>']
        rows = []
        for i, (category, items) in enumerate(groups.items()):
            cat_icon = items[0].get("icon", "more_horiz")
            nav.append(f'<button type="button" class="cmd-mod" data-cat="{i}">{icon(cat_icon)}'
                       f'<span class="cmd-mod-name">{e(category)}</span><span class="cmd-mod-count">{len(items)}</span></button>')
            for c in items:
                perms = c.get("permissions") or []
                requires = ("".join(f'<span class="cmd-req"><span class="cmd-req-who">使用者</span>{e(p)}</span>' for p in perms)
                            or '<span class="cmd-req everyone"><span class="cmd-req-who">使用者</span>所有人都能用</span>')
                params = ""
                if c.get("params"):
                    items_html = []
                    for p in c["params"]:
                        choices = "".join(f'<span class="cmd-choice">{e(ch)}</span>' for ch in p["choices"])
                        items_html.append(f"""
                        <li class="cmd-param">
                          <code>{e(p["name"])}</code><span class="cmd-tag{" req" if p["required"] else ""}">{"必填" if p["required"] else "選填"}</span>
                          <span class="cmd-param-desc">{e(p["description"])}</span>
                          {f'<div class="cmd-choices">{choices}</div>' if choices else ""}
                        </li>""")
                    params = f'<div class="cmd-label">參數</div><ul class="cmd-params">{"".join(items_html)}</ul>'
                search = " ".join([c["name"], c["description"], category] + [p["name"] for p in c.get("params", [])])
                desc = c["description"].split("（需要")[0]  # 權限另外列在「需要權限」
                rows.append(f"""
                <article class="doc-row" id="cmd-{e(c["name"])}" data-cat="{i}" data-search="{e(search.lower())}">
                  <header class="doc-row-head">
                    <h3 class="cmd-name">/{e(c["name"])}</h3>
                    <span class="cmd-where">{icon(cat_icon)}{e(category)}</span>
                  </header>
                  <div class="doc-row-body">
                    <div class="cmd-info">
                      <p class="cmd-desc">{e(desc)}</p>
                      {params}
                      <div class="cmd-label">需要權限</div>
                      <div class="cmd-reqs">{requires}</div>
                    </div>
                    <div class="cmd-usage-col">
                      <div class="cmd-label">用法</div>
                      <div class="cmd-usage"><code>{e(c.get("usage") or "/" + c["name"])}</code>
                        <button type="button" class="icon-btn sm cmd-copy" data-copy="/{e(c["name"])}" title="複製指令"
                                aria-label="複製 /{e(c["name"])}">{icon("content_copy")}</button></div>
                    </div>
                  </div>
                </article>""")

        body = f"""
        <div class="cmd-page">
          <div class="page-head">
            <div class="head-icon">{icon("menu_book")}</div>
            <div><h1 class="headline">指令介紹</h1>
            <p class="supporting">Bot 的所有斜線指令，包含用法、參數和需要的權限。在 Discord 輸入 <code>/help</code> 也可以查看。</p></div>
          </div>
          <div class="cmd-layout">
            <nav class="cmd-mods" aria-label="指令分類">
              <div class="cmd-label">分類</div>
              {"".join(nav)}
            </nav>
            <div class="cmd-main">
              <div class="cmd-toolbar">
                <div class="cmd-search">{icon("search")}<input type="search" id="cmd-search" placeholder="搜尋指令、說明或參數…"
                     autocomplete="off" aria-label="搜尋指令"></div>
                <span class="cmd-total" id="cmd-total">{len(cmds)} 個指令</span>
              </div>
              <div class="doc-list">{"".join(rows)}</div>
              <p class="cmd-empty" id="cmd-empty" hidden>找不到符合的指令。</p>
              <p class="body-s supporting cmd-note">「需要權限」是預設值，伺服器管理員可以在 Discord 的「伺服器設定 → 整合」調整誰能使用；
              也可以在網頁後台的「機器人設定」關掉不需要的指令。</p>
            </div>
          </div>
        </div>"""
        return self.page("指令介紹", body, sess, extra_js="commands", login_next="/command")

    # ───────────── Webhook 管理 ─────────────

    async def webhooks_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, _ = await self.manageable_guild(request, sess)
        csrf = f'<input type="hidden" name="csrf" value="{sess["csrf"]}">'

        error = ""
        try:
            hooks = await self.bot_webhooks(guild)
        except discord.Forbidden:
            hooks = []
            error = f"""
            <section class="card error-card">{icon("error")}
              <div><div class="title-m">Bot 缺少「管理 Webhook」權限</div>
              <p class="body-m">無法讀取 Webhook 列表，反應複誦也會無法運作。請到伺服器設定 → 身分組，給 Bot「管理 Webhook」權限。</p></div>
            </section>"""

        rows = ""
        for wh in sorted(hooks, key=lambda w: w.channel_id or 0):
            ch = guild.get_channel(wh.channel_id or 0)
            cached = self.webhook_cache.get(wh.channel_id)
            tags = [f"建立於 {wh.created_at:%Y-%m-%d}"]
            if cached is not None and cached.id == wh.id:
                tags.append("已快取")
            rows += f"""
            <div class="list-row">
              <div class="list-icon">{icon("tag")}</div>
              <div class="list-text"><div class="title-s">{e(category_label(ch)) if ch else ""}#{e(ch.name) if ch else "（未知頻道）"}</div>
                <div class="body-s supporting">{e(wh.name or "")}　·　{"　·　".join(tags)}</div></div>
              <form method="post" action="/guild/{guild.id}/webhooks/delete" data-confirm="確定要刪除這個 Webhook 嗎？">
                {csrf}<input type="hidden" name="webhook_id" value="{wh.id}">
                <button class="icon-btn danger" title="刪除" aria-label="刪除">{icon("delete")}</button>
              </form>
            </div>"""
        if not rows and not error:
            rows = f'<div class="empty">{icon("inbox")}<span>目前沒有 Bot 建立的 Webhook</span></div>'

        delete_all = ""
        if hooks:
            delete_all = f"""
              <form method="post" action="/guild/{guild.id}/webhooks/delete"
                    data-confirm="確定要刪除本伺服器中 Bot 建立的全部 {len(hooks)} 個 Webhook 嗎？">
                {csrf}<input type="hidden" name="webhook_id" value="all">
                <button class="btn outlined danger sm">{icon("delete_sweep")}全部刪除</button>
              </form>"""

        cache_count = len(self.guild_cache_ids(guild))
        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("webhook")}</div>
          <div><h1 class="headline">Webhook 管理</h1>
          <p class="supporting">{e(SECTION_DESC["webhooks"])}</p></div>
        </div>
        {error}
        <section class="card">
          <div class="row-between">
            <div><h2 class="title-m">Webhook 快取</h2>
            <p class="body-m supporting">Bot 會記住每個頻道的 Webhook 來加快發送。如果 Webhook 被手動刪除或發送異常，
            可以清除快取，下次發送時會重新查詢或建立。</p></div>
            <form method="post" action="/guild/{guild.id}/webhooks/clear-cache">
              {csrf}<button class="btn tonal sm">{icon("mop")}清除快取</button>
            </form>
          </div>
          <div class="stat"><span class="stat-num">{cache_count}</span><span class="supporting">筆快取（本伺服器）</span></div>
        </section>
        <section class="card">
          <div class="row-between">
            <div><h2 class="title-m">Bot 建立的 Webhook</h2>
            <p class="body-m supporting">刪除後，之後有人按反應時 Bot 會自動重新建立。</p></div>
            {delete_all}
          </div>
          <div class="list">{rows}</div>
        </section>"""
        return await self.guild_page(request, sess, guild, "webhooks", body)

    async def webhooks_delete(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)
        target = str(form.get("webhook_id", ""))
        try:
            hooks = await self.bot_webhooks(guild)
        except discord.Forbidden:
            raise web.HTTPFound(f"/guild/{guild.id}/webhooks?msg=no_perm")
        if target != "all":
            # 只能刪除「本伺服器中、本 Bot 建立的」Webhook
            hooks = [wh for wh in hooks if str(wh.id) == target]

        deleted = 0
        for wh in hooks:
            try:
                await wh.delete(reason=f"由 {member} 在網頁後台刪除")
                deleted += 1
            except discord.NotFound:
                deleted += 1  # 已經不存在，視同刪除
            except discord.HTTPException:
                continue
            self.webhook_cache.pop(wh.channel_id, None)
        log.info("%s 在網頁後台刪除了 %s 的 Webhook：%d 個", member, guild.name, deleted)
        raise web.HTTPFound(f"/guild/{guild.id}/webhooks?msg=deleted&n={deleted}")

    async def webhooks_clear_cache(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        self.check_csrf(sess, await request.post())
        ids = self.guild_cache_ids(guild)
        for cid in ids:
            self.webhook_cache.pop(cid, None)
        log.info("%s 在網頁後台清除了 %s 的 Webhook 快取：%d 筆", member, guild.name, len(ids))
        raise web.HTTPFound(f"/guild/{guild.id}/webhooks?msg=cache_cleared&n={len(ids)}")

    # ───────────── 機器人設定 ─────────────

    async def bot_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        disabled = settings.get_disabled_commands(guild.id)
        admin_card = self.bot_admin_card(guild, member)

        groups: dict[str, list[dict]] = {}
        for cmd in sorted(self.command_list(), key=lambda c: c.get("order", 99)):  # sorted 是穩定排序，組內保持原順序
            groups.setdefault(cmd.get("category", "其他"), []).append(cmd)
        rows = ""
        for category, cmds in groups.items():
            items = ""
            for cmd in cmds:
                subs = "".join(f'<span class="sub-cmd">{e(sub)}</span>' for sub in cmd["subcommands"])
                items += f"""
                <label class="list-row cmd-row">
                  <div class="list-icon slash">/</div>
                  <div class="list-text"><div class="title-s">/{e(cmd["name"])}</div>
                    <div class="body-s supporting">{e(cmd["description"])}</div>
                    {f'<div class="sub-cmds">{subs}</div>' if subs else ""}</div>
                  <input type="checkbox" class="switch" name="enabled" value="{e(cmd["name"])}" role="switch"
                         aria-label="啟用 /{e(cmd["name"])}"{"" if cmd["name"] in disabled else " checked"}>
                </label>"""
            on = sum(c["name"] not in disabled for c in cmds)
            list_id = f"cmd-group-{len(rows)}"
            rows += f"""
            <div class="cmd-group" data-group="{e(category)}">
              <div class="cmd-group-head">
                <button type="button" class="cmd-group-toggle" aria-expanded="true" aria-controls="{list_id}"
                        title="展開／收合">
                  <span class="cmd-group-icon">{icon(cmds[0].get("icon", "more_horiz"))}</span>
                  <span class="cmd-group-text"><span class="title-s cmd-group-name">{e(category)}</span>
                    <span class="body-s supporting cmd-group-count">已啟用 {on} / {len(cmds)} 個指令</span></span>
                  {icon("expand_more", "cmd-group-chevron")}
                </button>
                <input type="checkbox" class="switch group-switch" role="switch" aria-label="整組開關：{e(category)}"
                       title="整組開啟／關閉"{" checked" if on == len(cmds) else ""}>
              </div>
              <div class="list cmd-list" id="{list_id}">{items}</div>
            </div>"""
        if not rows:
            rows = f'<div class="empty">{icon("inbox")}<span>沒有斜線指令</span></div>'

        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("settings")}</div>
          <div><h1 class="headline">機器人設定</h1>
          <p class="supporting">{e(SECTION_DESC["bot"])}</p></div>
        </div>
        <form method="post" action="/guild/{guild.id}/bot" id="bot-form" data-savebar>
          <input type="hidden" name="csrf" value="{sess["csrf"]}">
          {admin_card}
          <section class="card">
            <h2 class="title-m">斜線指令</h2>
            <p class="body-m supporting">依功能分類。關閉的指令會從這個伺服器的指令列表中移除，其他伺服器不受影響；
            每個分類右邊的開關可以整組開啟或關閉，點分類名稱可以展開或收合。</p>
            <div class="cmd-tools">
              <button type="button" class="btn text sm" id="cmd-expand-all">{icon("unfold_more")}全部展開</button>
              <button type="button" class="btn text sm" id="cmd-collapse-all">{icon("unfold_less")}全部收合</button>
            </div>
            {rows}
            <p class="body-s supporting note">{icon("info")}停用指令只會讓指令無法使用，功能本身不受影響。
            例如停用 /歡迎 後，新成員歡迎詞仍會照「新成員歡迎詞」頁的設定發送。</p>
          </section>
        </form>
        <div class="actions">
          <button class="btn filled" form="bot-form" data-savebar-hide="bot-form">{icon("save")}儲存設定</button>
        </div>"""
        return await self.guild_page(request, sess, guild, "bot", body, "bot")

    @staticmethod
    def role_is_manager(role: discord.Role) -> bool:
        """身分組本身有「管理員」或「管理伺服器」權限。
        身分組的原始權限只勾「管理員」時 manage_guild 不會跟著打開，所以兩個都要看。"""
        return role.permissions.administrator or role.permissions.manage_guild

    @staticmethod
    def role_chip(role: discord.Role) -> str:
        color = f' style="color:{role.color}"' if role.color.value else ""
        return (f'<span class="picker-chip static">{icon("alternate_email")}'
                f'<span class="picker-name"{color}>{e(role.name)}</span></span>')

    def bot_admin_card(self, guild: discord.Guild, member: discord.Member) -> str:
        """機器人設定頁的「機器人管理員」區塊。只有真的有「管理伺服器」權限的人可以修改，避免被指定的人自己再加人。"""
        roles = [r for r in reversed(guild.roles) if not r.is_default()]
        auto = [r for r in roles if self.role_is_manager(r)]
        chosen = settings.get_bot_admin_roles(guild.id)
        auto_chips = "".join(self.role_chip(r) for r in auto) or '<span class="supporting body-s">沒有身分組有這個權限</span>'
        if self.is_server_manager(member):
            boxes = "".join(
                f'<label class="check" data-kind="role" data-label="{e(r.name)}"'
                f'{f' data-color="{r.color}"' if r.color.value else ""}><input type="checkbox" name="admin_role_ids" value="{r.id}"'
                f'{" checked" if r.id in chosen else ""}><span>@{e(r.name)}</span></label>'
                for r in roles if r not in auto)
            extra = (f'<input type="hidden" name="admin_roles_form" value="1">'
                     f'<div class="checks" data-picker="身分組">{boxes}</div>')
        else:
            chips = "".join(self.role_chip(r) for r in roles if r.id in chosen and r not in auto)
            extra = (f'<div class="picker-box static">{chips or '<span class="supporting body-s">沒有指定</span>'}</div>'
                     f'<span class="helper admin-hint">{icon("lock")}只有擁有「管理伺服器」權限的成員可以修改這個設定。</span>')
        return f"""
          <section class="card">
            <h2 class="title-m">機器人管理員</h2>
            <p class="body-m supporting">機器人管理員可以登入這個網頁後台，管理這個伺服器的機器人設定。
            擁有「管理伺服器」或「管理員」權限的身分組會自動成為機器人管理員，你也可以在下方指定其他身分組。</p>
            <div class="banner warn admin-warn">{icon("warning")}<span>機器人管理員可以修改這裡所有的機器人設定，請只指定信任的身分組。</span></div>
            <div class="field"><label>管理員身分組</label>
              <div class="picker-box static">{auto_chips}</div>
              <span class="helper admin-hint">{icon("info")}擁有「管理伺服器」或「管理員」權限的身分組，會自動成為機器人管理員。</span></div>
            <div class="field"><label>其他機器人管理員身分組</label>
              {extra}
              <span class="helper admin-hint">{icon("info")}即使這些身分組在 Discord 沒有管理權限，也會被視為機器人管理員。</span></div>
          </section>"""

    async def bot_save(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)

        if form.get("admin_roles_form") and self.is_server_manager(member):
            valid = {r.id for r in guild.roles if not r.is_default() and not self.role_is_manager(r)}
            chosen = {int(v) for v in form.getall("admin_role_ids", []) if str(v).isdigit()} & valid
            if chosen != settings.get_bot_admin_roles(guild.id):
                settings.set_bot_admin_roles(guild.id, chosen)
                names = [r.name for r in guild.roles if r.id in chosen]
                log.info("%s 在網頁後台更新了 %s 的機器人管理員身分組：%s", member, guild.name, "、".join(names) or "無")

        all_names = {c["name"] for c in self.command_list()}
        enabled = {str(v) for v in form.getall("enabled", [])}
        disabled = all_names - enabled
        if disabled == settings.get_disabled_commands(guild.id):
            raise web.HTTPFound(f"/guild/{guild.id}/bot?msg=saved")

        settings.set_disabled_commands(guild.id, disabled)
        log.info("%s 在網頁後台更新了 %s 的指令設定（停用：%s）", member, guild.name, "、".join(sorted(disabled)) or "無")
        ok = await self.sync_commands(guild) if self.sync_commands else True
        raise web.HTTPFound(f"/guild/{guild.id}/bot?msg={'commands_saved' if ok else 'sync_failed'}")

    # ───────────── 音樂 ─────────────

    @property
    def music(self):
        return self.client.get_cog("Music") if hasattr(self.client, "get_cog") else None

    async def music_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        music = self.music

        notice = ""
        if music is None:
            notice = f'<div class="banner warn">{icon("error")}<span>音樂功能沒有載入，請查看 Bot 的紀錄檔。</span></div>'
        elif not music.ffmpeg:
            notice = (f'<div class="banner warn">{icon("error")}<span>Bot 主機找不到 ffmpeg，暫時無法播放。'
                      f'請安裝 ffmpeg 或在 .env 設定 FFMPEG_PATH。</span></div>')

        me = guild.me
        mine = member.voice.channel.id if member.voice and member.voice.channel else None
        options = ""
        for ch in [*guild.voice_channels, *guild.stage_channels]:
            perms = ch.permissions_for(me)
            if not ch.permissions_for(member).view_channel:
                continue
            ok = perms.connect and perms.speak
            listeners = sum(not m.bot for m in ch.members)
            label = f"{category_label(ch)}{ch.name}" + (f"（{listeners} 人）" if listeners else "") + ("" if ok else "（Bot 沒有權限）")
            options += (f'<option value="{ch.id}"{" selected" if ch.id == mine else ""}'
                        f'{"" if ok else " disabled"}>{e(label)}</option>')
        if not mine:
            options = '<option value="">選擇語音頻道…</option>' + options

        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("music_note")}</div>
          <div><h1 class="headline">音樂</h1>
          <p class="supporting">{e(SECTION_DESC["music"])}</p></div>
        </div>
        {notice}
        <div id="music" data-guild="{guild.id}" data-csrf="{sess["csrf"]}">
          <section class="card now-card">
            <div class="row-between">
              <h2 class="title-m">正在播放</h2>
              <span class="body-s supporting" id="np-channel"></span>
            </div>
            <div class="np-empty empty" id="np-empty">{icon("music_off")}<span>目前沒有在播放音樂。在下方搜尋歌曲，或在 Discord 用 <code>/播放</code> 點一首吧！</span></div>
            <div class="np" id="np" hidden>
              <a class="np-art" id="np-art" target="_blank" rel="noopener noreferrer"><img alt="" referrerpolicy="no-referrer">{icon("music_note", "np-art-icon")}</a>
              <div class="np-main">
                <a class="np-title" id="np-title" target="_blank" rel="noopener noreferrer"></a>
                <div class="np-meta body-m supporting" id="np-meta"></div>
                <div class="np-progress">
                  <span class="body-s np-time" id="np-elapsed">0:00</span>
                  <div class="seek" id="np-seek" role="slider" tabindex="0" aria-label="播放進度"
                       aria-valuemin="0" aria-valuemax="0" aria-valuenow="0" title="拖移或點擊調整進度（方向鍵 ±5 秒）">
                    <div class="bar"><div class="bar-fill" id="np-bar"></div></div><div class="seek-thumb" id="np-thumb"></div>
                  </div>
                  <span class="body-s np-time" id="np-duration">0:00</span>
                </div>
                <div class="np-controls">
                  <button type="button" class="icon-btn lg-ctl" data-act="loop" id="btn-loop" title="循環：關閉" aria-label="循環模式">{icon("repeat")}</button>
                  <button type="button" class="icon-btn lg-ctl play" data-act="toggle" id="btn-play" title="暫停" aria-label="暫停／繼續">{icon("pause")}</button>
                  <button type="button" class="icon-btn lg-ctl" data-act="skip" title="跳過" aria-label="跳過">{icon("skip_next")}</button>
                  <button type="button" class="icon-btn lg-ctl danger" data-act="stop" title="停止並離開語音頻道" aria-label="停止"
                          data-ask="確定要停止播放、清空佇列並讓 Bot 離開語音頻道嗎？">{icon("stop")}</button>
                  <span class="spacer"></span>
                  <label class="volume" title="音量">{icon("volume_up")}
                    <input type="range" id="np-volume" min="1" max="200" step="1" value="20" aria-label="音量">
                    <span class="volume-num"><input type="number" id="np-volume-num" min="1" max="200" step="1" value="20"
                      inputmode="numeric" aria-label="音量（1～200）">%</span></label>
                </div>
              </div>
            </div>
          </section>

          <section class="card">
            <h2 class="title-m">點播</h2>
            <form id="music-search" class="search-row" autocomplete="off">
              <div class="field grow"><label for="q">歌曲</label>
                <input type="text" id="q" maxlength="500" required placeholder="輸入關鍵字，或貼上 YouTube / Spotify / Bilibili 網址"></div>
              <div class="field"><label for="platform">搜尋平台</label>
                <select id="platform"><option value="youtube">YouTube</option><option value="bilibili">Bilibili</option></select></div>
              <button class="btn filled" id="search-btn">{icon("search")}<span>搜尋</span></button>
            </form>
            <div class="field" id="voice-pick"><label for="voice">要加入的語音頻道（目前沒有在播放）</label>
              <select id="voice">{options}</select>
              <span class="helper">預設是你現在所在的語音頻道。點播通知會發在該語音頻道的文字聊天室。</span></div>
            <div class="list results" id="results"></div>
          </section>

          <section class="card">
            <div class="row-between">
              <div><h2 class="title-m">播放佇列</h2>
              <p class="body-m supporting" id="queue-info">佇列是空的</p></div>
              <div class="queue-tools">
                <button type="button" class="btn text sm" data-act="shuffle">{icon("shuffle")}隨機</button>
                <button type="button" class="btn text sm danger" data-act="clear" data-ask="確定要清空整個佇列嗎？">{icon("clear_all")}清空</button>
              </div>
            </div>
            <div class="list" id="queue"></div>
          </section>
        </div>"""
        return await self.guild_page(request, sess, guild, "music", body, "music")

    async def _music_request(self, request: web.Request, *, form: bool = True):
        """音樂 API 共用：登入、權限、CSRF（放在 X-CSRF-Token 標頭）。"""
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        if request.method == "POST":
            if not secrets.compare_digest(request.headers.get("X-CSRF-Token", ""), sess["csrf"]):
                raise web.HTTPForbidden(text="表單已過期，請重新整理頁面後再試一次。")
        if self.music is None:
            raise web.HTTPServiceUnavailable(text="音樂功能沒有載入。")
        data = {}
        if request.method == "POST":
            try:
                data = await request.json()
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise web.HTTPBadRequest(text="資料格式不正確。")
            if not isinstance(data, dict):
                raise web.HTTPBadRequest(text="資料格式不正確。")
        return guild, member, data

    @staticmethod
    def plain(guild: discord.Guild, text: str) -> str:
        """Discord 訊息格式 → 網頁純文字（<#頻道> 換成 #名稱、拿掉粗體等）。"""
        def channel_name(m: re.Match) -> str:
            ch = guild.get_channel(int(m.group(1)))
            return f"#{ch.name}" if ch else "#未知頻道"
        return discord.utils.remove_markdown(re.sub(r"<#(\d+)>", channel_name, text))

    async def music_state(self, request: web.Request) -> web.Response:
        guild, _, _ = await self._music_request(request)
        return web.json_response(self.music.web_state(guild))

    async def music_search(self, request: web.Request) -> web.Response:
        guild, _, data = await self._music_request(request)
        query = str(data.get("query", "")).strip()[:500]
        platform = "bilibili" if data.get("platform") == "bilibili" else "youtube"
        if not query:
            return web.json_response({"ok": False, "error": "請輸入關鍵字。"})
        try:
            tracks = await ms.search_results(query, platform)
        except ms.SourceError as err:
            return web.json_response({"ok": False, "error": str(err)})
        except Exception:
            log.exception("網頁後台搜尋音樂失敗：%s", query)
            return web.json_response({"ok": False, "error": "搜尋時發生錯誤，請稍後再試。"})
        return web.json_response({"ok": True, "results": [
            {"title": t.title, "url": t.url, "source": t.source, "duration": t.duration, "thumbnail": t.thumbnail}
            for t in tracks]})

    async def music_play(self, request: web.Request) -> web.Response:
        from cogs.music import MusicError
        guild, member, data = await self._music_request(request)
        query = str(data.get("query", "")).strip()[:500]
        platform = "bilibili" if data.get("platform") == "bilibili" else "youtube"
        if not query:
            return web.json_response({"ok": False, "error": "請輸入歌曲或網址。"})
        channel = None
        if str(data.get("channel", "")).isdigit():
            channel = guild.get_channel(int(data["channel"]))
            if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) \
                    or not channel.permissions_for(member).view_channel:
                return web.json_response({"ok": False, "error": "找不到這個語音頻道。"})
        try:
            message = await self.music.web_play(guild, member, query, platform, bool(data.get("front")), channel)
        except MusicError as err:
            return web.json_response({"ok": False, "error": self.plain(guild, str(err))})
        return web.json_response({"ok": True, "message": message, "state": self.music.web_state(guild)})

    async def music_action(self, request: web.Request) -> web.Response:
        from cogs.music import MusicError
        guild, member, data = await self._music_request(request)
        try:
            message = await self.music.web_action(guild, member, str(data.get("action", "")), data.get("value"))
        except MusicError as err:
            return web.json_response({"ok": False, "error": self.plain(guild, str(err)),
                                      "state": self.music.web_state(guild)})
        log.info("%s 在網頁後台操作 %s 的音樂：%s", member, guild.name, message)
        return web.json_response({"ok": True, "message": message, "state": self.music.web_state(guild)})

    async def favicon(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "img" / "favicon-32.png", headers={"Content-Type": "image/png"})

    def make_app(self) -> web.Application:
        app = web.Application()
        app.add_routes([
            web.get("/", self.index),
            web.get("/login", self.login),
            web.get("/callback", self.callback),
            web.post("/logout", self.logout),
            web.get("/guild/{guild_id}", self.overview),
            web.get("/guild/{guild_id}/welcome", self.welcome_redirect),
            web.get("/guild/{guild_id}/members", self.members_page),
            web.post("/guild/{guild_id}/members/{event}", self.event_save),
            web.post("/guild/{guild_id}/members/{event}/test", self.event_test),
            web.post("/guild/{guild_id}/members/{event}/reset", self.event_reset),
            web.get("/guild/{guild_id}/echo", self.echo_page),
            web.post("/guild/{guild_id}/echo", self.echo_save),
            web.get("/guild/{guild_id}/webhooks", self.webhooks_page),
            web.post("/guild/{guild_id}/webhooks/delete", self.webhooks_delete),
            web.post("/guild/{guild_id}/webhooks/clear-cache", self.webhooks_clear_cache),
            web.get("/guild/{guild_id}/music", self.music_page),
            web.get("/guild/{guild_id}/music/state", self.music_state),
            web.post("/guild/{guild_id}/music/search", self.music_search),
            web.post("/guild/{guild_id}/music/play", self.music_play),
            web.post("/guild/{guild_id}/music/action", self.music_action),
            web.get("/guild/{guild_id}/bot", self.bot_page),
            web.post("/guild/{guild_id}/bot", self.bot_save),
            web.post("/guild/{guild_id}/toggle/{feature}", self.feature_toggle),
            web.get("/guild/{guild_id}/levels", self.levels_page),
            web.post("/guild/{guild_id}/levels", self.levels_save),
            web.post("/guild/{guild_id}/levels/reset", self.levels_reset),
            web.get("/leaderboard/{guild_id}", self.leaderboard_page),
            web.get("/command", self.commands_page),
            web.get("/commands", self.commands_redirect),
            web.get("/favicon.ico", self.favicon),
            web.static("/static", STATIC_DIR),
        ])
        return app


async def start_dashboard(dashboard: Dashboard, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(dashboard.make_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("網頁後台已啟動：%s（監聽 %s:%s）", dashboard.base_url, host, port)
    return runner


# Material Design 3 色彩（以 Discord 藍紫色為種子色產生的色調），淺色 / 深色跟著系統切換
