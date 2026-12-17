"""
網頁後台：用 Discord 帳號登入（OAuth2），管理 Bot 所在伺服器的設定。

- 只有在該伺服器擁有「管理伺服器」或「管理員」權限的成員才能修改設定。
  權限每次都以 Bot 看到的即時成員資料檢查，不是只看登入當下的資料。
- 跟 Bot 跑在同一個程式裡（discord.py 本身就附帶 aiohttp），不需要另外啟動。
- 登入狀態存在記憶體中，Bot 重開後需要重新登入。
- 介面採用 Google 的 Material Design 3 設計語言，會跟著系統自動切換淺色 / 深色。
"""

import html
import json
import logging
import secrets
import time
from urllib.parse import urlencode

import aiohttp
import discord
from aiohttp import web

import member_events
import settings

log = logging.getLogger("dcbot")

API = "https://discord.com/api/v10"
SESSION_COOKIE = "dcbot_session"
STATE_COOKIE = "dcbot_oauth_state"
SESSION_TTL = 7 * 24 * 3600

# Bot 需要的權限（邀請連結用）
BOT_PERMISSIONS = discord.Permissions(
    view_channel=True,
    send_messages=True,
    send_messages_in_threads=True,
    read_message_history=True,
    manage_webhooks=True,
    connect=True,  # 音樂：加入語音頻道
    speak=True,    # 音樂：播放
    embed_links=True,          # Embed 卡片
    view_audit_log=True,       # 分辨踢出、禁言與執行者
    moderate_members=True,     # /禁言
    kick_members=True,         # /踢出
    ban_members=True,          # /停權
)

ECHO_CHANNEL_TYPES = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)

# 左側導覽列的功能頁：(網址代號, Material Symbols 圖示, 名稱, 說明)
SECTIONS = [
    ("", "dashboard", "總覽", ""),
    ("members", "group", "成員異動訊息", "成員加入、離開、被禁言、踢出、停權時自動發送訊息，可附加 Embed 卡片。"),
    ("echo", "add_reaction", "反應複誦", "成員對訊息按指定表情時，Bot 用該成員的頭像與暱稱把訊息再發一次。"),
    ("webhooks", "webhook", "Webhook 管理", "反應複誦是透過 Webhook 發送訊息的。可以在這裡刪除 Bot 建立的 Webhook 或清除快取。"),
    ("bot", "settings", "機器人設定", "設定這個伺服器可以使用哪些斜線指令。"),
]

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
    "commands_saved": "指令設定已儲存，Discord 的指令列表已更新（用戶端可能要幾秒才會刷新）",
    "sync_failed": "設定已儲存，但更新 Discord 指令列表失敗，請稍後再儲存一次",
}

e = html.escape


def redirect(url: str) -> web.Response:
    """需要同時設定 cookie 的轉址用這個（回傳 Response，而不是 raise）。"""
    return web.Response(status=302, headers={"Location": url})


def icon(name: str, extra: str = "") -> str:
    return f'<span class="ms{" " + extra if extra else ""}" aria-hidden="true">{name}</span>'


def avatar(url: str | None, name: str, cls: str = "gicon") -> str:
    if url:
        return f'<img class="{cls}" src="{e(url)}" alt="">'
    return f'<span class="{cls}">{e(name[:1])}</span>'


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

    async def list_guilds(self, sess: dict) -> tuple[list[discord.Guild], list[dict]]:
        """回傳（可以管理的伺服器, 有管理權限但 Bot 尚未加入的伺服器）。"""
        user_id = int(sess["user"]["id"])
        managed, invitable = [], []
        for g in sess["guilds"]:
            guild = self.client.get_guild(int(g["id"]))
            if guild is not None:
                member = await self.get_member(guild, user_id)
                if member and member.guild_permissions.manage_guild:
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
        if member is None or not member.guild_permissions.manage_guild:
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
             drawer: str = "", extra_js: str = "") -> web.Response:
        user_area = ""
        if sess:
            u = sess["user"]
            user_area = f"""
            <div class="topbar-user">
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
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&family=Noto+Sans+TC:wght@400;500;700&display=swap">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Material+Symbols+Rounded:opsz,wght,FILL,GRAD@24,400,0..1,0&display=block">
<style>{CSS}</style>
</head>
<body>
<header class="topbar">
  <a class="brand" href="/">{icon("smart_toy", "brand-icon")}<span>機器人後台</span></a>
  {user_area}
</header>
{layout}
{snackbar}
<script>{JS}</script>
{f"<script>{extra_js}</script>" if extra_js else ""}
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
            + ('<div class="nav-label">工具</div>' if key == "echo" else "")
            for key, ic, label, _ in SECTIONS)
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
          {nav_items}
        </nav>"""
        title = next(label for key, _, label, _ in SECTIONS if key == section)
        n = request.query.get("n", "")
        notice = NOTICES.get(request.query.get("msg", ""), "").replace("{n}", n if n.isdigit() else "")
        return self.page(f"{title} · {guild.name}", body, sess, drawer=drawer, notice=notice, extra_js=extra_js)

    # ───────────── 登入 / 登出 / 伺服器列表 ─────────────

    async def index(self, request: web.Request) -> web.Response:
        sess = self.get_session(request)
        if sess is None:
            return self.page("登入", f"""
            <section class="card hero">
              <div class="hero-icon">{icon("smart_toy")}</div>
              <h1 class="display">機器人後台</h1>
              <p class="supporting">用 Discord 帳號登入，管理你擁有「管理伺服器」權限的伺服器設定。</p>
              <a class="btn filled" href="/login">{icon("login")}使用 Discord 登入</a>
            </section>""")

        managed, invitable = await self.list_guilds(sess)
        cards = "".join(f"""
            <a class="card guild-card" href="/guild/{g.id}">
              {avatar(g.icon.url if g.icon else None, g.name)}
              <span class="title-m">{e(g.name)}</span>
              <span class="btn tonal sm">{icon("settings")}管理</span>
            </a>""" for g in managed) or '<p class="supporting">沒有可以管理的伺服器。</p>'

        invites = ""
        if invitable:
            invites = '<h2 class="title-l section-gap">Bot 尚未加入的伺服器</h2><div class="grid">' + "".join(f"""
                <a class="card guild-card outlined" href="{e(self.invite_url(g['id']))}" target="_blank" rel="noopener">
                  {avatar(f"https://cdn.discordapp.com/icons/{g['id']}/{g['icon']}.png?size=128" if g.get('icon') else None, g['name'])}
                  <span class="title-m">{e(g['name'])}</span>
                  <span class="btn outlined sm">{icon("add")}邀請 Bot</span>
                </a>""" for g in invitable) + "</div>"

        return self.page("選擇伺服器", f"""
            <h1 class="headline">選擇伺服器</h1>
            <p class="supporting">選擇要管理的伺服器。</p>
            <div class="grid">{cards}</div>
            {invites}""", sess)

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
            "guilds": [{"id": g["id"], "name": g["name"], "icon": g.get("icon"), "permissions": g.get("permissions", 0)}
                       for g in guilds] if isinstance(guilds, list) else [],
            "csrf": secrets.token_urlsafe(24),
            "expires": time.time() + SESSION_TTL,
        }
        log.info("網頁後台登入：%s (%s)", self.sessions[token]["user"]["name"], user["id"])

        resp = redirect("/")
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
        m_detail = f"已開啟：{'、'.join(on_events)}" if on_events else "還沒開啟任何訊息"

        echo_on, emoji, channels = self.echo_effective(guild.id)
        echo_detail = f"觸發表情：{e(emoji) if emoji else '任何表情'}　·　{f'{len(channels)} 個頻道' if channels else '所有頻道'}"

        status = {
            "members": (bool(on_events), e(m_detail)),
            "echo": (echo_on, echo_detail),
        }
        cards = ""
        for key, ic, label, desc in SECTIONS[1:]:
            if key not in status:
                continue
            on, detail = status[key]
            chip = (f'<span class="chip status on">{icon("check_circle")}已啟用</span>' if on
                    else f'<span class="chip status">{icon("radio_button_unchecked")}未啟用</span>')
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
          <p class="supporting">{e(SECTIONS[1][3])}</p></div>
        </div>
        <nav class="tabs" aria-label="事件">{tabs}</nav>
        {warnings}
        <div class="two-col">
          <form method="post" action="{base}" id="event-form" class="col-main">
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
              <button class="btn filled">{icon("save")}儲存設定</button>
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
        return await self.guild_page(request, sess, guild, "members", body, extra_js=MEMBERS_JS)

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
          <p class="supporting">{e(SECTIONS[2][3])}</p></div>
        </div>
        <form method="post" action="/guild/{guild.id}/echo" id="echo-form">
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
          <button class="btn filled" form="echo-form">{icon("save")}儲存設定</button>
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
          <p class="supporting">{e(SECTIONS[3][3])}</p></div>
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
        guild, _ = await self.manageable_guild(request, sess)
        disabled = settings.get_disabled_commands(guild.id)

        rows = ""
        for cmd in self.command_list():
            subs = "".join(f'<span class="sub-cmd">{e(sub)}</span>' for sub in cmd["subcommands"])
            rows += f"""
            <label class="list-row cmd-row">
              <div class="list-icon slash">/</div>
              <div class="list-text"><div class="title-s">/{e(cmd["name"])}</div>
                <div class="body-s supporting">{e(cmd["description"])}</div>
                {f'<div class="sub-cmds">{subs}</div>' if subs else ""}</div>
              <input type="checkbox" class="switch" name="enabled" value="{e(cmd["name"])}" role="switch"
                     aria-label="啟用 /{e(cmd["name"])}"{"" if cmd["name"] in disabled else " checked"}>
            </label>"""
        if not rows:
            rows = f'<div class="empty">{icon("inbox")}<span>沒有斜線指令</span></div>'

        body = f"""
        <div class="page-head">
          <div class="head-icon">{icon("settings")}</div>
          <div><h1 class="headline">機器人設定</h1>
          <p class="supporting">{e(SECTIONS[4][3])}</p></div>
        </div>
        <form method="post" action="/guild/{guild.id}/bot" id="bot-form">
          <input type="hidden" name="csrf" value="{sess["csrf"]}">
          <section class="card">
            <h2 class="title-m">斜線指令</h2>
            <p class="body-m supporting">關閉的指令會從這個伺服器的指令列表中移除，其他伺服器不受影響。
            這些指令原本就只有管理員看得到。</p>
            <div class="list cmd-list">{rows}</div>
            <p class="body-s supporting note">{icon("info")}停用指令只會讓指令無法使用，功能本身不受影響。
            例如停用 /歡迎 後，新成員歡迎詞仍會照「新成員歡迎詞」頁的設定發送。</p>
          </section>
        </form>
        <div class="actions">
          <button class="btn filled" form="bot-form">{icon("save")}儲存設定</button>
        </div>"""
        return await self.guild_page(request, sess, guild, "bot", body)

    async def bot_save(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)

        all_names = {c["name"] for c in self.command_list()}
        enabled = {str(v) for v in form.getall("enabled", [])}
        disabled = all_names - enabled
        if disabled == settings.get_disabled_commands(guild.id):
            raise web.HTTPFound(f"/guild/{guild.id}/bot?msg=saved")

        settings.set_disabled_commands(guild.id, disabled)
        log.info("%s 在網頁後台更新了 %s 的指令設定（停用：%s）", member, guild.name, "、".join(sorted(disabled)) or "無")
        ok = await self.sync_commands(guild) if self.sync_commands else True
        raise web.HTTPFound(f"/guild/{guild.id}/bot?msg={'commands_saved' if ok else 'sync_failed'}")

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
            web.get("/guild/{guild_id}/bot", self.bot_page),
            web.post("/guild/{guild_id}/bot", self.bot_save),
        ])
        return app


async def start_dashboard(dashboard: Dashboard, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(dashboard.make_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("網頁後台已啟動：%s（監聽 %s:%s）", dashboard.base_url, host, port)
    return runner


# Material Design 3 色彩（以 Discord 藍紫色為種子色產生的色調），淺色 / 深色跟著系統切換
CSS = """
:root {
  color-scheme: light dark;
  --primary:#4355b9; --on-primary:#fff; --primary-container:#dee0ff; --on-primary-container:#00105c;
  --secondary-container:#e0e1f9; --on-secondary-container:#191a2c;
  --tertiary-container:#c8f0d0; --on-tertiary-container:#0a3818;
  --surface:#fbf8ff; --surface-dim:#dbd9e0; --surface-container-low:#f5f2fa; --surface-container:#efedf4;
  --surface-container-high:#e9e7ef; --surface-container-highest:#e3e1e9;
  --on-surface:#1b1b21; --on-surface-variant:#46464f; --outline:#767680; --outline-variant:#c6c5d0;
  --inverse-surface:#303036; --inverse-on-surface:#f2eff7; --error:#ba1a1a;
  --error-container:#ffdad6; --on-error-container:#410002;
  --discord-bg:#ffffff; --discord-text:#313338; --mention-bg:rgba(88,101,242,.15); --mention-text:#4752c4;
  --dc-embed-bg:#f2f3f5; --dc-muted:#5c5e66; --dc-link:#006ce7; --dc-embed-border:#e1e2e4;
}
@media (prefers-color-scheme: dark) {
  :root {
    --primary:#bac3ff; --on-primary:#0e2386; --primary-container:#293ca0; --on-primary-container:#dee0ff;
    --secondary-container:#424659; --on-secondary-container:#dfe1f9;
    --tertiary-container:#1e5130; --on-tertiary-container:#b4f1c0;
    --surface:#121318; --surface-dim:#121318; --surface-container-low:#1a1b21; --surface-container:#1f1f25;
    --surface-container-high:#292a2f; --surface-container-highest:#34343a;
    --on-surface:#e4e1e9; --on-surface-variant:#c6c5d0; --outline:#90909a; --outline-variant:#46464f;
    --inverse-surface:#e4e1e9; --inverse-on-surface:#303036; --error:#ffb4ab;
    --error-container:#93000a; --on-error-container:#ffdad6;
    --discord-bg:#313338; --discord-text:#dbdee1; --mention-bg:rgba(88,101,242,.3); --mention-text:#c9cdfb;
    --dc-embed-bg:#2b2d31; --dc-muted:#949ba4; --dc-link:#00a8fc; --dc-embed-border:#1e1f22;
  }
}
* { box-sizing:border-box; }
html, body { margin:0; }
body { font-family:Roboto,"Noto Sans TC","Microsoft JhengHei",sans-serif; background:var(--surface); color:var(--on-surface);
       font-size:14px; line-height:20px; letter-spacing:.25px; -webkit-font-smoothing:antialiased; }
a { color:inherit; }
code { font-family:"Roboto Mono",Consolas,monospace; font-size:12px; }
.ms { font-family:"Material Symbols Rounded"; font-weight:normal; font-style:normal; font-size:20px; line-height:1;
      display:inline-block; white-space:nowrap; direction:ltr; -webkit-font-feature-settings:"liga"; font-feature-settings:"liga";
      font-variation-settings:"FILL" 0, "wght" 400, "GRAD" 0, "opsz" 24; flex-shrink:0; }

/* 字級（M3 type scale） */
.display { font-size:36px; line-height:44px; font-weight:400; margin:16px 0 8px; }
.headline { font-size:28px; line-height:36px; font-weight:400; margin:0; }
.title-l { font-size:22px; line-height:28px; font-weight:400; margin:0 0 16px; }
.title-m { font-size:16px; line-height:24px; font-weight:500; letter-spacing:.15px; margin:0; }
.body-m { font-size:14px; line-height:20px; margin:4px 0 0; }
.body-s { font-size:12px; line-height:16px; }
.supporting { color:var(--on-surface-variant); margin:4px 0 0; }
.block { display:block; }
.section-gap { margin-top:32px; }

/* 頂部應用程式列 */
.topbar { position:sticky; top:0; z-index:10; height:64px; display:flex; align-items:center; justify-content:space-between;
          padding:0 16px 0 20px; background:var(--surface); }
.brand { display:flex; align-items:center; gap:12px; text-decoration:none; font-size:22px; line-height:28px; }
.brand-icon { color:var(--primary); font-size:28px; }
.topbar-user { display:flex; align-items:center; gap:8px; }
.topbar-user form { margin:0; }
.topbar-divider { width:1px; height:24px; background:var(--outline-variant); margin:0 8px; }
.avatar { width:32px; height:32px; border-radius:50%; object-fit:cover; }
.user-name { font-weight:500; }

/* 版面：左側導覽抽屜 + 內容 */
.layout { display:flex; align-items:flex-start; }
.drawer { position:sticky; top:64px; width:300px; flex-shrink:0; height:calc(100vh - 64px); overflow-y:auto; padding:12px; }
.content { flex:1; min-width:0; max-width:960px; padding:8px 24px 48px; }
.content.solo { margin:0 auto; padding-top:24px; }

.nav-label { padding:18px 16px 8px; font-size:14px; font-weight:500; color:var(--on-surface-variant); }
.nav-item { display:flex; align-items:center; gap:12px; height:56px; padding:0 24px 0 16px; border-radius:28px;
            text-decoration:none; font-weight:500; color:var(--on-surface-variant); position:relative; overflow:hidden; }
.nav-item:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.nav-item.active { background:var(--secondary-container); color:var(--on-secondary-container); }
.nav-item.active .ms { font-variation-settings:"FILL" 1, "wght" 400, "GRAD" 0, "opsz" 24; }

/* 伺服器切換 */
.guild-switch { position:relative; }
.guild-switch summary { list-style:none; display:flex; align-items:center; gap:12px; padding:10px 12px 10px 10px; cursor:pointer;
                        border-radius:16px; background:var(--surface-container-high); }
.guild-switch summary::-webkit-details-marker { display:none; }
.guild-switch summary:hover { background:var(--surface-container-highest); }
.gs-name { flex:1; min-width:0; font-weight:500; font-size:16px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.switch-menu { position:absolute; left:0; right:0; top:calc(100% + 4px); z-index:5; padding:8px 0; border-radius:4px;
               background:var(--surface-container); box-shadow:0 2px 6px 2px rgba(0,0,0,.15), 0 1px 2px rgba(0,0,0,.3);
               max-height:60vh; overflow-y:auto; }
.switch-item { display:flex; align-items:center; gap:12px; height:48px; padding:0 12px; text-decoration:none; }
.switch-item .si-name { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.switch-item > .ms { color:var(--primary); }
.switch-item:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.switch-item.current { background:color-mix(in srgb, var(--primary) 12%, transparent); }
.switch-item.all { border-top:1px solid var(--outline-variant); margin-top:8px; }
.si-icon { width:32px; height:32px; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;
           color:var(--on-surface-variant); }

/* 伺服器圖示 */
.gicon { width:64px; height:64px; border-radius:50%; object-fit:cover; background:var(--primary-container);
         color:var(--on-primary-container); display:inline-flex; align-items:center; justify-content:center; font-size:24px; flex-shrink:0; }
.gicon.sm { width:32px; height:32px; font-size:14px; }
.gicon.lg { width:72px; height:72px; font-size:28px; }

/* 卡片 */
.card { background:var(--surface-container-low); border-radius:12px; padding:24px; margin-bottom:16px;
        box-shadow:0 1px 2px rgba(0,0,0,.3), 0 1px 3px 1px rgba(0,0,0,.15); }
.card h2 { margin-bottom:16px; }
.card.outlined { background:var(--surface); box-shadow:none; border:1px solid var(--outline-variant); }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(200px,1fr)); gap:16px; }
.grid.features { grid-template-columns:repeat(auto-fill,minmax(280px,1fr)); }
.guild-card { display:flex; flex-direction:column; align-items:center; gap:12px; text-align:center; text-decoration:none;
              margin:0; transition:box-shadow .2s; }
.guild-card:hover { box-shadow:0 1px 2px rgba(0,0,0,.3), 0 2px 6px 2px rgba(0,0,0,.15); }
.guild-card .title-m { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:100%; }
.hero { max-width:440px; margin:72px auto; text-align:center; padding:40px 32px; }
.hero-icon { width:72px; height:72px; margin:0 auto; border-radius:24px; display:flex; align-items:center; justify-content:center;
             background:var(--primary-container); color:var(--on-primary-container); }
.hero-icon .ms { font-size:40px; }
.hero .btn { margin-top:28px; }

.page-head { display:flex; align-items:center; gap:20px; margin:16px 0 24px; }
.head-icon { width:56px; height:56px; border-radius:16px; display:flex; align-items:center; justify-content:center; flex-shrink:0;
             background:var(--primary-container); color:var(--on-primary-container); }
.head-icon .ms { font-size:28px; }

.feature { display:flex; flex-direction:column; margin:0; }
.feature h2 { margin:16px 0 0; }
.feature-icon { width:48px; height:48px; border-radius:12px; display:flex; align-items:center; justify-content:center;
                background:var(--secondary-container); color:var(--on-secondary-container); }
.feature-icon .ms { font-size:26px; }
.detail { color:var(--on-surface-variant); margin:12px 0 0; flex:1; }
.feature-foot { display:flex; align-items:center; justify-content:space-between; margin-top:20px; }

/* 按鈕 */
.btn { display:inline-flex; align-items:center; justify-content:center; gap:8px; height:40px; padding:0 24px 0 16px;
       border-radius:20px; border:0; font:inherit; font-weight:500; letter-spacing:.1px; cursor:pointer; text-decoration:none;
       position:relative; overflow:hidden; transition:box-shadow .2s; white-space:nowrap; flex-shrink:0; }
.btn .ms { font-size:18px; }
.btn::after { content:""; position:absolute; inset:0; background:currentColor; opacity:0; transition:opacity .15s; }
.btn:hover::after { opacity:.08; } .btn:active::after { opacity:.12; }
.btn.filled { background:var(--primary); color:var(--on-primary); }
.btn.filled:hover { box-shadow:0 1px 2px rgba(0,0,0,.3), 0 1px 3px 1px rgba(0,0,0,.15); }
.btn.tonal { background:var(--secondary-container); color:var(--on-secondary-container); }
.btn.outlined { background:transparent; color:var(--primary); border:1px solid var(--outline); }
.btn.text { background:transparent; color:var(--primary); padding:0 12px; }
.btn.sm { height:36px; padding:0 16px 0 12px; font-size:14px; }
.icon-btn { width:40px; height:40px; border-radius:50%; border:0; background:transparent; color:var(--on-surface-variant);
            display:inline-flex; align-items:center; justify-content:center; cursor:pointer; }
.icon-btn:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.actions { display:flex; gap:12px; flex-wrap:wrap; margin-top:8px; }
.actions form { margin:0; }
.row-between { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; margin-bottom:16px; }
.row-between h2 { margin:0; }

/* 文字欄位（M3 outlined text field） */
.field { margin-bottom:20px; position:relative; }
.field label { display:block; font-size:12px; line-height:16px; font-weight:500; color:var(--on-surface-variant); margin:0 0 6px 4px; }
.field:focus-within label { color:var(--primary); }
select, textarea, input[type=text], .field input { display:block; width:100%; padding:14px 16px; font:inherit; font-size:16px; line-height:24px;
  color:var(--on-surface); background:transparent; border:1px solid var(--outline); border-radius:4px; outline:none; }
select { background:var(--surface-container-low); }
select:hover, textarea:hover, .field input:hover { border-color:var(--on-surface); }
select:focus, textarea:focus, .field input:focus { border-color:var(--primary); box-shadow:inset 0 0 0 1px var(--primary); }
textarea { resize:vertical; min-height:120px; }
.helper { display:block; font-size:12px; line-height:16px; color:var(--on-surface-variant); margin:6px 16px 0; }
.card > .helper { margin:0 0 8px; }

/* 開關（M3 switch） */
.switch-row { display:flex; align-items:center; justify-content:space-between; gap:16px; cursor:pointer; }
.switch { appearance:none; -webkit-appearance:none; position:relative; flex-shrink:0; width:52px; height:32px; margin:0;
          border-radius:16px; border:2px solid var(--outline); background:var(--surface-container-highest); cursor:pointer;
          transition:background .2s, border-color .2s; }
.switch::before { content:""; position:absolute; top:50%; left:6px; width:16px; height:16px; border-radius:50%;
                  background:var(--outline); transform:translateY(-50%); transition:all .2s cubic-bezier(.2,0,0,1); }
.switch:checked { background:var(--primary); border-color:var(--primary); }
.switch:checked::before { left:22px; width:24px; height:24px; background:var(--on-primary); }
.switch:focus-visible { outline:2px solid var(--primary); outline-offset:2px; }

/* 標籤（M3 chips） */
.chips { display:flex; flex-wrap:wrap; gap:8px; }
.chip { display:inline-flex; align-items:center; gap:8px; height:32px; padding:0 16px 0 8px; border-radius:8px;
        border:1px solid var(--outline); background:transparent; color:var(--on-surface); font:inherit; font-weight:500; }
.chip .ms { font-size:18px; color:var(--primary); }
.chip.assist { cursor:pointer; }
.chip.assist:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.chip.status { border-color:var(--outline-variant); color:var(--on-surface-variant); padding:0 12px 0 8px; }
.chip.status .ms { color:inherit; }
.chip.status.on { border-color:transparent; background:var(--tertiary-container); color:var(--on-tertiary-container); }

/* 表情選擇 */
.emojis { display:flex; flex-wrap:wrap; gap:4px; margin-top:8px; }
.emoji { width:44px; height:44px; padding:0; display:flex; align-items:center; justify-content:center; background:transparent;
         border:0; border-radius:50%; cursor:pointer; }
.emoji:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.emoji.selected { background:var(--secondary-container); }
.emoji img { width:28px; height:28px; object-fit:contain; }

/* 核取方塊（M3 checkbox） */
.checks { display:grid; grid-template-columns:repeat(auto-fill,minmax(240px,1fr)); gap:0 8px; }
.check { display:flex; align-items:center; gap:4px; min-height:40px; cursor:pointer; border-radius:20px; padding-right:12px; }
.check:hover { background:color-mix(in srgb, var(--on-surface) 5%, transparent); }
.check input { appearance:none; -webkit-appearance:none; width:40px; height:40px; margin:0; flex-shrink:0; position:relative; cursor:pointer; }
.check input::before { content:""; position:absolute; inset:11px; border:2px solid var(--on-surface-variant); border-radius:2px; }
.check input:checked::before { background:var(--primary); border-color:var(--primary); }
.check input:checked::after { content:""; position:absolute; left:16px; top:13px; width:6px; height:11px;
                              border:solid var(--on-primary); border-width:0 2px 2px 0; transform:rotate(45deg); }

/* 預覽（Discord 訊息樣式） */
.preview { display:flex; gap:16px; padding:16px; border-radius:8px; background:var(--discord-bg); color:var(--discord-text); }
.preview .avatar { width:40px; height:40px; }
.preview-name { font-weight:500; color:var(--discord-text); margin-bottom:2px; }
.bot-tag { background:#5865f2; color:#fff; font-size:10px; font-weight:700; padding:1px 4px; border-radius:3px; margin-left:4px; vertical-align:1px; }
.preview-text { white-space:pre-wrap; word-break:break-word; font-size:15px; line-height:22px; }
.preview-text .mention { background:var(--mention-bg); color:var(--mention-text); border-radius:3px; padding:0 2px; font-weight:500; }

/* 清單、統計、錯誤 */
.title-s { font-size:14px; line-height:20px; font-weight:500; letter-spacing:.1px; }
.list-row { display:flex; align-items:center; gap:16px; padding:8px 0; border-top:1px solid var(--outline-variant); }
.list-row:first-child { border-top:0; }
.list-row form { margin:0; }
.list-icon { width:40px; height:40px; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;
             background:var(--secondary-container); color:var(--on-secondary-container); }
.list-text { flex:1; min-width:0; }
.list-text > div { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.empty { display:flex; align-items:center; gap:12px; padding:16px 0; color:var(--on-surface-variant); }
.stat { display:flex; align-items:baseline; gap:8px; }
.stat-num { font-size:32px; line-height:40px; color:var(--primary); }
.btn.danger, .icon-btn.danger { color:var(--error); }
.btn.outlined.danger { border-color:var(--error); }
.icon-btn.danger:hover { background:color-mix(in srgb, var(--error) 10%, transparent); }
.error-card { display:flex; gap:16px; align-items:flex-start; background:var(--error-container); color:var(--on-error-container); box-shadow:none; }
.error-card .ms { font-size:24px; }
.error-card p { margin:4px 0 0; }

/* 指令列表 */
.cmd-row { cursor:pointer; padding:12px 0; }
.list-icon.slash { font-family:"Roboto Mono",Consolas,monospace; font-size:20px; font-weight:700; }
.sub-cmds { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; white-space:normal !important; }
.sub-cmd { font-size:12px; line-height:16px; padding:4px 8px; border-radius:8px; border:1px solid var(--outline-variant);
           color:var(--on-surface-variant); }
.cmd-list { margin-top:8px; }
.note { display:flex; gap:8px; align-items:flex-start; margin:16px 0 0; }
.note .ms { font-size:16px; }

/* 成員異動訊息 */
.content:has(.two-col) { max-width:1280px; }
.tabs { display:flex; gap:4px; border-bottom:1px solid var(--outline-variant); margin-bottom:16px; overflow-x:auto; }
.tab { display:flex; align-items:center; gap:8px; padding:0 16px; height:48px; text-decoration:none; font-weight:500;
       color:var(--on-surface-variant); border-bottom:3px solid transparent; white-space:nowrap; }
.tab:hover { background:color-mix(in srgb, var(--on-surface) 8%, transparent); }
.tab.active { color:var(--primary); border-bottom-color:var(--primary); }
.dot { width:8px; height:8px; border-radius:50%; border:1.5px solid var(--outline); }
.dot.on { background:#3ba55d; border-color:#3ba55d; }
.banner { display:flex; gap:12px; align-items:flex-start; padding:12px 16px; border-radius:12px; margin-bottom:16px; }
.banner.warn { background:var(--error-container); color:var(--on-error-container); }
.two-col { display:grid; grid-template-columns:minmax(0,1fr) 400px; gap:24px; align-items:start; }
.col-side { position:sticky; top:80px; max-height:calc(100vh - 96px); overflow-y:auto; }
.preview-sticky h2 { margin:0 0 12px; }
.sub-title { font-size:14px; font-weight:500; margin:24px 0 12px; color:var(--on-surface); }
#embed-editor .sub-title:first-child { margin-top:16px; }
.grid-2 { display:grid; grid-template-columns:1fr 1fr; gap:0 16px; }
.helper.flush { margin:0 0 8px; }
.var-menu { position:absolute; z-index:60; max-height:320px; display:flex; flex-direction:column; padding:8px 0;
  border-radius:12px; background:var(--surface-container); color:var(--on-surface);
  box-shadow:0 2px 6px 2px rgba(0,0,0,.15), 0 1px 2px rgba(0,0,0,.3); }
.var-menu[hidden] { display:none; }
.var-menu-head { display:flex; align-items:center; justify-content:space-between; padding:0 8px 4px 16px;
  font-size:12px; line-height:16px; color:var(--on-surface-variant); }
.var-menu .var-search { margin:0 12px 8px; width:auto; padding:8px 12px; font-size:14px; line-height:20px; }
.var-menu .var-search[hidden] { display:none; }
.var-list { overflow-y:auto; }
.var-item { display:flex; flex-direction:column; align-items:flex-start; gap:2px; width:100%; padding:8px 16px;
  border:0; background:none; color:inherit; font:inherit; text-align:left; cursor:pointer; }
.var-item code { font-size:14px; font-weight:600; color:var(--on-surface); background:none; padding:0; }
.var-item span { font-size:12px; line-height:16px; color:var(--on-surface-variant); }
.var-item:hover, .var-item:focus-visible { background:color-mix(in srgb, var(--on-surface) 8%, transparent); outline:none; }
.var-empty { padding:8px 16px; font-size:14px; color:var(--on-surface-variant); }
.switch-row.compact { margin-top:4px; }
.swatches { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.swatch { width:32px; height:32px; border-radius:50%; border:2px solid transparent; cursor:pointer; padding:0;
          display:inline-flex; align-items:center; justify-content:center; box-shadow:inset 0 0 0 1px rgba(0,0,0,.15); }
.swatch.selected { border-color:var(--on-surface); box-shadow:0 0 0 2px var(--surface-container-low) inset; }
.swatch.none, .swatch.custom { background:var(--surface-container-highest); color:var(--on-surface-variant); position:relative; }
.swatch.custom input { position:absolute; inset:0; opacity:0; cursor:pointer; }
#color-label { margin-left:4px; color:var(--on-surface-variant); }
.field-item { border:1px solid var(--outline-variant); border-radius:12px; padding:8px 16px 0; margin-bottom:12px; }
.field-head { display:flex; align-items:center; gap:12px; margin-bottom:8px; }
.field-head .spacer { flex:1; }
.check-inline { display:flex; align-items:center; gap:6px; font-size:14px; cursor:pointer; color:var(--on-surface-variant); }
.icon-btn.sm { width:32px; height:32px; }
.icon-btn.sm .ms { font-size:18px; }
.btn:disabled { opacity:.38; cursor:default; }

/* Discord 訊息預覽 */
.dc-preview { background:var(--discord-bg); color:var(--discord-text); border-radius:8px; padding:16px; font-size:15px; line-height:22px; }
.dc-msg { display:flex; gap:16px; }
.dc-avatar { width:40px; height:40px; flex-shrink:0; }
.dc-body { flex:1; min-width:0; }
.dc-head { display:flex; align-items:center; gap:6px; }
.dc-name { font-weight:500; }
.dc-time { font-size:12px; color:var(--dc-muted); }
.dc-content { white-space:pre-wrap; word-break:break-word; }
.dc-empty { color:var(--dc-muted); font-style:italic; }
.mention { background:var(--mention-bg); color:var(--mention-text); border-radius:3px; padding:0 2px; font-weight:500; }
.dc-embed { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:16px; margin-top:4px; padding:12px 16px 16px 12px;
            background:var(--dc-embed-bg); border-left:4px solid; border-radius:4px; max-width:432px; }
.dc-embed-main { min-width:0; display:flex; flex-direction:column; gap:8px; }
.dc-author { display:flex; align-items:center; gap:8px; font-size:14px; font-weight:500; }
.dc-author-icon { width:24px; height:24px; border-radius:50%; object-fit:cover; }
.dc-title { font-weight:700; font-size:16px; }
.dc-link { color:var(--dc-link); }
.dc-desc, .dc-field-value { font-size:14px; line-height:18px; white-space:pre-wrap; word-break:break-word; }
.dc-fields { display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:8px; }
.dc-field { grid-column:1 / -1; }
.dc-field.inline { grid-column:auto; }
.dc-field-name { font-size:14px; font-weight:700; margin-bottom:2px; }
.dc-thumb { width:80px; height:80px; border-radius:4px; object-fit:cover; }
.dc-image { max-width:100%; border-radius:4px; }
.dc-footer { display:flex; align-items:center; gap:8px; font-size:12px; color:var(--dc-muted); }
.dc-footer-icon { width:20px; height:20px; border-radius:50%; }
@media (max-width: 1100px) {
  .two-col { grid-template-columns:1fr; }
  .col-side { position:static; max-height:none; }
}
@media (max-width: 600px) { .grid-2 { grid-template-columns:1fr; } }

/* Snackbar */
.snackbar { position:fixed; left:24px; bottom:24px; z-index:20; min-height:48px; display:flex; align-items:center; padding:14px 16px;
            border-radius:4px; background:var(--inverse-surface); color:var(--inverse-on-surface);
            box-shadow:0 4px 8px 3px rgba(0,0,0,.15), 0 1px 3px rgba(0,0,0,.3); animation:snack-in .25s cubic-bezier(.2,0,0,1); }
.snackbar.hide { opacity:0; transform:translateY(16px); transition:all .3s; }
@keyframes snack-in { from { opacity:0; transform:translateY(16px); } }

/* 手機：導覽抽屜改成頁面上方 */
@media (max-width: 840px) {
  .layout { display:block; }
  .drawer { position:static; width:auto; height:auto; padding:8px 16px; display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  .guild-switch { width:100%; }
  .nav-label { display:none; }
  .nav-item { height:40px; padding:0 16px 0 12px; border-radius:20px; border:1px solid var(--outline-variant); }
  .nav-item.active { border-color:transparent; }
  .content { padding:8px 16px 48px; }
  .user-name { display:none; }
  .all-guilds span { display:none; }
  .all-guilds { padding:0 10px; }
}
"""

JS = """
// 點選自訂表情
const emojiInput = document.getElementById('echo_emoji');
function markEmoji() {
  document.querySelectorAll('.emoji').forEach(b => b.classList.toggle('selected', emojiInput && b.dataset.name === emojiInput.value));
}
document.querySelectorAll('.emoji').forEach(b => b.addEventListener('click', () => { emojiInput.value = b.dataset.name; markEmoji(); }));
if (emojiInput) { emojiInput.addEventListener('input', markEmoji); markEmoji(); }

// 全部取消勾選
const clr = document.getElementById('clear-channels');
if (clr) clr.addEventListener('click', () => document.querySelectorAll('input[name=echo_channels]').forEach(c => c.checked = false));

// 刪除前確認
document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', ev => {
  if (!confirm(f.dataset.confirm)) ev.preventDefault();
}));
document.querySelectorAll('button[data-confirm]').forEach(b => b.addEventListener('click', ev => {
  if (!confirm(b.dataset.confirm)) ev.preventDefault();
}));

// 伺服器切換選單：點外面關閉
document.addEventListener('click', ev => {
  document.querySelectorAll('details.guild-switch[open]').forEach(d => { if (!d.contains(ev.target)) d.open = false; });
});

// Snackbar 4 秒後自動消失，並把網址上的 ?msg= 拿掉（重新整理不會再跳出）
const sb = document.querySelector('.snackbar');
if (sb) {
  setTimeout(() => { sb.classList.add('hide'); setTimeout(() => sb.remove(), 400); }, 4000);
  history.replaceState(null, '', location.pathname);
}
"""

# 成員異動訊息頁：變數插入、Embed 編輯器、即時預覽（全部用 textContent 組裝，不會執行任何 HTML）
MEMBERS_JS = r"""
(() => {
const form = document.getElementById('event-form');
if (!form) return;
const data = JSON.parse(document.getElementById('preview-data').textContent);
const $ = id => document.getElementById(id);
const val = id => ($(id) || {}).value || '';

// ── 插入可用參數：點選輸入框時在下方顯示選單，點選參數就插入到游標位置 ──
const menu = document.createElement('div');
menu.className = 'var-menu'; menu.hidden = true;
menu.setAttribute('role', 'dialog'); menu.setAttribute('aria-label', '插入可用參數');
menu.innerHTML = '<div class="var-menu-head"><span>插入可用參數</span>' +
  '<button type="button" class="icon-btn sm" data-close aria-label="關閉"><span class="ms">close</span></button></div>' +
  '<input type="text" class="var-search" placeholder="搜尋參數" aria-label="搜尋參數" autocomplete="off">' +
  '<div class="var-list" role="listbox"></div>';
document.body.append(menu);
const search = menu.querySelector('.var-search'), list = menu.querySelector('.var-list');
let target = null, closedFor = null;

function fillList() {
  const q = search.value.trim().toLowerCase();
  list.replaceChildren();
  for (const [key, desc] of data.menu[target.dataset.vars] || []) {
    if (q && !key.toLowerCase().includes(q) && !desc.toLowerCase().includes(q)) continue;
    const item = document.createElement('button');
    item.type = 'button'; item.className = 'var-item'; item.setAttribute('role', 'option'); item.dataset.key = key;
    const code = document.createElement('code'); code.textContent = key;
    const span = document.createElement('span'); span.textContent = desc;
    item.append(code, span); list.append(item);
  }
  if (!list.children.length) {
    const none = document.createElement('div'); none.className = 'var-empty'; none.textContent = '找不到符合的參數';
    list.append(none);
  }
}
function place() {
  const r = target.getBoundingClientRect();
  menu.style.width = Math.max(r.width, 260) + 'px';
  const left = Math.min(r.left, document.documentElement.clientWidth - menu.offsetWidth - 8);
  menu.style.left = (Math.max(8, left) + scrollX) + 'px';
  const below = r.bottom + 4, h = menu.offsetHeight;
  const top = below + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : below;
  menu.style.top = (top + scrollY) + 'px';
}
function openMenu(t) {
  if (target !== t) search.value = '';
  target = t; closedFor = null;
  search.hidden = t.dataset.vars === 'url';  // 網址參數只有兩個，不用搜尋
  fillList(); menu.hidden = false; place();
}
function closeMenu() { menu.hidden = true; closedFor = target; }
function insert(key) {
  const t = target, end = t.selectionEnd ?? t.value.length;
  t.focus(); t.setRangeText(key, t.selectionStart ?? end, end, 'end');
  t.dispatchEvent(new Event('input', { bubbles: true }));
  closeMenu();
}
form.addEventListener('focusin', ev => {
  const t = ev.target.closest('.var-target');
  if (t && t !== closedFor) openMenu(t);
});
form.addEventListener('click', ev => {  // 關掉之後再點一次同一個輸入框，可以重新打開
  const t = ev.target.closest('.var-target');
  if (t && menu.hidden) openMenu(t);
});
// 按住選單時不讓輸入框失去游標位置
menu.addEventListener('mousedown', ev => { if (ev.target !== search) ev.preventDefault(); });
menu.addEventListener('click', ev => {
  const item = ev.target.closest('.var-item');
  if (item) insert(item.dataset.key);
  else if (ev.target.closest('[data-close]')) { closeMenu(); target.focus(); }
});
search.addEventListener('input', () => { fillList(); place(); });
search.addEventListener('keydown', ev => {
  if (ev.key === 'Enter') { ev.preventDefault(); const first = list.querySelector('.var-item'); if (first) insert(first.dataset.key); }
  if (ev.key === 'ArrowDown') { ev.preventDefault(); list.querySelector('.var-item')?.focus(); }
});
list.addEventListener('keydown', ev => {
  const items = [...list.querySelectorAll('.var-item')], i = items.indexOf(document.activeElement);
  if (ev.key === 'ArrowDown') { ev.preventDefault(); items[Math.min(i + 1, items.length - 1)]?.focus(); }
  if (ev.key === 'ArrowUp') { ev.preventDefault(); (i > 0 ? items[i - 1] : search.hidden ? items[0] : search).focus(); }
});
document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape' && !menu.hidden) { closeMenu(); target.focus(); }
});
// 點到輸入框和選單以外的地方，或游標移到其他欄位時關閉
document.addEventListener('focusin', ev => {
  if (!menu.hidden && !menu.contains(ev.target) && !ev.target.closest?.('.var-target')) menu.hidden = true;
});
document.addEventListener('mousedown', ev => {
  if (!menu.hidden && !menu.contains(ev.target) && ev.target !== target) menu.hidden = true;
});
addEventListener('resize', () => { if (!menu.hidden) place(); });
addEventListener('scroll', () => { if (!menu.hidden) place(); }, { passive: true });

// Embed 開關
const embedOn = $('f_embed_enabled'), editor = $('embed-editor');
const syncEditor = () => { editor.hidden = !embedOn.checked; };
embedOn.addEventListener('change', syncEditor); syncEditor();

// 顏色
function setColor(c) {
  $('f_color').value = c; $('color-label').textContent = c || '未設定';
  if (c) $('f_color_picker').value = c;
  document.querySelectorAll('.swatch[data-color]').forEach(s => s.classList.toggle('selected', s.dataset.color.toLowerCase() === c.toLowerCase()));
  render();
}
document.querySelectorAll('.swatch[data-color]').forEach(s => s.addEventListener('click', () => setColor(s.dataset.color)));
$('f_color_picker').addEventListener('input', ev => setColor(ev.target.value.toUpperCase()));

// 欄位：新增 / 移除 / 排序 / 並排
const fields = $('fields');
function renumber() {
  fields.querySelectorAll('.field-label').forEach((l, i) => l.textContent = '欄位 ' + (i + 1));
  $('add-field').disabled = fields.children.length >= 25;
}
$('add-field').addEventListener('click', () => {
  fields.append($('field-template').content.firstElementChild.cloneNode(true)); renumber(); render();
});
fields.addEventListener('click', ev => {
  const item = ev.target.closest('.field-item'); if (!item) return;
  const mv = ev.target.closest('[data-move]');
  if (mv) {
    const sib = mv.dataset.move === '-1' ? item.previousElementSibling : item.nextElementSibling;
    if (sib) mv.dataset.move === '-1' ? fields.insertBefore(item, sib) : fields.insertBefore(sib, item);
  } else if (ev.target.closest('[data-remove]')) item.remove();
  renumber(); render();
});
fields.addEventListener('change', ev => {
  if (ev.target.classList.contains('inline-toggle'))
    ev.target.closest('.field-item').querySelector('input[name=field_inline]').value = ev.target.checked ? '1' : '0';
});
renumber();

// ── 預覽 ──
const V = data.vars, MENTION = data.names;
const OPEN = '', CLOSE = '';
const sub = text => (text || '').replace(/\{[a-z_]+\}/g, m => m in MENTION ? OPEN + MENTION[m] + CLOSE : (m in V ? V[m] : m));
const url = text => { const u = sub(text).trim(); return /^https?:\/\/\S+$/.test(u) ? u : ''; };
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const img = (src, cls) => { const i = el('img', cls); i.src = src; i.alt = ''; return i; };
function rich(node, text) {
  for (const part of sub(text).split(/(\*\*[^*]+?\*\*)/)) {
    let target = node, s = part;
    if (/^\*\*[^*]+?\*\*$/.test(part)) { target = el('strong'); node.append(target); s = part.slice(2, -2); }
    for (const seg of s.split(new RegExp('(' + OPEN + '[^' + CLOSE + ']*' + CLOSE + ')'))) {
      if (seg.startsWith(OPEN)) target.append(el('span', 'mention', seg.slice(1, -1)));
      else if (seg) target.append(seg);
    }
  }
  return node;
}
const now = () => '今天 ' + new Date().toLocaleTimeString('zh-TW', {hour: 'numeric', minute: '2-digit'});

function buildEmbed() {
  const title = sub(val('f_title')).trim(), desc = val('f_description').trim();
  const author = sub(val('f_author_name')).trim(), footer = sub(val('f_footer_text')).trim();
  const thumb = url(val('f_thumbnail')), image = url(val('f_image')), footIcon = url(val('f_footer_icon'));
  const items = [...fields.querySelectorAll('.field-item')].map(f => ({
    name: f.querySelector('[name=field_name]').value.trim(), value: f.querySelector('[name=field_value]').value.trim(),
    inline: f.querySelector('.inline-toggle').checked })).filter(f => f.name || f.value);
  if (!(title || desc || author || footer || thumb || image || items.length)) return null;

  const box = el('div', 'dc-embed');
  box.style.borderLeftColor = val('f_color') || 'var(--dc-embed-border)';
  const main = el('div', 'dc-embed-main');
  if (author) {
    const row = el('div', 'dc-author'), ai = url(val('f_author_icon'));
    if (ai) row.append(img(ai, 'dc-author-icon'));
    row.append(el('span', url(val('f_author_url')) ? 'dc-link' : '', author));
    main.append(row);
  }
  if (title) main.append(el('div', 'dc-title' + (url(val('f_url')) ? ' dc-link' : ''), title));
  if (desc) main.append(rich(el('div', 'dc-desc'), desc));
  if (items.length) {
    const grid = el('div', 'dc-fields');
    for (const f of items) {
      const cell = el('div', 'dc-field' + (f.inline ? ' inline' : ''));
      cell.append(rich(el('div', 'dc-field-name'), f.name || '​'), rich(el('div', 'dc-field-value'), f.value || '​'));
      grid.append(cell);
    }
    main.append(grid);
  }
  if (image) main.append(img(image, 'dc-image'));
  const ts = $('f_timestamp').checked;
  if (footer || footIcon || ts) {
    const row = el('div', 'dc-footer');
    if (footIcon) row.append(img(footIcon, 'dc-footer-icon'));
    row.append(el('span', '', [footer, ts ? now() : ''].filter(Boolean).join(' • ')));
    main.append(row);
  }
  box.append(main);
  if (thumb) box.append(img(thumb, 'dc-thumb'));
  return box;
}

function render() {
  const root = $('dc-preview'); root.textContent = '';
  const msg = el('div', 'dc-msg');
  msg.append(img(data.bot.avatar, 'avatar dc-avatar'));
  const body = el('div', 'dc-body');
  const head = el('div', 'dc-head');
  head.append(el('span', 'dc-name', data.bot.name), el('span', 'bot-tag', 'APP'), el('span', 'dc-time', now()));
  body.append(head);
  const content = val('f_content').trim();
  if (content) body.append(rich(el('div', 'dc-content'), content));
  const embed = embedOn.checked ? buildEmbed() : null;
  if (embed) body.append(embed);
  if (!content && !embed) body.append(el('div', 'dc-empty', '（沒有內容，這則訊息不會發送）'));
  msg.append(body); root.append(msg);
}
form.addEventListener('input', render);
form.addEventListener('change', render);
setColor(val('f_color'));  // 會順便畫出第一次的預覽
})();
"""
