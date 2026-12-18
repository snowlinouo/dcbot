"""
等級系統：成員發訊息得到經驗值、升級時發公告、到達指定等級自動給身分組獎勵。
規則與設定格式見 services/levels.py；網頁後台有「等級」設定頁和公開的排行榜。

指令：/等級、/排行榜、/給予經驗值、/移除經驗值
"""

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from core import config
from core import settings
from core.tree import reply
from services import levels as lv

log = logging.getLogger("dcbot")

LEADERBOARD_SIZE = 10  # /排行榜 顯示幾名


def member_name(member: discord.abc.User) -> str:
    return getattr(member, "display_name", None) or member.name


def member_avatar(member: discord.abc.User) -> str:
    return member.display_avatar.replace(size=128).url


def leaderboard_url(guild_id: int) -> str | None:
    """網頁排行榜的網址；沒有啟動網頁後台就回傳 None。"""
    return f"{config.WEB_BASE_URL.rstrip('/')}/leaderboard/{guild_id}" if config.CLIENT_SECRET else None


class Levels(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("等級", "military_tech", 5)

    def __init__(self, bot):
        self.bot = bot

    # ───────────── 得到經驗值 ─────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        if not isinstance(message.author, discord.Member):
            return
        cfg = settings.get_levels(message.guild.id)
        if not cfg["enabled"]:
            return
        channel = message.channel
        # 討論串照它所在的頻道算
        channel_id = (channel.parent_id or channel.id) if isinstance(channel, discord.Thread) else channel.id
        member = message.author
        allowed = lv.can_earn(cfg, channel_id, {r.id for r in member.roles})
        old, new = settings.record_message(message.guild.id, member.id, name=member_name(member),
                                           avatar=member_avatar(member), now=time.time(),
                                           multiplier=cfg["multiplier"], can_earn=allowed)
        if new != old:
            await self.level_changed(member, old, new, cfg, channel=channel)

    async def level_changed(self, member: discord.Member, old_xp: int, new_xp: int, cfg: dict | None = None, *,
                            channel: discord.abc.Messageable | None = None, announce: bool = True) -> None:
        """經驗值改變後：等級有變就同步身分組獎勵，升級就發公告。"""
        cfg = cfg or settings.get_levels(member.guild.id)
        old_level, new_level = lv.level_of(old_xp), lv.level_of(new_xp)
        if old_level == new_level:
            return
        await self.sync_rewards(member, new_level, cfg)
        if announce and new_level > old_level:
            await self.announce(member, new_level, new_xp, cfg, channel)

    async def sync_rewards(self, member: discord.Member, level: int, cfg: dict | None = None) -> None:
        cfg = cfg or settings.get_levels(member.guild.id)
        rewards = settings.get_level_rewards(member.guild.id)
        if not rewards:
            return
        add, remove = lv.reward_changes(rewards, level, cfg["reward_mode"], cfg["remove_on_loss"],
                                        {r.id for r in member.roles})
        guild = member.guild
        add_roles = [r for r in map(guild.get_role, add) if r and r.is_assignable()]
        remove_roles = [r for r in map(guild.get_role, remove) if r and r.is_assignable()]
        try:
            if add_roles:
                await member.add_roles(*add_roles, reason=f"等級獎勵：到達 {level} 等")
            if remove_roles:
                await member.remove_roles(*remove_roles, reason=f"等級獎勵：目前 {level} 等")
        except discord.HTTPException as e:
            log.warning("更新 %s 在 %s 的等級身分組失敗（Bot 需要「管理身分組」權限，且身分組要在 Bot 之下）：%s",
                        member, guild.name, e)

    async def announce(self, member: discord.Member, level: int, xp: int, cfg: dict,
                       channel: discord.abc.Messageable | None) -> None:
        mode = cfg["announce"]
        if mode == "off" or not cfg["message"].strip():
            return
        if mode == "dm":
            destination = member
        elif mode == "channel":
            destination = member.guild.get_channel(cfg["announce_channel_id"] or 0)
        else:
            destination = channel
        if destination is None:
            return
        rank = settings.member_rank(member.guild.id, member.id)
        text = lv.render(cfg["message"], {
            "{player}": member.mention, "{user_name}": member_name(member), "{level}": str(level),
            "{xp}": f"{xp:,}", "{rank}": f"#{rank}" if rank else "-", "{server}": member.guild.name,
        })[:2000]
        try:
            await destination.send(text, allowed_mentions=discord.AllowedMentions(users=[member], everyone=False,
                                                                                    roles=False))
        except discord.HTTPException as e:
            log.info("發送 %s 的升級公告失敗：%s", member, e)

    # ───────────── 指令 ─────────────

    def rank_embed(self, member: discord.Member) -> discord.Embed:
        info = settings.get_member_level(member.guild.id, member.id)
        level, current, needed = lv.level_info(info["xp"])
        color = member.color if member.color.value else discord.Color.blurple()
        embed = discord.Embed(color=color, description=f"{lv.progress_bar(current, needed)}\n"
                                                       f"**{current:,}** / {needed:,} XP（距離 {level + 1} 等還差 {needed - current:,}）")
        embed.set_author(name=member_name(member), icon_url=member.display_avatar.url)
        embed.add_field(name="排名", value=f"#{info['rank']}" if info["rank"] else "尚未上榜")
        embed.add_field(name="等級", value=str(level))
        embed.add_field(name="總經驗值", value=f"{info['xp']:,}")
        embed.add_field(name="訊息數", value=f"{info['messages']:,}")
        return embed

    def leaderboard_view(self, guild_id: int) -> discord.ui.View | None:
        url = leaderboard_url(guild_id)
        if not url:
            return None
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="查看完整排行榜", url=url, emoji="🏆"))
        return view

    async def require_enabled(self, interaction: discord.Interaction) -> bool:
        if settings.get_levels(interaction.guild_id)["enabled"]:
            return True
        await reply(interaction, "這個伺服器還沒有啟用等級系統（管理員可以在網頁後台的「等級」頁開啟）。")
        return False

    @app_commands.command(name="等級", description="查看你或其他成員的等級與排名")
    @app_commands.describe(成員="要查看的成員（不填 = 自己）")
    @app_commands.guild_only()
    async def cmd_rank(self, interaction: discord.Interaction, 成員: discord.Member | None = None):
        if not await self.require_enabled(interaction):
            return
        member = 成員 or interaction.user
        if member.bot:
            return await reply(interaction, "機器人不會得到經驗值。")
        await interaction.response.send_message(embed=self.rank_embed(member),
                                                allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="排行榜", description="查看這個伺服器的等級排行榜")
    @app_commands.guild_only()
    async def cmd_leaderboard(self, interaction: discord.Interaction):
        if not await self.require_enabled(interaction):
            return
        guild = interaction.guild
        rows = settings.leaderboard(guild.id, LEADERBOARD_SIZE)
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []
        for row in rows:
            m = guild.get_member(row["user_id"])
            name = m.mention if m else (row["name"] or f"<@{row['user_id']}>")
            badge = medals.get(row["rank"], f"`#{row['rank']}`")
            lines.append(f"{badge} {name}　"
                         f"**{lv.level_of(row['xp'])}** 等 · {row['xp']:,} XP")
        embed = discord.Embed(title=f"🏆 {guild.name} 排行榜", color=discord.Color.gold(),
                              description="\n".join(lines) or "還沒有人得到經驗值，多聊天就會上榜！")
        me = settings.get_member_level(guild.id, interaction.user.id)
        if me["rank"]:
            embed.set_footer(text=f"你目前第 {me['rank']} 名，{lv.level_of(me['xp'])} 等")
        kwargs = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
        if view := self.leaderboard_view(guild.id):
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    async def change_xp(self, interaction: discord.Interaction, member: discord.Member, amount: int) -> None:
        if member.bot:
            return await reply(interaction, "機器人不會得到經驗值。")
        old, new = settings.add_member_xp(interaction.guild_id, member.id, amount,
                                          name=member_name(member), avatar=member_avatar(member))
        await self.level_changed(member, old, new, channel=interaction.channel, announce=False)
        verb = "給予" if amount > 0 else "移除"
        log.info("%s %s了 %s %d 經驗值（%d → %d）", interaction.user, verb, member, abs(amount), old, new)
        await reply(interaction, f"已{verb} {member.mention} {abs(new - old):,} 經驗值："
                                 f"{old:,} → **{new:,}** XP（{lv.level_of(old)} → **{lv.level_of(new)}** 等）。")

    @app_commands.command(name="給予經驗值", description="給成員經驗值（需要「管理伺服器」權限）")
    @app_commands.describe(成員="要給予經驗值的成員", 數量="經驗值數量")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def cmd_give_xp(self, interaction: discord.Interaction, 成員: discord.Member,
                          數量: app_commands.Range[int, 1, 1_000_000]):
        await self.change_xp(interaction, 成員, 數量)

    @app_commands.command(name="移除經驗值", description="移除成員的經驗值（需要「管理伺服器」權限）")
    @app_commands.describe(成員="要移除經驗值的成員", 數量="經驗值數量")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def cmd_remove_xp(self, interaction: discord.Interaction, 成員: discord.Member,
                            數量: app_commands.Range[int, 1, 1_000_000]):
        await self.change_xp(interaction, 成員, -數量)


async def setup(bot):
    await bot.add_cog(Levels(bot))
