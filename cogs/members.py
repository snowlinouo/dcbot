"""
成員異動訊息：加入、離開、禁言、踢出、停權、加入私訊（內容在網頁後台設定，產生與發送見 services/member_events.py）。
另外提供 /歡迎 指令，快速設定「加入」訊息。
"""

import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from services import member_events
from core import settings
from services.member_events import HELP_TEXT

log = logging.getLogger("dcbot")

HOW_TO_SET = "請先使用 `/歡迎` → 選「設定歡迎詞」。"


# ─────────────────────────── /歡迎 的互動元件 ───────────────────────────

def welcome_status_text(guild: discord.Guild) -> str:
    cfg = settings.get_welcome(guild.id)
    channel = guild.get_channel(cfg.get("channel_id") or 0)
    return (f"狀態：{'啟用 ✅' if cfg.get('enabled') else '停用 ⛔'}\n"
            f"頻道：{channel.mention if channel else '（尚未設定）'}\n"
            f"Embed 卡片：{'開啟（可在網頁後台編輯）' if cfg.get('embed_enabled') else '關閉'}")


class WelcomeMessageModal(discord.ui.Modal, title="設定歡迎詞"):
    def __init__(self, channel: discord.TextChannel, current: str):
        super().__init__()
        self.channel = channel
        self.message = discord.ui.TextInput(
            label="訊息文字（{user} {server} {member_count}…）",
            style=discord.TextStyle.paragraph,
            default=current,
            max_length=settings.WELCOME_MAX_LENGTH,
        )
        self.add_item(self.message)

    async def on_submit(self, interaction: discord.Interaction):
        settings.set_welcome(interaction.guild_id, channel_id=self.channel.id, message=self.message.value, enabled=True)
        log.info("%s 設定了歡迎詞（#%s）", interaction.user, self.channel.name)

        preview = member_events.render(self.message.value, member_events.build_vars(interaction.user, interaction.guild))
        embed_note = "\n（另外會附上 Embed 卡片，可在網頁後台的「成員異動訊息」編輯）" \
            if settings.get_event(interaction.guild_id, "join")["embed_enabled"] else ""
        await interaction.response.send_message(
            f"✅ 已啟用歡迎詞，新成員加入時會發送到 {self.channel.mention}。{embed_note}\n**預覽：**\n{preview}",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class WelcomeChannelView(discord.ui.View):
    """「設定歡迎詞」：先用選單選頻道，選好後跳出歡迎詞輸入視窗。"""

    def __init__(self, guild: discord.Guild):
        super().__init__(timeout=300)
        current = guild.get_channel(settings.get_welcome(guild.id).get("channel_id") or 0)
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
        current = settings.get_welcome(interaction.guild_id).get("message") or settings.DEFAULT_WELCOME
        await interaction.response.send_modal(WelcomeMessageModal(channel, current))


class WelcomeToggleView(discord.ui.View):
    """「開啟／關閉」：用按鈕切換。"""

    def __init__(self, enabled: bool):
        super().__init__(timeout=300)
        self.on_button.disabled = enabled
        self.off_button.disabled = not enabled

    async def apply(self, interaction: discord.Interaction, enabled: bool):
        cfg = settings.get_welcome(interaction.guild_id)
        if enabled and not interaction.guild.get_channel(cfg.get("channel_id") or 0):
            await interaction.response.send_message(f"尚未設定歡迎頻道。{HOW_TO_SET}", ephemeral=True)
            return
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


# ─────────────────────────── Cog ───────────────────────────

class Members(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("成員異動訊息", "group", 1)

    def __init__(self, bot):
        self.bot = bot
        # 最近被踢出 / 停權的成員：(伺服器, 對象) -> 時間，避免同時又發「離開」訊息
        self.recent_removed: dict[tuple[int, int], float] = {}

    def take_pending(self, guild_id: int, user_id: int, action: str) -> dict | None:
        """取出由本 Bot 指令執行的處分紀錄（cogs/moderation.py 寫入的）。"""
        item = self.bot.pending_mod.pop((guild_id, user_id, action), None)
        return item if item and time.monotonic() - item["at"] < 60 else None

    async def resolve_user(self, user_id: int) -> discord.abc.User | None:
        user = self.bot.get_user(user_id)
        if user is None:
            try:
                user = await self.bot.fetch_user(user_id)
            except discord.HTTPException:
                return None
        return user

    async def dispatch_event(self, guild: discord.Guild, event: str, user: discord.abc.User, *,
                             moderator: discord.abc.User | None = None, reason: str | None = None,
                             duration: str | None = None) -> None:
        """依照該伺服器的設定發送某個成員事件的訊息。"""
        cfg = settings.get_event(guild.id, event)
        if not cfg["enabled"] or not settings.get_feature(guild.id, "members"):  # 總覽頁的總開關暫停中
            return
        name = member_events.EVENT_NAMES[event]
        variables = member_events.build_vars(user, guild, moderator=moderator, reason=reason, duration=duration)
        if event == "join_dm":
            destination = user
        else:
            destination = guild.get_channel(cfg.get("channel_id") or 0)
            if destination is None:
                log.warning("%s 的「%s」訊息頻道不存在，請到網頁後台重新設定", guild.name, name)
                return
        try:
            if await member_events.send_event(destination, cfg, variables, mention=user):
                log.info("%s：已發送「%s」訊息（%s）", guild.name, name, user)
        except discord.Forbidden:
            if event == "join_dm":
                log.info("無法私訊 %s（對方關閉了私訊）", user)
            else:
                log.error("權限不足：Bot 無法在 #%s 發送「%s」訊息", destination.name, name)
        except discord.HTTPException as e:
            log.error("發送「%s」訊息失敗：%s", name, e)

    # ───────────── 事件 ─────────────

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        await self.dispatch_event(member.guild, "join", member)
        await self.dispatch_event(member.guild, "join_dm", member)

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        guild = self.bot.get_guild(payload.guild_id)
        user = payload.user
        if guild is None or user.bot:
            return
        await asyncio.sleep(3)  # 先等「踢出」「停權」的事件進來，被踢 / 被停權就不發「離開」
        removed_at = self.recent_removed.get((guild.id, user.id))
        if removed_at and time.monotonic() - removed_at < 30:
            return
        await self.dispatch_event(guild, "leave", user)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.abc.User):
        self.recent_removed[(guild.id, user.id)] = time.monotonic()
        pending = self.take_pending(guild.id, user.id, "ban")
        moderator, reason = (pending["moderator"], pending["reason"]) if pending else (None, None)
        if pending is None and guild.me.guild_permissions.view_audit_log:
            await asyncio.sleep(1)  # 審核日誌偶爾會晚一點寫入
            try:
                async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.ban):
                    if entry.target and entry.target.id == user.id:
                        moderator, reason = entry.user, entry.reason
                        break
            except discord.HTTPException:
                pass
        await self.dispatch_event(guild, "ban", user, moderator=moderator, reason=reason)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        """踢出和禁言只有審核日誌看得到（需要 Bot 有「檢視審核日誌」權限）。"""
        guild = entry.guild
        target_id = getattr(entry.target, "id", None)
        if target_id is None:
            return
        entry_user = entry.user or (guild.get_member(entry.user_id) if getattr(entry, "user_id", None) else None)

        if entry.action == discord.AuditLogAction.kick:
            self.recent_removed[(guild.id, target_id)] = time.monotonic()
            user = await self.resolve_user(target_id)
            if user is None:
                return
            pending = self.take_pending(guild.id, target_id, "kick")
            moderator, reason = (pending["moderator"], pending["reason"]) if pending else (entry_user, entry.reason)
            await self.dispatch_event(guild, "kick", user, moderator=moderator, reason=reason)

        elif entry.action == discord.AuditLogAction.member_update:
            until = getattr(entry.after, "timed_out_until", None)
            now = discord.utils.utcnow()
            if until is None or until <= now:
                return  # 不是禁言（或是解除禁言）
            user = guild.get_member(target_id) or await self.resolve_user(target_id)
            if user is None:
                return
            pending = self.take_pending(guild.id, target_id, "timeout")
            if pending:
                moderator, reason, duration = pending["moderator"], pending["reason"], pending["duration"]
            else:
                seconds = (until - now).total_seconds()
                if seconds >= 60:
                    seconds = round(seconds / 60) * 60  # 四捨五入到分鐘，避免顯示「9 分鐘 59 秒」
                moderator, reason, duration = entry_user, entry.reason, member_events.format_duration(seconds)
            await self.dispatch_event(guild, "timeout", user, moderator=moderator, reason=reason, duration=duration)

    # ───────────── /歡迎 ─────────────

    @app_commands.command(name="歡迎", description="新成員歡迎詞設定（限管理員）")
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
    async def cmd_welcome(self, interaction: discord.Interaction, 動作: app_commands.Choice[str]):
        guild = interaction.guild
        cfg = settings.get_welcome(guild.id)
        channel = guild.get_channel(cfg.get("channel_id") or 0)

        if 動作.value == "set":
            await interaction.response.send_message(
                "**設定歡迎詞**\n① 從下面的選單選擇歡迎頻道　② 在跳出的視窗中編輯歡迎詞（可換行）\n\n" + HELP_TEXT,
                view=WelcomeChannelView(guild), ephemeral=True)

        elif 動作.value == "toggle":
            await interaction.response.send_message(
                f"**開啟／關閉歡迎詞**\n\n{welcome_status_text(guild)}",
                view=WelcomeToggleView(bool(cfg.get("enabled"))), ephemeral=True)

        elif 動作.value == "show":
            if not cfg.get("channel_id"):
                await interaction.response.send_message(f"尚未設定歡迎詞。{HOW_TO_SET}\n\n{HELP_TEXT}", ephemeral=True)
                return
            await interaction.response.send_message(
                f"{welcome_status_text(guild)}\n訊息文字：\n```\n{cfg.get('message') or '（空白，只送 Embed）'}\n```\n{HELP_TEXT}",
                ephemeral=True)

        elif 動作.value == "test":
            if channel is None:
                await interaction.response.send_message(f"尚未設定歡迎頻道。{HOW_TO_SET}", ephemeral=True)
                return
            try:
                await member_events.send_event(channel, settings.get_event(guild.id, "join"),
                                               member_events.build_vars(interaction.user, guild),
                                               mention=interaction.user)
            except discord.Forbidden:
                await interaction.response.send_message(f"Bot 無法在 {channel.mention} 發送訊息（權限不足）。",
                                                        ephemeral=True)
                return
            await interaction.response.send_message(f"已在 {channel.mention} 發送測試歡迎詞。", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Members(bot))
