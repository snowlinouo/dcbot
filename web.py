"""
網頁後台：用 Discord 帳號登入（OAuth2），管理 Bot 所在伺服器的設定。

- 只有在該伺服器擁有「管理伺服器」或「管理員」權限的成員才能修改設定。
  權限每次都以 Bot 看到的即時成員資料檢查，不是只看登入當下的資料。
- 跟 Bot 跑在同一個程式裡（discord.py 本身就附帶 aiohttp），不需要另外啟動。
- 登入狀態存在記憶體中，Bot 重開後需要重新登入。
"""

import html
import logging
import secrets
import time
from urllib.parse import urlencode

import aiohttp
import discord
from aiohttp import web

import settings
from welcome import PLACEHOLDERS, send_welcome

log = logging.getLogger("reaction-echo")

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
)

ECHO_CHANNEL_TYPES = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)

e = html.escape


def redirect(url: str) -> web.Response:
    """需要同時設定 cookie 的轉址用這個（回傳 Response，而不是 raise）。"""
    return web.Response(status=302, headers={"Location": url})


class Dashboard:
    def __init__(self, client: discord.Client, *, client_id: str, client_secret: str, base_url: str,
                 default_emoji: str, default_channels: set[int]):
        self.client = client
        self._client_id = client_id
        self.client_secret = client_secret
        self.base_url = base_url.rstrip("/")
        self.redirect_uri = f"{self.base_url}/callback"
        self.secure_cookies = self.base_url.startswith("https://")
        self.default_emoji = default_emoji
        self.default_channels = default_channels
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
        if not secrets.compare_digest(form.get("csrf", ""), sess["csrf"]):
            raise web.HTTPForbidden(text="表單已過期，請重新整理頁面後再試一次。")

    async def get_member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                return None
        return member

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

    def page(self, title: str, body: str, sess: dict | None = None) -> web.Response:
        user_bar = ""
        if sess:
            u = sess["user"]
            user_bar = f"""
            <div class="user">
              <img src="{e(u['avatar_url'])}" alt="">
              <span>{e(u['name'])}</span>
              <form method="post" action="/logout">
                <input type="hidden" name="csrf" value="{sess['csrf']}">
                <button class="link">登出</button>
              </form>
            </div>"""
        return web.Response(content_type="text/html", charset="utf-8", text=f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · 機器人後台</title>
<style>{CSS}</style>
</head>
<body>
<header><a class="brand" href="/">機器人後台</a>{user_bar}</header>
<main>{body}</main>
</body>
</html>""")

    # ───────────── 登入 / 登出 ─────────────

    async def index(self, request: web.Request) -> web.Response:
        sess = self.get_session(request)
        if sess is None:
            return self.page("登入", """
            <section class="card center">
              <h1>機器人後台</h1>
              <p class="muted">用 Discord 帳號登入，管理你擁有「管理伺服器」權限的伺服器設定。</p>
              <a class="btn" href="/login">使用 Discord 登入</a>
            </section>""")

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

        def icon(url: str | None, name: str) -> str:
            if url:
                return f'<img class="icon" src="{e(url)}" alt="">'
            return f'<span class="icon">{e(name[:1])}</span>'

        cards = "".join(f"""
            <a class="guild" href="/guild/{g.id}">
              {icon(g.icon.url if g.icon else None, g.name)}
              <span>{e(g.name)}</span>
            </a>""" for g in managed) or '<p class="muted">沒有可以管理的伺服器。</p>'

        invites = ""
        if invitable:
            invites = '<h2>Bot 尚未加入的伺服器</h2><div class="grid">' + "".join(f"""
                <a class="guild dim" href="{e(self.invite_url(g['id']))}" target="_blank" rel="noopener">
                  {icon(f"https://cdn.discordapp.com/icons/{g['id']}/{g['icon']}.png?size=128" if g.get('icon') else None, g['name'])}
                  <span>{e(g['name'])}</span><small>邀請 Bot</small>
                </a>""" for g in invitable) + "</div>"

        return self.page("選擇伺服器", f"""
            <h1>選擇伺服器</h1>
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

        avatar = (f"https://cdn.discordapp.com/avatars/{user['id']}/{user['avatar']}.png?size=64"
                  if user.get("avatar") else "https://cdn.discordapp.com/embed/avatars/0.png")
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {
            "user": {"id": user["id"], "name": user.get("global_name") or user["username"], "avatar_url": avatar},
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

    # ───────────── 伺服器設定 ─────────────

    async def guild_page(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, _ = await self.manageable_guild(request, sess)
        me = guild.me

        welcome = settings.get_welcome(guild.id) or {}
        w_channel = welcome.get("channel_id")
        w_enabled = welcome.get("enabled", False)
        w_message = welcome.get("message", settings.DEFAULT_WELCOME)

        echo = settings.get_echo(guild.id)
        if echo is None:
            echo_emoji, echo_channels = self.default_emoji, self.default_channels
        else:
            echo_emoji, echo_channels = echo.get("emoji", ""), set(echo.get("channel_ids", []))

        def category_label(ch) -> str:
            return f"{ch.category.name} / " if ch.category else ""

        options = ['<option value="">（請選擇頻道）</option>']
        for ch in guild.text_channels:
            perms = ch.permissions_for(me)
            ok = perms.view_channel and perms.send_messages
            options.append(
                f'<option value="{ch.id}"{" selected" if ch.id == w_channel else ""}{"" if ok else " disabled"}>'
                f'{e(category_label(ch))}#{e(ch.name)}{"" if ok else "（Bot 無法發言）"}</option>')

        echo_boxes = "".join(
            f'<label class="check"><input type="checkbox" name="echo_channels" value="{ch.id}"'
            f'{" checked" if ch.id in echo_channels else ""}> {e(category_label(ch))}#{e(ch.name)}</label>'
            for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES))

        emoji_list = "".join(f'<option value="{e(em.name)}">' for em in guild.emojis)
        custom_emojis = "".join(
            f'<button type="button" class="emoji" data-name="{e(em.name)}" title=":{e(em.name)}:">'
            f'<img src="{e(em.url)}" alt="{e(em.name)}"></button>' for em in guild.emojis[:60])

        placeholder_help = "".join(
            f'<button type="button" class="chip" data-insert="{k}"><code>{k}</code> {v}</button>'
            for k, v in PLACEHOLDERS.items())

        notice = {
            "saved": '<div class="notice ok">✅ 設定已儲存。</div>',
            "tested": '<div class="notice ok">✅ 已在歡迎頻道發送測試歡迎詞（以你自己當作新成員）。</div>',
            "test_failed": '<div class="notice err">發送失敗：Bot 在歡迎頻道沒有發言權限。</div>',
            "no_channel": '<div class="notice err">請先選擇歡迎頻道並儲存。</div>',
        }.get(request.query.get("msg", ""), "")

        icon = f'<img class="icon" src="{e(guild.icon.url)}" alt="">' if guild.icon else ""
        csrf = f'<input type="hidden" name="csrf" value="{sess["csrf"]}">'
        return self.page(guild.name, f"""
        <a class="back" href="/">← 所有伺服器</a>
        <h1 class="guild-title">{icon}{e(guild.name)}</h1>
        {notice}
        <form method="post" action="/guild/{guild.id}">
          {csrf}
          <section class="card">
            <h2>新成員歡迎詞</h2>
            <label class="switch"><input type="checkbox" name="welcome_enabled"{" checked" if w_enabled else ""}> 啟用歡迎詞</label>
            <label>歡迎頻道
              <select name="welcome_channel">{"".join(options)}</select>
            </label>
            <label>歡迎詞
              <textarea name="welcome_message" id="welcome_message" rows="5" maxlength="{settings.WELCOME_MAX_LENGTH}">{e(w_message)}</textarea>
            </label>
            <div class="chips">點一下插入：{placeholder_help}</div>
          </section>

          <section class="card">
            <h2>反應複誦</h2>
            <p class="muted">成員在訊息上按這個表情時，Bot 會用該成員的頭像與暱稱把訊息再發一次。</p>
            <label>觸發表情
              <input name="echo_emoji" id="echo_emoji" list="emoji_list" value="{e(echo_emoji)}" maxlength="100"
                     placeholder="留空 = 任何表情都觸發">
              <datalist id="emoji_list">{emoji_list}</datalist>
            </label>
            <p class="muted small">Unicode 表情直接貼上（例如 ➕）；伺服器自訂表情填名稱或 ID，或點下面的表情。</p>
            <div class="emojis">{custom_emojis}</div>
            <fieldset>
              <legend>只在這些頻道運作（都不勾 = 所有頻道）</legend>
              <div class="checks">{echo_boxes}</div>
            </fieldset>
          </section>

          <div class="actions"><button class="btn">儲存設定</button></div>
        </form>

        <form method="post" action="/guild/{guild.id}/test" class="actions">
          {csrf}
          <button class="btn secondary">在歡迎頻道發送測試歡迎詞</button>
        </form>
        <script>{JS}</script>
        """, sess)

    async def guild_save(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        form = await request.post()
        self.check_csrf(sess, form)

        # 歡迎詞
        channel_id = None
        raw = form.get("welcome_channel", "")
        if raw.isdigit():
            ch = guild.get_channel(int(raw))
            if isinstance(ch, discord.TextChannel):
                channel_id = ch.id
        enabled = form.get("welcome_enabled") == "on"
        if enabled and channel_id is None:
            raise web.HTTPFound(f"/guild/{guild.id}?msg=no_channel")
        message = form.get("welcome_message", "").replace("\r\n", "\n").strip() or settings.DEFAULT_WELCOME
        settings.set_welcome(guild.id, channel_id=channel_id, message=message, enabled=enabled)

        # 反應複誦
        valid_ids = {ch.id for ch in guild.channels if isinstance(ch, ECHO_CHANNEL_TYPES)}
        echo_ids = sorted({int(v) for v in form.getall("echo_channels", []) if v.isdigit()} & valid_ids)
        settings.set_echo(guild.id, emoji=form.get("echo_emoji", "").strip()[:100], channel_ids=echo_ids)

        log.info("%s 在網頁後台更新了 %s 的設定", member, guild.name)
        raise web.HTTPFound(f"/guild/{guild.id}?msg=saved")

    async def guild_test(self, request: web.Request) -> web.Response:
        sess = self.require_session(request)
        guild, member = await self.manageable_guild(request, sess)
        self.check_csrf(sess, await request.post())
        cfg = settings.get_welcome(guild.id) or {}
        channel = guild.get_channel(cfg.get("channel_id") or 0)
        if channel is None:
            raise web.HTTPFound(f"/guild/{guild.id}?msg=no_channel")
        try:
            await send_welcome(member, channel, cfg.get("message", settings.DEFAULT_WELCOME))
        except discord.HTTPException:
            raise web.HTTPFound(f"/guild/{guild.id}?msg=test_failed")
        log.info("%s 在網頁後台測試了 %s 的歡迎詞", member, guild.name)
        raise web.HTTPFound(f"/guild/{guild.id}?msg=tested")

    def make_app(self) -> web.Application:
        app = web.Application()
        app.add_routes([
            web.get("/", self.index),
            web.get("/login", self.login),
            web.get("/callback", self.callback),
            web.post("/logout", self.logout),
            web.get("/guild/{guild_id}", self.guild_page),
            web.post("/guild/{guild_id}", self.guild_save),
            web.post("/guild/{guild_id}/test", self.guild_test),
        ])
        return app


async def start_dashboard(dashboard: Dashboard, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(dashboard.make_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("網頁後台已啟動：%s（監聽 %s:%s）", dashboard.base_url, host, port)
    return runner


CSS = """
:root { --bg:#1e1f22; --panel:#2b2d31; --line:#3f4147; --text:#dbdee1; --muted:#949ba4; --accent:#5865f2; --ok:#23a55a; --err:#da373c; }
* { box-sizing:border-box; }
body { margin:0; font-family:"Segoe UI","Microsoft JhengHei","PingFang TC",sans-serif; background:var(--bg); color:var(--text); }
header { display:flex; align-items:center; justify-content:space-between; padding:12px 24px; background:var(--panel); border-bottom:1px solid var(--line); }
.brand { color:var(--text); font-weight:700; text-decoration:none; }
.user { display:flex; align-items:center; gap:10px; }
.user img { width:28px; height:28px; border-radius:50%; }
.user form { margin:0; }
main { max-width:820px; margin:0 auto; padding:24px; }
h1 { font-size:24px; } h2 { font-size:18px; margin-top:0; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:20px; margin-bottom:16px; }
.center { text-align:center; max-width:420px; margin:80px auto; }
.muted { color:var(--muted); } .small { font-size:13px; margin-top:-6px; }
.btn { display:inline-block; background:var(--accent); color:#fff; border:0; border-radius:6px; padding:10px 18px; font-size:15px; text-decoration:none; cursor:pointer; }
.btn:hover { filter:brightness(1.1); }
.btn.secondary { background:#4e5058; }
button.link { background:none; border:0; color:var(--muted); cursor:pointer; font-size:14px; }
button.link:hover { color:var(--text); }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(160px,1fr)); gap:12px; }
.guild { display:flex; flex-direction:column; align-items:center; gap:8px; padding:16px; background:var(--panel); border:1px solid var(--line); border-radius:10px; color:var(--text); text-decoration:none; text-align:center; }
.guild:hover { border-color:var(--accent); }
.guild.dim { opacity:.65; } .guild small { color:var(--accent); }
.icon { width:56px; height:56px; border-radius:50%; background:#4e5058; display:inline-flex; align-items:center; justify-content:center; font-size:22px; object-fit:cover; }
.guild-title { display:flex; align-items:center; gap:12px; }
.back { color:var(--muted); text-decoration:none; }
label { display:block; margin:12px 0; }
select, textarea, input[name=echo_emoji] { display:block; width:100%; margin-top:6px; padding:9px; background:var(--bg); color:var(--text); border:1px solid var(--line); border-radius:6px; font:inherit; }
textarea { resize:vertical; }
.switch { font-weight:600; }
.chips { display:flex; flex-wrap:wrap; gap:6px; align-items:center; color:var(--muted); font-size:14px; }
.chip { background:var(--bg); border:1px solid var(--line); color:var(--text); border-radius:14px; padding:4px 10px; cursor:pointer; font-size:13px; }
.chip:hover, .emoji:hover { border-color:var(--accent); }
.emojis { display:flex; flex-wrap:wrap; gap:4px; }
.emoji { background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:4px; cursor:pointer; }
.emoji img { width:24px; height:24px; display:block; }
fieldset { border:1px solid var(--line); border-radius:6px; margin-top:12px; }
legend { color:var(--muted); padding:0 6px; }
.checks { display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); }
.check { margin:4px 0; font-size:14px; }
.actions { margin:16px 0; }
.notice { padding:10px 14px; border-radius:6px; margin-bottom:16px; }
.notice.ok { background:rgba(35,165,90,.15); border:1px solid var(--ok); }
.notice.err { background:rgba(218,55,60,.15); border:1px solid var(--err); }
"""

JS = """
const ta = document.getElementById('welcome_message');
document.querySelectorAll('.chip').forEach(b => b.addEventListener('click', () => {
  const s = ta.selectionStart, t = b.dataset.insert;
  ta.setRangeText(t, s, ta.selectionEnd, 'end'); ta.focus();
}));
document.querySelectorAll('.emoji').forEach(b => b.addEventListener('click', () => {
  document.getElementById('echo_emoji').value = b.dataset.name;
}));
"""
