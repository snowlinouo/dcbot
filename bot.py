"""
反應複誦 Bot（Reaction Echo Bot）

功能：
  當伺服器成員在文字頻道的訊息上加上指定的表情符號（預設 ➕ :heavy_plus_sign:），
  Bot 會透過 Webhook，用「該成員在伺服器上的頭像與暱稱」把那則訊息的文字內容再發送一次。

  新成員加入伺服器時，在指定頻道發送歡迎詞（用 /歡迎 系列指令設定）。

設定請見同資料夾的 .env（參考 .env.example）。
"""

import asyncio
import logging
import os
import re

import discord
from discord import app_commands
from dotenv import load_dotenv

import settings
from welcome import WELCOME_HELP, send_welcome, render_welcome

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()

# 要偵測的表情符號：
#   - Unicode 表情直接填字元，例如 ➕
#   - 自訂表情填名稱或 ID，例如 plus 或 123456789012345678
#   - 留空 = 任何表情都觸發
TARGET_EMOJI = os.getenv("TARGET_EMOJI", "➕").strip()

# 只在指定頻道運作（以逗號分隔頻道 ID），留空 = 所有頻道
_channels = os.getenv("ALLOWED_CHANNEL_IDS", "").strip()
ALLOWED_CHANNEL_IDS = {int(c) for c in _channels.split(",") if c.strip().isdigit()}

WEBHOOK_NAME = "ReactionEcho"

# Webhook 頭像尺寸：16 / 32 / 64 / 128 / 256 / 512 / 1024 / 2048 / 4096
AVATAR_SIZE = 256

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("reaction-echo")

intents = discord.Intents.default()
intents.guilds = True
intents.guild_messages = True
intents.guild_reactions = True
intents.members = True          # 需在 Developer Portal 開啟 SERVER MEMBERS INTENT
intents.message_content = True  # 需在 Developer Portal 開啟 MESSAGE CONTENT INTENT

client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
_commands_synced = False

# 頻道 ID -> Webhook 快取，避免每次都去查詢 / 建立
_webhook_cache: dict[int, discord.Webhook] = {}
_webhook_locks: dict[int, asyncio.Lock] = {}


def echo_config(guild_id: int) -> tuple[bool, str, set[int]]:
    """這個伺服器的（是否啟用, 觸發表情, 允許頻道）；網頁後台沒設定過就用 .env 的值。"""
    cfg = settings.get_echo(guild_id)
    if cfg is None:
        return True, TARGET_EMOJI, ALLOWED_CHANNEL_IDS
    return cfg.get("enabled", True), cfg.get("emoji", ""), set(cfg.get("channel_ids", []))


def emoji_matches(emoji: discord.PartialEmoji, target: str) -> bool:
    if not target:
        return True
    if emoji.is_unicode_emoji():
        # 去掉變體選擇符 (U+FE0F) 再比較，避免 ➕ / ➕️ 之類的差異
        return emoji.name.replace("\ufe0f", "") == target.replace("\ufe0f", "")
    return target in (emoji.name, str(emoji.id))


def safe_username(name: str) -> str:
    """Webhook 名稱不可包含 'discord'、'clyde'，長度 1~80。"""
    name = re.sub(r"(?i)discord", "Disc0rd", name)
    name = re.sub(r"(?i)clyde", "Clyd3", name)
    name = name.strip() or "成員"
    return name[:80]


async def get_webhook(channel: discord.abc.GuildChannel) -> discord.Webhook:
    """取得（或建立）此頻道中由本 Bot 擁有的 Webhook。"""
    lock = _webhook_locks.setdefault(channel.id, asyncio.Lock())
    async with lock:
        if channel.id in _webhook_cache:
            return _webhook_cache[channel.id]

        for wh in await channel.webhooks():
            if wh.user and wh.user.id == client.user.id and wh.token:
                _webhook_cache[channel.id] = wh
                return wh

        wh = await channel.create_webhook(name=WEBHOOK_NAME, reason="反應複誦 Bot")
        _webhook_cache[channel.id] = wh
        log.info("已在 #%s 建立 Webhook", channel.name)
        return wh


async def verify_still_exists(webhook: discord.Webhook, message_id: int, thread, channel_name: str) -> None:
    """發送 5 秒後檢查訊息是否還在，用來抓出被其他 Bot / AutoMod 刪除的情況。"""
    await asyncio.sleep(5)
    try:
        if thread is not None:
            await webhook.fetch_message(message_id, thread=thread)
        else:
            await webhook.fetch_message(message_id)
    except discord.NotFound:
        log.warning("#%s：複誦的訊息 %s 在 5 秒內被刪除了（可能是其他 Bot 或 AutoMod 刪的，或 Webhook 被刪除）",
                    channel_name, message_id)
    except discord.HTTPException:
        pass


async def invalidate_webhook(channel_id: int, webhook: discord.Webhook) -> None:
    """清除失效的 Webhook 快取（只清掉同一個，避免誤刪別的協程剛建好的新 Webhook）。"""
    lock = _webhook_locks.setdefault(channel_id, asyncio.Lock())
    async with lock:
        cached = _webhook_cache.get(channel_id)
        if cached is not None and cached.id == webhook.id:
            _webhook_cache.pop(channel_id, None)


@client.event
async def on_webhooks_update(channel: discord.abc.GuildChannel):
    """頻道的 Webhook 有變動（例如被手動刪除）時，清掉快取，下次會重新確認。"""
    _webhook_cache.pop(channel.id, None)


# ─────────────────────────── 斜線指令（限管理員） ───────────────────────────

async def sync_commands(guild: discord.Guild) -> bool:
    """把指令同步到指定伺服器（伺服器指令會立即生效）；在網頁後台停用的指令不會出現在該伺服器。"""
    disabled = settings.get_disabled_commands(guild.id)
    tree.clear_commands(guild=guild)
    for cmd in tree.get_commands():  # 全域註冊的指令（只當作範本，不會同步到全域）
        if cmd.name not in disabled:
            tree.add_command(cmd, guild=guild)
    try:
        await tree.sync(guild=guild)
        log.info("已同步斜線指令到伺服器：%s（停用：%s）", guild.name, "、".join(sorted(disabled)) or "無")
        return True
    except discord.HTTPException as e:
        log.error("同步斜線指令到 %s 失敗：%s", guild.name, e)
        return False


def command_list() -> list[dict]:
    """給網頁後台顯示用的指令清單。"""
    result = []
    for cmd in tree.get_commands():
        subs = [f"{c.name}：{c.description}" for c in getattr(cmd, "commands", [])]
        for param in getattr(cmd, "parameters", []):  # 有選項的參數（例如 /歡迎 的「動作」）
            subs += [f"{param.display_name}：{choice.name}" for choice in param.choices]
        result.append({"name": cmd.name, "description": cmd.description, "subcommands": subs})
    return result


async def check_command_enabled(interaction: discord.Interaction) -> bool:
    """Discord 用戶端的指令列表有時會慢幾秒才更新；保險起見執行時也再擋一次。"""
    cmd = interaction.command
    root = cmd.root_parent or cmd if cmd else None
    if interaction.guild_id and root and root.name in settings.get_disabled_commands(interaction.guild_id):
        await interaction.response.send_message("這個指令已在本伺服器停用。", ephemeral=True)
        return False
    return True


tree.interaction_check = check_command_enabled


@tree.command(name="刪除webhook", description="刪除本 Bot 建立的 Webhook（限管理員）")
@app_commands.describe(範圍="要刪除哪裡的 Webhook")
@app_commands.choices(範圍=[
    app_commands.Choice(name="本頻道", value="channel"),
    app_commands.Choice(name="整個伺服器", value="guild"),
])
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def cmd_delete_webhooks(interaction: discord.Interaction, 範圍: app_commands.Choice[str]):
    await interaction.response.defer(ephemeral=True, thinking=True)

    try:
        if 範圍.value == "guild":
            webhooks = await interaction.guild.webhooks()
        else:
            channel = interaction.channel
            if isinstance(channel, discord.Thread):
                channel = channel.parent
            if channel is None or not hasattr(channel, "webhooks"):
                await interaction.followup.send("這個頻道不支援 Webhook。", ephemeral=True)
                return
            webhooks = await channel.webhooks()
    except discord.Forbidden:
        await interaction.followup.send("Bot 缺少「管理 Webhook」權限，無法讀取 Webhook 列表。", ephemeral=True)
        return

    mine = [wh for wh in webhooks if wh.user and wh.user.id == client.user.id]
    deleted, failed = 0, 0
    for wh in mine:
        try:
            await wh.delete(reason=f"由 {interaction.user} 使用 /刪除webhook")
            _webhook_cache.pop(wh.channel_id, None)
            deleted += 1
        except discord.NotFound:
            _webhook_cache.pop(wh.channel_id, None)
            deleted += 1  # 已經不存在，視同刪除
        except discord.HTTPException:
            failed += 1

    where = "整個伺服器" if 範圍.value == "guild" else "本頻道"
    msg = f"已刪除{where}中本 Bot 建立的 Webhook：{deleted} 個。"
    if failed:
        msg += f"\n有 {failed} 個刪除失敗（可能是權限不足）。"
    if not mine:
        msg = f"{where}中沒有本 Bot 建立的 Webhook。"
    msg += "\n之後有人按反應時，Bot 會自動重新建立 Webhook 並正常運作。"
    log.info("%s 使用 /刪除webhook（%s）：刪除 %d、失敗 %d", interaction.user, where, deleted, failed)
    await interaction.followup.send(msg, ephemeral=True)


@tree.command(name="清除webhook快取", description="清除 Bot 記憶體中所有的 Webhook 快取（限管理員）")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def cmd_clear_cache(interaction: discord.Interaction):
    count = len(_webhook_cache)
    _webhook_cache.clear()
    log.info("%s 使用 /清除webhook快取：清除 %d 筆", interaction.user, count)
    await interaction.response.send_message(
        f"已清除 {count} 筆 Webhook 快取。\n"
        "下次發送時 Bot 會重新向 Discord 查詢或建立 Webhook。",
        ephemeral=True,
    )


# ─────────────────────────── 新成員歡迎詞 ───────────────────────────

class WelcomeMessageModal(discord.ui.Modal, title="設定歡迎詞"):
    def __init__(self, channel: discord.TextChannel, current: str):
        super().__init__()
        self.channel = channel
        self.message = discord.ui.TextInput(
            label="歡迎詞（{user} {name} {server} {count}）",
            style=discord.TextStyle.paragraph,
            default=current,
            max_length=settings.WELCOME_MAX_LENGTH,
        )
        self.add_item(self.message)

    async def on_submit(self, interaction: discord.Interaction):
        settings.set_welcome(interaction.guild_id, channel_id=self.channel.id,
                             message=self.message.value, enabled=True)
        log.info("%s 設定了歡迎詞（#%s）", interaction.user, self.channel.name)

        preview = render_welcome(self.message.value, interaction.user)
        await interaction.response.send_message(
            f"✅ 已啟用歡迎詞，新成員加入時會發送到 {self.channel.mention}。\n"
            f"**預覽：**\n{preview}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


HOW_TO_SET = "請先使用 `/歡迎` → 選「設定歡迎詞」。"


def welcome_status_text(guild: discord.Guild) -> str:
    cfg = settings.get_welcome(guild.id) or {}
    channel = guild.get_channel(cfg.get("channel_id") or 0)
    return (f"狀態：{'啟用 ✅' if cfg.get('enabled') else '停用 ⛔'}\n"
            f"頻道：{channel.mention if channel else '（尚未設定）'}")


class WelcomeChannelView(discord.ui.View):
    """「設定歡迎詞」：先用選單選頻道，選好後跳出歡迎詞輸入視窗。"""

    def __init__(self, guild: discord.Guild):
        super().__init__(timeout=300)
        current = guild.get_channel((settings.get_welcome(guild.id) or {}).get("channel_id") or 0)
        self.select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="選擇要發送歡迎詞的頻道",
            default_values=[current] if current else [],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)

    async def on_select(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.select.values[0].id)
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("請選擇文字頻道。", ephemeral=True)
            return
        perms = channel.permissions_for(interaction.guild.me)
        if not (perms.view_channel and perms.send_messages):
            await interaction.response.send_message(
                f"Bot 在 {channel.mention} 沒有「檢視頻道」或「傳送訊息」權限，請先調整頻道權限，或選別的頻道。",
                ephemeral=True)
            return
        current = (settings.get_welcome(interaction.guild_id) or {}).get("message", settings.DEFAULT_WELCOME)
        await interaction.response.send_modal(WelcomeMessageModal(channel, current))


class WelcomeToggleView(discord.ui.View):
    """「開啟／關閉」：用按鈕切換。"""

    def __init__(self, enabled: bool):
        super().__init__(timeout=300)
        self.on_button.disabled = enabled
        self.off_button.disabled = not enabled

    async def apply(self, interaction: discord.Interaction, enabled: bool):
        cfg = settings.get_welcome(interaction.guild_id)
        if enabled and not (cfg and interaction.guild.get_channel(cfg.get("channel_id") or 0)):
            await interaction.response.send_message(f"尚未設定歡迎頻道。{HOW_TO_SET}", ephemeral=True)
            return
        if cfg:
            settings.set_welcome(interaction.guild_id, enabled=enabled)
        log.info("%s 將歡迎詞設為%s", interaction.user, "啟用" if enabled else "停用")
        await interaction.response.edit_message(
            content=f"歡迎詞已{'啟用 ✅' if enabled else '停用 ⛔'}。\n\n{welcome_status_text(interaction.guild)}",
            view=WelcomeToggleView(enabled))

    @discord.ui.button(label="啟用", style=discord.ButtonStyle.success, emoji="✅")
    async def on_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.apply(interaction, True)

    @discord.ui.button(label="停用", style=discord.ButtonStyle.secondary, emoji="⛔")
    async def off_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.apply(interaction, False)


@tree.command(name="歡迎", description="新成員歡迎詞設定（限管理員）")
@app_commands.describe(動作="要做什麼")
@app_commands.choices(動作=[
    app_commands.Choice(name="設定歡迎詞（選頻道、編輯內容）", value="set"),
    app_commands.Choice(name="開啟／關閉", value="toggle"),
    app_commands.Choice(name="查看目前設定", value="show"),
    app_commands.Choice(name="發送測試（以你自己當作新成員）", value="test"),
])
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def cmd_welcome(interaction: discord.Interaction, 動作: app_commands.Choice[str]):
    guild = interaction.guild
    cfg = settings.get_welcome(guild.id) or {}
    channel = guild.get_channel(cfg.get("channel_id") or 0)

    if 動作.value == "set":
        await interaction.response.send_message(
            "**設定歡迎詞**\n① 從下面的選單選擇歡迎頻道　② 在跳出的視窗中編輯歡迎詞（可換行）\n\n" + WELCOME_HELP,
            view=WelcomeChannelView(guild), ephemeral=True)

    elif 動作.value == "toggle":
        await interaction.response.send_message(
            f"**開啟／關閉歡迎詞**\n\n{welcome_status_text(guild)}",
            view=WelcomeToggleView(bool(cfg.get("enabled"))), ephemeral=True)

    elif 動作.value == "show":
        if not cfg:
            await interaction.response.send_message(f"尚未設定歡迎詞。{HOW_TO_SET}\n\n{WELCOME_HELP}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"{welcome_status_text(guild)}\n歡迎詞：\n```\n{cfg.get('message', settings.DEFAULT_WELCOME)}\n```\n{WELCOME_HELP}",
            ephemeral=True)

    elif 動作.value == "test":
        if channel is None:
            await interaction.response.send_message(f"尚未設定歡迎頻道。{HOW_TO_SET}", ephemeral=True)
            return
        try:
            await send_welcome(interaction.user, channel, cfg.get("message", settings.DEFAULT_WELCOME))
        except discord.Forbidden:
            await interaction.response.send_message(f"Bot 無法在 {channel.mention} 發送訊息（權限不足）。", ephemeral=True)
            return
        await interaction.response.send_message(f"已在 {channel.mention} 發送測試歡迎詞。", ephemeral=True)


@client.event
async def on_member_join(member: discord.Member):
    if member.bot:
        return
    cfg = settings.get_welcome(member.guild.id)
    if not cfg or not cfg.get("enabled"):
        return
    channel = member.guild.get_channel(cfg.get("channel_id") or 0)
    if channel is None:
        log.warning("%s 的歡迎頻道已不存在，請重新使用 /歡迎 → 設定歡迎詞", member.guild.name)
        return
    try:
        await send_welcome(member, channel, cfg["message"])
        log.info("已在 #%s 歡迎新成員 %s", channel.name, member)
    except discord.Forbidden:
        log.error("權限不足：Bot 無法在 #%s 發送歡迎詞", channel.name)
    except discord.HTTPException as e:
        log.error("發送歡迎詞失敗：%s", e)


@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        text = "只有擁有「管理員」權限的成員可以使用這個指令。"
    elif isinstance(error, app_commands.NoPrivateMessage):
        text = "這個指令只能在伺服器中使用。"
    else:
        log.exception("斜線指令發生錯誤", exc_info=error)
        text = "執行指令時發生錯誤，請查看 Bot 的視窗紀錄。"
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


@client.event
async def on_guild_join(guild: discord.Guild):
    await sync_commands(guild)


@client.event
async def on_ready():
    global _commands_synced
    log.info("已登入：%s (ID %s)", client.user, client.user.id)
    if not _commands_synced:
        _commands_synced = True
        for guild in client.guilds:
            await sync_commands(guild)
    log.info("預設偵測表情：%s（各伺服器可在網頁後台另外設定）", TARGET_EMOJI or "（任何表情）")
    if ALLOWED_CHANNEL_IDS:
        log.info("預設僅限頻道：%s", ", ".join(map(str, ALLOWED_CHANNEL_IDS)))


@client.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    # 只處理伺服器內的反應
    if payload.guild_id is None or payload.member is None:
        return
    member: discord.Member = payload.member
    if member.bot:
        return
    enabled, target_emoji, allowed_channels = echo_config(payload.guild_id)
    if not enabled or not emoji_matches(payload.emoji, target_emoji):
        return

    channel = client.get_channel(payload.channel_id)
    if channel is None:
        try:
            channel = await client.fetch_channel(payload.channel_id)
        except discord.HTTPException:
            return

    # 討論串：Webhook 要建在父頻道，發送時指定 thread
    thread = None
    base_channel = channel
    if isinstance(channel, discord.Thread):
        thread = channel
        base_channel = channel.parent
        if base_channel is None:
            return

    if allowed_channels and channel.id not in allowed_channels and base_channel.id not in allowed_channels:
        return

    if not isinstance(base_channel, (discord.TextChannel, discord.ForumChannel, discord.VoiceChannel, discord.StageChannel)):
        return

    # 先從 Bot 的訊息快取拿（Bot 上線後收到的訊息都在裡面），拿不到才呼叫 API
    message = discord.utils.get(client.cached_messages, id=payload.message_id)
    if message is None:
        try:
            message = await channel.fetch_message(payload.message_id)
        except discord.HTTPException:
            log.warning("讀取訊息失敗 (ID %s)", payload.message_id)
            return

    content = message.content
    if not content:
        # 沒有文字時改送附件連結；兩者都沒有就略過
        content = "\n".join(a.url for a in message.attachments)
    if not content:
        return
    content = content[:2000]

    avatar_url = member.display_avatar.with_size(AVATAR_SIZE).url
    log.info("頭像網址（%s）：%s", member.display_name, avatar_url)

    kwargs = dict(
        content=content,
        username=safe_username(member.display_name),   # 伺服器暱稱（沒有則為全域名稱）
        avatar_url=avatar_url,                         # 伺服器頭像（沒有則為帳號頭像）
        allowed_mentions=discord.AllowedMentions.none(),  # 不會重新 @ 到任何人
        wait=True,  # 等 Discord 回傳實際建立的訊息，才能確認真的有發出去
    )
    if thread is not None:
        kwargs["thread"] = thread

    try:
        # 最多嘗試 2 次：第一次失敗（Webhook 被刪）就立刻重建並補發
        for attempt in range(2):
            webhook = await get_webhook(base_channel)
            try:
                sent = await webhook.send(**kwargs)
                log.info("#%s：以 %s 的身分複誦訊息 %s → 新訊息 %s（Webhook %s）",
                         channel.name, member.display_name, message.id, sent.id, webhook.id)
                asyncio.create_task(verify_still_exists(webhook, sent.id, thread, channel.name))
                break
            except discord.NotFound:
                await invalidate_webhook(base_channel.id, webhook)
                if attempt == 0:
                    log.warning("#%s 的 Webhook 已失效，正在重新建立並補發…", base_channel.name)
                else:
                    log.error("#%s 重建 Webhook 後仍發送失敗", base_channel.name)
    except discord.Forbidden:
        log.error("權限不足：請給 Bot『管理 Webhook』與『讀取訊息歷史』權限（#%s）", base_channel.name)
    except discord.HTTPException as e:
        log.error("發送失敗：%s", e)


# ─────────────────────────── 網頁後台 ───────────────────────────

WEB_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
WEB_BASE_URL = os.getenv("WEB_BASE_URL", "").strip() or "http://localhost:8080"
WEB_HOST = os.getenv("WEB_HOST", "").strip() or "127.0.0.1"
WEB_PORT = int(os.getenv("WEB_PORT", "").strip() or 8080)


async def setup_hook():
    """Bot 登入後、連上 Discord 前執行：啟動網頁後台。"""
    if not WEB_CLIENT_SECRET:
        log.info("未設定 DISCORD_CLIENT_SECRET，網頁後台不啟動（只用斜線指令設定）")
        return
    from web import Dashboard, start_dashboard
    dashboard = Dashboard(
        client,
        client_id=os.getenv("DISCORD_CLIENT_ID", "").strip(),
        client_secret=WEB_CLIENT_SECRET,
        base_url=WEB_BASE_URL,
        default_emoji=TARGET_EMOJI,
        default_channels=ALLOWED_CHANNEL_IDS,
        webhook_cache=_webhook_cache,
        command_list=command_list,
        sync_commands=sync_commands,
    )
    try:
        await start_dashboard(dashboard, WEB_HOST, WEB_PORT)
    except OSError as e:
        log.error("網頁後台啟動失敗（連接埠 %s 可能被占用）：%s", WEB_PORT, e)


client.setup_hook = setup_hook


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("找不到 DISCORD_TOKEN，請先把 .env.example 複製成 .env 並填入 Bot Token。")
    client.run(TOKEN, log_handler=None)
