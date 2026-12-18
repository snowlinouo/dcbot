"""斜線指令的共用處理：停用指令的阻擋、錯誤訊息、回覆。"""

import logging

import discord
from discord import app_commands

from core import settings

log = logging.getLogger("dcbot")

PERMISSION_NAMES = {"administrator": "管理員", "moderate_members": "禁言成員", "kick_members": "踢出成員",
                    "ban_members": "停權成員", "manage_webhooks": "管理 Webhook",
                    "manage_guild": "管理伺服器", "manage_roles": "管理身分組"}


def perm_names(perms: list[str]) -> str:
    return "、".join(PERMISSION_NAMES.get(p, p) for p in perms)


async def reply(interaction: discord.Interaction, text: str) -> None:
    """只有下指令的人看得到的回覆，不會 @ 到任何人。"""
    await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class BotTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """在網頁後台停用的指令：Discord 用戶端的指令列表有時會慢幾秒才更新，所以執行時也再擋一次。"""
        cmd = interaction.command
        root = (cmd.root_parent or cmd) if cmd else None
        if interaction.guild_id and root and root.name in settings.get_disabled_commands(interaction.guild_id):
            await interaction.response.send_message("這個指令已在本伺服器停用。", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            text = f"你沒有使用這個指令的權限（需要：{perm_names(error.missing_permissions)}）。"
        elif isinstance(error, app_commands.BotMissingPermissions):
            text = f"Bot 缺少權限：{perm_names(error.missing_permissions)}，請到「伺服器設定 → 身分組」給 Bot 這個權限。"
        elif isinstance(error, app_commands.NoPrivateMessage):
            text = "這個指令只能在伺服器中使用。"
        else:
            log.exception("斜線指令發生錯誤", exc_info=error)
            text = "執行指令時發生錯誤，請查看 Bot 的視窗紀錄。"
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
