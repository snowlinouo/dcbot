"""歡迎詞的替換文字與發送（斜線指令、成員加入事件、網頁後台共用）。"""

import discord

PLACEHOLDERS = {
    "{user}": "@提及新成員",
    "{name}": "新成員名稱",
    "{server}": "伺服器名稱",
    "{count}": "目前成員數",
}

WELCOME_HELP = (
    "可用的替換文字：\n"
    "`{user}` → @提及新成員　`{name}` → 新成員名稱\n"
    "`{server}` → 伺服器名稱　`{count}` → 目前成員數"
)


def render_welcome(template: str, member: discord.Member) -> str:
    """把替換文字換成實際內容；用逐一取代而非 str.format，避免訊息中的其他大括號出錯。"""
    replacements = {
        "{user}": member.mention,
        "{name}": member.display_name,
        "{server}": member.guild.name,
        "{count}": str(member.guild.member_count or len(member.guild.members)),
    }
    for key, value in replacements.items():
        template = template.replace(key, value)
    return template[:2000]


async def send_welcome(member: discord.Member, channel: discord.abc.Messageable, template: str) -> None:
    await channel.send(
        render_welcome(template, member),
        # 只允許 @ 到新成員本人，避免歡迎詞裡的 @everyone / 身分組被觸發
        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
    )
