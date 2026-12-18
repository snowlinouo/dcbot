"""Bot 本體：載入各功能模組（cogs/）、同步斜線指令、啟動網頁後台。"""

import logging

import discord
from discord.ext import commands

from core import config
from core import settings
from core.tree import PERMISSION_NAMES, BotTree

log = logging.getLogger("dcbot")

# 要載入的功能模組（cogs/ 資料夾）
EXTENSIONS = [
    "cogs.echo",        # 反應複誦、Webhook 指令
    "cogs.members",     # 成員異動訊息、/歡迎
    "cogs.moderation",  # 禁言 / 踢出 / 停權
    "cogs.music",       # 音樂播放（YouTube / Spotify / Bilibili）
    "cogs.levels",      # 等級系統：經驗值、升級公告、身分組獎勵、排行榜
    "cogs.help",        # /help 指令列表
]


class DCBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True          # 需在 Developer Portal 開啟 SERVER MEMBERS INTENT
        intents.message_content = True  # 需在 Developer Portal 開啟 MESSAGE CONTENT INTENT
        intents.moderation = True       # 停權事件與審核日誌事件（踢出、禁言）
        intents.voice_states = True     # 音樂功能：知道誰在語音頻道
        super().__init__(command_prefix=commands.when_mentioned, intents=intents,
                         help_command=None, tree_cls=BotTree)
        self._commands_synced = False

        # 頻道 ID -> 反應複誦用的 Webhook（cogs/echo.py 使用，網頁後台也會讀寫）
        self.webhook_cache: dict[int, discord.Webhook] = {}
        # 由本 Bot 指令執行的處分：(伺服器, 對象, 動作) -> {...}
        #   cogs/moderation.py 寫入、cogs/members.py 讀取，讓訊息顯示真正下指令的人（審核日誌上會是 Bot）
        self.pending_mod: dict[tuple[int, int, str], dict] = {}

    async def setup_hook(self) -> None:
        """登入後、連上 Discord 前執行。"""
        for ext in EXTENSIONS:
            await self.load_extension(ext)
        await self.start_dashboard()

    async def on_message(self, message: discord.Message) -> None:
        """只用斜線指令，不處理文字指令。"""

    async def on_ready(self) -> None:
        log.info("已登入：%s (ID %s)", self.user, self.user.id)
        if not self._commands_synced:
            self._commands_synced = True
            for guild in self.guilds:
                await self.sync_commands(guild)
        log.info("預設偵測表情：%s（各伺服器可在網頁後台另外設定）", config.TARGET_EMOJI or "（任何表情）")
        if config.ALLOWED_CHANNEL_IDS:
            log.info("預設僅限頻道：%s", ", ".join(map(str, config.ALLOWED_CHANNEL_IDS)))

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self.sync_commands(guild)

    # ───────────── 斜線指令 ─────────────

    async def sync_commands(self, guild: discord.Guild) -> bool:
        """把指令同步到指定伺服器（立即生效）；在網頁後台停用的指令不會出現在該伺服器。"""
        disabled = settings.get_disabled_commands(guild.id)
        self.tree.clear_commands(guild=guild)
        for cmd in self.tree.get_commands():  # 全域註冊的指令只當作範本，不會同步到全域
            if cmd.name not in disabled:
                self.tree.add_command(cmd, guild=guild)
        try:
            await self.tree.sync(guild=guild)
            log.info("已同步斜線指令到伺服器：%s（停用：%s）", guild.name, "、".join(sorted(disabled)) or "無")
            return True
        except discord.HTTPException as e:
            log.error("同步斜線指令到 %s 失敗：%s", guild.name, e)
            return False

    def command_list(self) -> list[dict]:
        """所有斜線指令的說明（網頁後台「機器人設定」、指令介紹頁、/help 共用），依分類排序。"""
        result = []
        for cmd in self.tree.get_commands():
            subs = [f"{c.name}：{c.description}" for c in getattr(cmd, "commands", [])]
            params = []
            for param in getattr(cmd, "parameters", []):
                choices = [choice.name for choice in param.choices]
                subs += [f"{param.display_name}：{c}" for c in choices]  # 有選項的參數（例如 /歡迎 的「動作」）
                params.append({"name": param.display_name, "description": param.description,
                               "required": param.required, "choices": choices})
            usage = " ".join([f"/{cmd.name}"] + [f"<{p['name']}>" if p["required"] else f"[{p['name']}]" for p in params])
            perms = getattr(cmd, "default_permissions", None)
            perm_list = [PERMISSION_NAMES.get(name, name) for name, on in perms if on] if perms else []
            # 指令所屬功能模組（Cog）的 category；沒設定的歸到「其他」
            category, cat_icon, order = getattr(getattr(cmd, "binding", None), "category", ("其他", "more_horiz", 99))
            result.append({"name": cmd.name, "description": cmd.description, "subcommands": subs,
                           "params": params, "usage": usage, "permissions": perm_list,
                           "category": category, "icon": cat_icon, "order": order})
        return sorted(result, key=lambda c: c["order"])  # 穩定排序：同一分類內保持定義的順序

    # ───────────── 網頁後台 ─────────────

    async def start_dashboard(self) -> None:
        if not config.CLIENT_SECRET:
            log.info("未設定 DISCORD_CLIENT_SECRET，網頁後台不啟動（只用斜線指令設定）")
            return
        from web import Dashboard, start_dashboard
        dashboard = Dashboard(
            self,
            client_id=config.CLIENT_ID,
            client_secret=config.CLIENT_SECRET,
            base_url=config.WEB_BASE_URL,
            default_emoji=config.TARGET_EMOJI,
            default_channels=config.ALLOWED_CHANNEL_IDS,
            webhook_cache=self.webhook_cache,
            command_list=self.command_list,
            sync_commands=self.sync_commands,
        )
        try:
            await start_dashboard(dashboard, config.WEB_HOST, config.WEB_PORT)
        except OSError as e:
            log.error("網頁後台啟動失敗（連接埠 %s 可能被占用）：%s", config.WEB_PORT, e)
