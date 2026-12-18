"""
管理指令：/禁言、/解除禁言、/踢出、/停權、/解除停權。
處分後的「禁言 / 踢出 / 停權」訊息由 cogs/members.py 偵測事件後發送。
"""

import datetime
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from core.tree import reply

log = logging.getLogger("dcbot")

TIMEOUT_CHOICES = [("60 秒", 60), ("5 分鐘", 300), ("10 分鐘", 600), ("1 小時", 3600),
                   ("1 天", 86400), ("1 週", 604800), ("28 天（最長）", 2419200)]
DELETE_CHOICES = [("不刪除", 0), ("最近 1 小時", 3600), ("最近 24 小時", 86400), ("最近 7 天", 604800)]

Reason = app_commands.Range[str, 1, 400]


def hierarchy_error(interaction: discord.Interaction, target: discord.Member) -> str | None:
    """檢查能不能對這個成員執行處分；可以就回傳 None。"""
    guild, me, user = interaction.guild, interaction.guild.me, interaction.user
    if target.id == user.id:
        return "不能對自己使用這個指令。"
    if target.id == me.id:
        return "不能對 Bot 自己使用這個指令。"
    if target.id == guild.owner_id:
        return "不能對伺服器擁有者使用這個指令。"
    if user.id != guild.owner_id and target.top_role >= user.top_role:
        return f"{target.mention} 的身分組不低於你，無法執行。"
    if target.top_role >= me.top_role:
        return f"{target.mention} 的身分組不低於 Bot，請到「伺服器設定 → 身分組」把 Bot 的身分組拖到更上面。"
    return None


def audit_reason(interaction: discord.Interaction, reason: str | None) -> str:
    """寫進審核日誌的原因（附上真正下指令的人）。"""
    return f"{reason or '未提供原因'}（由 {interaction.user} 使用 /{interaction.command.name}）"[:512]


class Moderation(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("管理指令", "gavel", 2)

    def __init__(self, bot):
        self.bot = bot

    def remember(self, interaction: discord.Interaction, target_id: int, action: str, reason: str | None,
                 duration: str | None = None) -> None:
        """記下這次處分是誰下的指令，cogs/members.py 發訊息時會用到。"""
        self.bot.pending_mod[(interaction.guild_id, target_id, action)] = {
            "moderator": interaction.user, "reason": reason, "duration": duration, "at": time.monotonic()}

    def forget(self, interaction: discord.Interaction, target_id: int, action: str) -> None:
        self.bot.pending_mod.pop((interaction.guild_id, target_id, action), None)

    @app_commands.command(name="禁言", description="禁言成員一段時間（需要「禁言成員」權限）")
    @app_commands.describe(成員="要禁言的成員", 時長="禁言多久", 原因="會顯示在禁言訊息和審核日誌（選填）")
    @app_commands.choices(時長=[app_commands.Choice(name=n, value=v) for n, v in TIMEOUT_CHOICES])
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    async def cmd_timeout(self, interaction: discord.Interaction, 成員: discord.Member,
                          時長: app_commands.Choice[int], 原因: Reason | None = None):
        if err := hierarchy_error(interaction, 成員):
            return await reply(interaction, err)
        if 成員.guild_permissions.administrator:
            return await reply(interaction, "Discord 不允許禁言擁有「管理員」權限的成員。")
        self.remember(interaction, 成員.id, "timeout", 原因, 時長.name)
        try:
            await 成員.timeout(datetime.timedelta(seconds=時長.value), reason=audit_reason(interaction, 原因))
        except discord.HTTPException as e:
            self.forget(interaction, 成員.id, "timeout")
            return await reply(interaction, f"禁言失敗：{e}")
        log.info("%s 禁言了 %s（%s）：%s", interaction.user, 成員, 時長.name, 原因 or "未提供原因")
        await reply(interaction, f"🔇 已禁言 {成員.mention} {時長.name}。")

    @app_commands.command(name="解除禁言", description="解除成員的禁言（需要「禁言成員」權限）")
    @app_commands.describe(成員="要解除禁言的成員")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    async def cmd_untimeout(self, interaction: discord.Interaction, 成員: discord.Member):
        if not 成員.is_timed_out():
            return await reply(interaction, f"{成員.mention} 目前沒有被禁言。")
        try:
            await 成員.timeout(None, reason=audit_reason(interaction, None))
        except discord.HTTPException as e:
            return await reply(interaction, f"解除禁言失敗：{e}")
        log.info("%s 解除了 %s 的禁言", interaction.user, 成員)
        await reply(interaction, f"🔊 已解除 {成員.mention} 的禁言。")

    @app_commands.command(name="踢出", description="把成員踢出伺服器（需要「踢出成員」權限）")
    @app_commands.describe(成員="要踢出的成員", 原因="會顯示在踢出訊息和審核日誌（選填）")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.has_permissions(kick_members=True)
    @app_commands.checks.bot_has_permissions(kick_members=True)
    async def cmd_kick(self, interaction: discord.Interaction, 成員: discord.Member, 原因: Reason | None = None):
        if err := hierarchy_error(interaction, 成員):
            return await reply(interaction, err)
        self.remember(interaction, 成員.id, "kick", 原因)
        try:
            await 成員.kick(reason=audit_reason(interaction, 原因))
        except discord.HTTPException as e:
            self.forget(interaction, 成員.id, "kick")
            return await reply(interaction, f"踢出失敗：{e}")
        log.info("%s 踢出了 %s：%s", interaction.user, 成員, 原因 or "未提供原因")
        await reply(interaction, f"👢 已將 {成員.mention} 踢出伺服器。")

    @app_commands.command(name="停權", description="停權使用者（不在伺服器裡的人也可以）（需要「停權成員」權限）")
    @app_commands.describe(使用者="要停權的使用者", 刪除訊息="一併刪除他最近的訊息", 原因="會顯示在停權訊息和審核日誌（選填）")
    @app_commands.choices(刪除訊息=[app_commands.Choice(name=n, value=v) for n, v in DELETE_CHOICES])
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    async def cmd_ban(self, interaction: discord.Interaction, 使用者: discord.User,
                      刪除訊息: app_commands.Choice[int] | None = None, 原因: Reason | None = None):
        member = interaction.guild.get_member(使用者.id)
        if member is not None and (err := hierarchy_error(interaction, member)):
            return await reply(interaction, err)
        if member is None and 使用者.id == interaction.user.id:
            return await reply(interaction, "不能對自己使用這個指令。")
        self.remember(interaction, 使用者.id, "ban", 原因)
        try:
            await interaction.guild.ban(使用者, reason=audit_reason(interaction, 原因),
                                        delete_message_seconds=刪除訊息.value if 刪除訊息 else 0)
        except discord.HTTPException as e:
            self.forget(interaction, 使用者.id, "ban")
            return await reply(interaction, f"停權失敗：{e}")
        log.info("%s 停權了 %s：%s", interaction.user, 使用者, 原因 or "未提供原因")
        await reply(interaction, f"🔨 已停權 {使用者.mention}。")

    @app_commands.command(name="解除停權", description="解除使用者的停權（需要「停權成員」權限）")
    @app_commands.describe(使用者id="被停權的使用者 ID（可在「伺服器設定 → 停權」查到）")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    async def cmd_unban(self, interaction: discord.Interaction, 使用者id: str):
        user_id = 使用者id.strip()
        if not user_id.isdigit():
            return await reply(interaction, "請輸入數字的使用者 ID。")
        try:
            await interaction.guild.unban(discord.Object(id=int(user_id)), reason=audit_reason(interaction, None))
        except discord.NotFound:
            return await reply(interaction, "這個使用者沒有被停權。")
        except discord.HTTPException as e:
            return await reply(interaction, f"解除停權失敗：{e}")
        log.info("%s 解除了 %s 的停權", interaction.user, user_id)
        await reply(interaction, f"✅ 已解除 <@{user_id}> 的停權。")


async def setup(bot):
    await bot.add_cog(Moderation(bot))
