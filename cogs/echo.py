"""
反應複誦：成員在訊息上按指定表情時，Bot 透過 Webhook，用「該成員在伺服器上的頭像與暱稱」把訊息再發一次。
另外提供 /刪除webhook、/清除webhook快取 兩個管理指令。
"""

import asyncio
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from core import config
from core import settings

log = logging.getLogger("dcbot")

WEBHOOK_NAME = "ReactionEcho"
AVATAR_SIZE = 256  # Webhook 頭像尺寸：16 / 32 / 64 / 128 / 256 / 512 / 1024 / 2048 / 4096
ECHO_CHANNEL_TYPES = (discord.TextChannel, discord.ForumChannel, discord.VoiceChannel, discord.StageChannel)


def echo_config(guild_id: int) -> tuple[bool, str, set[int]]:
    """這個伺服器的（是否啟用, 觸發表情, 允許頻道）；網頁後台沒設定過就用 .env 的值。"""
    cfg = settings.get_echo(guild_id)
    if cfg is None:
        return True, config.TARGET_EMOJI, config.ALLOWED_CHANNEL_IDS
    return cfg.get("enabled", True), cfg.get("emoji", ""), set(cfg.get("channel_ids", []))


def emoji_matches(emoji: discord.PartialEmoji, target: str) -> bool:
    if not target:
        return True
    if emoji.is_unicode_emoji():
        # 去掉變體選擇符 (U+FE0F) 再比較，避免 ➕ / ➕️ 之類的差異
        return emoji.name.replace("️", "") == target.replace("️", "")
    return target in (emoji.name, str(emoji.id))


def safe_username(name: str) -> str:
    """Webhook 名稱不可包含 'discord'、'clyde'，長度 1~80。"""
    name = re.sub(r"(?i)discord", "Disc0rd", name)
    name = re.sub(r"(?i)clyde", "Clyd3", name)
    return (name.strip() or "成員")[:80]


class Echo(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("反應複誦與 Webhook", "webhook", 4)

    def __init__(self, bot):
        self.bot = bot
        self.cache = bot.webhook_cache  # 頻道 ID -> Webhook（跟網頁後台共用）
        self.locks: dict[int, asyncio.Lock] = {}

    # ───────────── Webhook ─────────────

    async def get_webhook(self, channel: discord.abc.GuildChannel) -> discord.Webhook:
        """取得（或建立）此頻道中由本 Bot 擁有的 Webhook。"""
        async with self.locks.setdefault(channel.id, asyncio.Lock()):
            if channel.id in self.cache:
                return self.cache[channel.id]
            for wh in await channel.webhooks():
                if wh.user and wh.user.id == self.bot.user.id and wh.token:
                    self.cache[channel.id] = wh
                    return wh
            wh = await channel.create_webhook(name=WEBHOOK_NAME, reason="反應複誦 Bot")
            self.cache[channel.id] = wh
            log.info("已在 #%s 建立 Webhook", channel.name)
            return wh

    async def invalidate_webhook(self, channel_id: int, webhook: discord.Webhook) -> None:
        """清除失效的 Webhook 快取（只清掉同一個，避免誤刪別的協程剛建好的新 Webhook）。"""
        async with self.locks.setdefault(channel_id, asyncio.Lock()):
            cached = self.cache.get(channel_id)
            if cached is not None and cached.id == webhook.id:
                self.cache.pop(channel_id, None)

    @staticmethod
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

    @commands.Cog.listener()
    async def on_webhooks_update(self, channel: discord.abc.GuildChannel):
        """頻道的 Webhook 有變動（例如被手動刪除）時，清掉快取，下次會重新確認。"""
        self.cache.pop(channel.id, None)

    # ───────────── 反應複誦 ─────────────

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        # 只處理伺服器內、非 Bot 的反應
        if payload.guild_id is None or payload.member is None or payload.member.bot:
            return
        member: discord.Member = payload.member
        enabled, target_emoji, allowed_channels = echo_config(payload.guild_id)
        if not enabled or not emoji_matches(payload.emoji, target_emoji):
            return

        channel = self.bot.get_channel(payload.channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(payload.channel_id)
            except discord.HTTPException:
                return

        # 討論串：Webhook 要建在父頻道，發送時指定 thread
        thread, base_channel = None, channel
        if isinstance(channel, discord.Thread):
            thread, base_channel = channel, channel.parent
            if base_channel is None:
                return
        if allowed_channels and channel.id not in allowed_channels and base_channel.id not in allowed_channels:
            return
        if not isinstance(base_channel, ECHO_CHANNEL_TYPES):
            return

        # 先從 Bot 的訊息快取拿（Bot 上線後收到的訊息都在裡面），拿不到才呼叫 API
        message = discord.utils.get(self.bot.cached_messages, id=payload.message_id)
        if message is None:
            try:
                message = await channel.fetch_message(payload.message_id)
            except discord.HTTPException:
                log.warning("讀取訊息失敗 (ID %s)", payload.message_id)
                return

        # 沒有文字時改送附件連結；兩者都沒有就略過
        content = (message.content or "\n".join(a.url for a in message.attachments))[:2000]
        if not content:
            return

        kwargs = dict(
            content=content,
            username=safe_username(member.display_name),                     # 伺服器暱稱（沒有則為全域名稱）
            avatar_url=member.display_avatar.with_size(AVATAR_SIZE).url,     # 伺服器頭像（沒有則為帳號頭像）
            allowed_mentions=discord.AllowedMentions.none(),                 # 不會重新 @ 到任何人
            wait=True,  # 等 Discord 回傳實際建立的訊息，才能確認真的有發出去
        )
        if thread is not None:
            kwargs["thread"] = thread

        try:
            # 最多嘗試 2 次：第一次失敗（Webhook 被刪）就立刻重建並補發
            for attempt in range(2):
                webhook = await self.get_webhook(base_channel)
                try:
                    sent = await webhook.send(**kwargs)
                    log.info("#%s：以 %s 的身分複誦訊息 %s → 新訊息 %s（Webhook %s）",
                             channel.name, member.display_name, message.id, sent.id, webhook.id)
                    asyncio.create_task(self.verify_still_exists(webhook, sent.id, thread, channel.name))
                    break
                except discord.NotFound:
                    await self.invalidate_webhook(base_channel.id, webhook)
                    if attempt == 0:
                        log.warning("#%s 的 Webhook 已失效，正在重新建立並補發…", base_channel.name)
                    else:
                        log.error("#%s 重建 Webhook 後仍發送失敗", base_channel.name)
        except discord.Forbidden:
            log.error("權限不足：請給 Bot『管理 Webhook』與『讀取訊息歷史』權限（#%s）", base_channel.name)
        except discord.HTTPException as e:
            log.error("發送失敗：%s", e)

    # ───────────── 指令 ─────────────

    @app_commands.command(name="刪除webhook", description="刪除本 Bot 建立的 Webhook（限管理員）")
    @app_commands.describe(範圍="要刪除哪裡的 Webhook")
    @app_commands.choices(範圍=[
        app_commands.Choice(name="本頻道", value="channel"),
        app_commands.Choice(name="整個伺服器", value="guild"),
    ])
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def cmd_delete_webhooks(self, interaction: discord.Interaction, 範圍: app_commands.Choice[str]):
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

        mine = [wh for wh in webhooks if wh.user and wh.user.id == self.bot.user.id]
        deleted, failed = 0, 0
        for wh in mine:
            try:
                await wh.delete(reason=f"由 {interaction.user} 使用 /刪除webhook")
                deleted += 1
            except discord.NotFound:
                deleted += 1  # 已經不存在，視同刪除
            except discord.HTTPException:
                failed += 1
                continue
            self.cache.pop(wh.channel_id, None)

        where = "整個伺服器" if 範圍.value == "guild" else "本頻道"
        if not mine:
            msg = f"{where}中沒有本 Bot 建立的 Webhook。"
        else:
            msg = f"已刪除{where}中本 Bot 建立的 Webhook：{deleted} 個。"
            if failed:
                msg += f"\n有 {failed} 個刪除失敗（可能是權限不足）。"
        msg += "\n之後有人按反應時，Bot 會自動重新建立 Webhook 並正常運作。"
        log.info("%s 使用 /刪除webhook（%s）：刪除 %d、失敗 %d", interaction.user, where, deleted, failed)
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="清除webhook快取", description="清除 Bot 記憶體中所有的 Webhook 快取（限管理員）")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def cmd_clear_cache(self, interaction: discord.Interaction):
        count = len(self.cache)
        self.cache.clear()
        log.info("%s 使用 /清除webhook快取：清除 %d 筆", interaction.user, count)
        await interaction.response.send_message(
            f"已清除 {count} 筆 Webhook 快取。\n下次發送時 Bot 會重新向 Discord 查詢或建立 Webhook。", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Echo(bot))
