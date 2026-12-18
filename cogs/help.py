"""
/help：列出 Bot 的所有斜線指令（依功能分類），或查看單一指令的用法。
指令資料跟網頁的指令介紹頁（/command）共用 core/client.py 的 command_list()。
"""

import discord
from discord import app_commands
from discord.ext import commands

from core import config
from core import settings

# 分類的 Material 圖示 → Discord 上顯示的表情
CATEGORY_EMOJI = {"help": "❓", "group": "👥", "gavel": "🔨", "music_note": "🎵", "webhook": "🔗",
                  "military_tech": "🏅", "more_horiz": "📦"}


def commands_url(name: str | None = None) -> str | None:
    """網頁指令介紹頁的網址；沒有啟動網頁後台就回傳 None。"""
    if not config.CLIENT_SECRET:
        return None
    base = f"{config.WEB_BASE_URL.rstrip('/')}/command"
    return f"{base}#cmd-{name}" if name else base


class Help(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("一般", "help", 0)

    def __init__(self, bot):
        self.bot = bot

    def available(self, guild_id: int | None) -> list[dict]:
        """這個伺服器能用的指令（在網頁後台停用的不列出）。"""
        disabled = settings.get_disabled_commands(guild_id) if guild_id else set()
        return [c for c in self.bot.command_list() if c["name"] not in disabled]

    def link_view(self, name: str | None = None) -> discord.ui.View | None:
        url = commands_url(name)
        if not url:
            return None
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="在網頁查看指令介紹", url=url, emoji="📖"))
        return view

    def overview_embed(self, cmds: list[dict]) -> discord.Embed:
        embed = discord.Embed(title="📖 指令列表", color=discord.Color.blurple(),
                              description="輸入 `/help 指令:名稱` 可以查看單一指令的用法。")
        groups: dict[str, list[dict]] = {}
        for c in cmds:
            groups.setdefault(c["category"], []).append(c)
        for category, items in groups.items():
            emoji = CATEGORY_EMOJI.get(items[0]["icon"], "📦")
            lines, value = [], ""
            for c in items:
                desc = c["description"].split("（")[0]  # 括號裡的權限說明在詳細頁才顯示
                line = f"`/{c['name']}` {desc}"
                if len(value) + len(line) + 1 > 1000:
                    lines.append("…")
                    break
                lines.append(line)
                value = "\n".join(lines)
            embed.add_field(name=f"{emoji} {category}", value="\n".join(lines), inline=False)
        embed.set_footer(text=f"共 {len(cmds)} 個指令")
        return embed

    def detail_embed(self, c: dict) -> discord.Embed:
        embed = discord.Embed(title=f"/{c['name']}", description=c["description"], color=discord.Color.blurple())
        embed.add_field(name="用法", value=f"`{c['usage']}`", inline=False)
        if c["params"]:
            lines = []
            for p in c["params"]:
                tag = "必填" if p["required"] else "選填"
                line = f"**{p['name']}**（{tag}）：{p['description']}"
                if p["choices"]:
                    line += f"\n　可選：{'、'.join(p['choices'])}"
                lines.append(line)
            embed.add_field(name="參數", value="\n".join(lines)[:1024], inline=False)
        embed.add_field(name="分類", value=f"{CATEGORY_EMOJI.get(c['icon'], '📦')} {c['category']}")
        embed.add_field(name="需要權限", value="、".join(c["permissions"]) or "所有人都能用")
        return embed

    @app_commands.command(name="help", description="查看 Bot 的所有指令與用法")
    @app_commands.describe(指令="要查看用法的指令（不填 = 列出全部）")
    async def cmd_help(self, interaction: discord.Interaction, 指令: str | None = None):
        cmds = self.available(interaction.guild_id)
        if 指令:
            name = 指令.strip().lstrip("/")
            match = next((c for c in cmds if c["name"] == name), None)
            if match is None:
                await interaction.response.send_message(f"找不到 `/{name}` 這個指令。", ephemeral=True)
                return
            embed, view = self.detail_embed(match), self.link_view(match["name"])
        else:
            embed, view = self.overview_embed(cmds), self.link_view()
        kwargs = {"embed": embed, "ephemeral": True}
        if view:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    @cmd_help.autocomplete("指令")
    async def help_autocomplete(self, interaction: discord.Interaction, current: str):
        current = current.strip().lstrip("/").lower()
        return [app_commands.Choice(name=f"/{c['name']} — {c['description']}"[:100], value=c["name"])
                for c in self.available(interaction.guild_id)
                if current in c["name"].lower() or current in c["description"].lower()][:25]


async def setup(bot):
    await bot.add_cog(Help(bot))
