"""
音樂功能：在語音頻道播放 YouTube、Spotify、Bilibili 的音樂。

指令：/播放 /暫停 /繼續 /跳過 /停止 /佇列 /正在播放 /循環 /隨機 /音量 /移除
「正在播放」訊息下方有按鈕可以直接操作。來源解析在 services/music_sources.py。
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import random
import subprocess
import sys
import time

import discord
from discord import app_commands
from discord.ext import commands

from services import music_sources as ms
from core import settings
from core.tree import reply

log = logging.getLogger("dcbot")

PRIME_TIMEOUT = 30    # 開始播放 / 跳轉時，最多等幾秒讀到第一段音訊
INFO_MAX_AGE = 1800   # 音訊網址會過期，跳轉時超過這個秒數就重新取得
IDLE_TIMEOUT = 180    # 佇列播完後等幾秒沒有新歌就離開語音頻道
ALONE_TIMEOUT = 60    # 語音頻道只剩 Bot 幾秒後離開
QUEUE_LIMIT = 500
DEFAULT_VOLUME = 20   # %（每個伺服器開始播放時的音量，可用 /音量 或網頁調整）
LOOP_NAMES = {"off": "關閉", "track": "單曲循環", "queue": "佇列循環"}
LOOP_NEXT = {"off": "track", "track": "queue", "queue": "off"}
SOURCE_EMOJI = {"YouTube": "🟥", "Spotify": "🟩", "Bilibili": "🟦"}
COLOR = 0x5865F2


class MusicError(Exception):
    """給使用者看的錯誤訊息。"""


def track_line(track: ms.Track) -> str:
    title = discord.utils.escape_markdown(track.title)[:80]
    text = f"[{title}]({track.link})" if track.link else title
    return f"{SOURCE_EMOJI.get(track.source, '🎵')} {text}（{ms.format_duration(track.duration)}）"


class StreamAudio(discord.FFmpegPCMAudio):
    """yt-dlp 下載音訊 → stdout → ffmpeg 轉成 PCM。結束時兩個程式都會關掉。"""

    def __init__(self, info: dict, ffmpeg: str, start: float = 0.0):
        self._first: bytes | None = None
        cmd, self._info_path = ms.downloader_command(info, ffmpeg)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._downloader = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            stdin=subprocess.DEVNULL, creationflags=flags)
        try:
            # -ss 放在輸入前：從管線讀進來的音訊先丟掉前面 start 秒（跳轉進度用）
            super().__init__(self._downloader.stdout, pipe=True, executable=ffmpeg, options="-vn -loglevel error",
                             before_options=f"-ss {start:.2f}" if start > 0 else None)
        except Exception:
            self._stop_downloader()
            raise

    def _stop_downloader(self) -> None:
        if self._downloader.poll() is None:
            self._downloader.kill()
        try:
            self._downloader.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.remove(self._info_path)
        except OSError:
            pass

    def prime(self) -> bool:
        """先讀到第一段音訊再交給播放器（在背景執行緒呼叫，會等到下載開始）。
        不先讀的話，播放器會在等資料時累積延遲，資料來了再一口氣補送，聽起來像快轉。"""
        self._first = super().read()
        return bool(self._first)

    def read(self) -> bytes:
        if self._first is not None:
            data, self._first = self._first, None
            return data
        return super().read()

    def cleanup(self) -> None:
        super().cleanup()
        self._stop_downloader()


class GuildPlayer:
    """一個伺服器的播放器：佇列、目前歌曲、循環模式、音量。"""

    def __init__(self, cog: Music, guild: discord.Guild, voice: discord.VoiceClient,
                 channel: discord.abc.Messageable):
        self.cog, self.guild, self.voice, self.channel = cog, guild, voice, channel
        self.queue: list[ms.Track] = []
        self.current: ms.Track | None = None
        self.loop = "off"
        self.volume = settings.get_music_volume(guild.id, DEFAULT_VOLUME)  # 沿用這個伺服器上次設定的音量
        self.message: discord.Message | None = None  # 「正在播放」訊息
        self.skipped = False
        self.wake = asyncio.Event()       # 有新歌加入
        self.finished = asyncio.Event()   # 目前這首播完
        self.started_at = 0.0             # 用來計算播放進度
        self.paused_at: float | None = None
        self.info: dict | None = None     # 目前這首的 yt-dlp 資訊（跳轉時重開串流用）
        self.info_at = 0.0
        self.seeking = False
        self.alone_task: asyncio.Task | None = None
        self.task = asyncio.create_task(self.run())

    # ───── 狀態 ─────

    @property
    def elapsed(self) -> float:
        end = self.paused_at or time.monotonic()
        return max(0.0, end - self.started_at)

    @property
    def paused(self) -> bool:
        return self.voice.is_paused()

    def add(self, tracks: list[ms.Track], front: bool = False) -> int:
        room = QUEUE_LIMIT - len(self.queue)
        tracks = tracks[:max(room, 0)]
        for track in tracks:  # 網頁後台用編號指定佇列中的歌（避免畫面過時時刪錯首）
            track.uid = next(self.cog.uids)
        if front:
            self.queue[0:0] = tracks
        else:
            self.queue.extend(tracks)
        self.wake.set()
        return len(tracks)

    # ───── 操作 ─────

    def pause(self) -> bool:
        if self.voice.is_playing():
            self.voice.pause()
            self.paused_at = time.monotonic()
            return True
        return False

    def resume(self) -> bool:
        if self.voice.is_paused():
            self.voice.resume()
            if self.paused_at:
                self.started_at += time.monotonic() - self.paused_at
            self.paused_at = None
            return True
        return False

    def skip(self) -> bool:
        if self.voice.is_playing() or self.voice.is_paused():
            self.skipped = True
            self.voice.stop()
            return True
        return False

    async def open_stream(self, info: dict, start: float = 0.0) -> discord.PCMVolumeTransformer:
        try:
            stream = StreamAudio(info, self.cog.ffmpeg, start)
        except Exception as e:
            log.exception("開啟音訊串流失敗：%s", info.get("title"))
            raise MusicError(f"無法開啟音訊串流（{e}）") from None
        try:
            ok = await asyncio.wait_for(asyncio.to_thread(stream.prime), PRIME_TIMEOUT)
        except Exception:  # 逾時或讀取錯誤（cleanup 會關掉程式，讓背景執行緒的讀取結束）
            ok = False
        if not ok:
            stream.cleanup()
            raise MusicError("讀取音訊失敗或逾時，請稍後再試。")
        return discord.PCMVolumeTransformer(stream, volume=self.volume / 100)

    async def seek(self, position: float) -> float:
        """跳到這首歌的第 position 秒。新串流準備好之前原本的會繼續播，回傳實際的位置。"""
        track = self.current
        if not track or not self.info or not (self.voice.is_playing() or self.voice.is_paused()):
            raise MusicError("目前沒有播放中的歌曲。")
        if not track.duration:
            raise MusicError("這首歌是直播或長度不明，無法調整進度。")
        if self.seeking:
            raise MusicError("正在調整進度，請稍等一下。")
        position = min(max(0.0, float(position)), max(track.duration - 1, 0))
        self.seeking = True
        try:
            if time.monotonic() - self.info_at > INFO_MAX_AGE:
                try:
                    self.info, self.info_at = await ms.stream_info(track), time.monotonic()
                except ms.SourceError as e:
                    raise MusicError(str(e)) from None
            source = await self.open_stream(self.info, position)
            if self.current is not track or not (self.voice.is_playing() or self.voice.is_paused()):
                source.cleanup()  # 準備期間換歌或停止了
                raise MusicError("歌曲已經換了，沒有調整進度。")
            was_paused = self.voice.is_paused()
            old = self.voice.source
            self.voice.source = source  # 換音源時 discord.py 會自動繼續播放
            if was_paused:
                self.voice.pause()
            if old is not None:
                old.cleanup()
            now = time.monotonic()
            self.started_at = now - position
            self.paused_at = now if was_paused else None
            return position
        finally:
            self.seeking = False

    def set_volume(self, percent: int) -> None:
        self.volume = percent
        settings.set_music_volume(self.guild.id, percent)
        if isinstance(self.voice.source, discord.PCMVolumeTransformer):
            self.voice.source.volume = percent / 100

    async def stop(self) -> None:
        """清空佇列並離開語音頻道。"""
        self.queue.clear()
        self.task.cancel()
        await self.cleanup()

    async def cleanup(self) -> None:
        if self.cog.players.get(self.guild.id) is self:
            del self.cog.players[self.guild.id]
        if self.alone_task:
            self.alone_task.cancel()
        await self.clear_message()
        if self.voice.is_connected():
            await self.voice.disconnect(force=True)

    # ───── 播放迴圈 ─────

    async def run(self) -> None:
        try:
            while self.voice.is_connected():
                if not self.queue:
                    self.wake.clear()
                    try:
                        await asyncio.wait_for(self.wake.wait(), IDLE_TIMEOUT)
                    except asyncio.TimeoutError:
                        await self.say("💤 佇列已播完一段時間，先離開語音頻道了。")
                        break
                    continue
                track = self.queue.pop(0)
                if not await self.play(track):
                    pass  # 播不了的歌不放回佇列，避免循環模式一直重試
                elif self.skipped:
                    if self.loop == "queue":
                        self.queue.append(track)
                elif self.loop == "track":
                    self.queue.insert(0, track)
                elif self.loop == "queue":
                    self.queue.append(track)
                self.current = None
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("音樂播放器發生錯誤（%s）", self.guild.name)
            await self.say("⚠️ 播放器發生錯誤，已停止播放。")
        finally:
            await self.cleanup()

    async def play(self, track: ms.Track) -> bool:
        """播放一首歌直到結束；回傳 False 代表這首播不了。"""
        self.current, self.skipped = track, False
        try:
            info = await ms.stream_info(track)
        except ms.SourceError as e:
            await self.say(f"⚠️ 無法播放 **{discord.utils.escape_markdown(track.title)}**：{e}")
            return False
        if not self.voice.is_connected():
            return False
        try:
            source = await self.open_stream(info)
        except MusicError as e:
            await self.say(f"⚠️ 無法播放 **{discord.utils.escape_markdown(track.title)}**：{e}")
            return False
        if not self.voice.is_connected():
            source.cleanup()
            return False
        self.info, self.info_at = info, time.monotonic()
        loop = asyncio.get_running_loop()

        def after(error: Exception | None) -> None:
            if error:
                log.error("播放 %s 時發生錯誤：%s", track.title, error)
            loop.call_soon_threadsafe(self.finished.set)

        self.finished.clear()
        self.voice.play(source, after=after)
        self.started_at, self.paused_at = time.monotonic(), None
        log.info("[%s] 播放：%s（%s）", self.guild.name, track.title, track.url)
        await self.send_now_playing()
        await self.finished.wait()
        return True

    # ───── 訊息 ─────

    async def say(self, text: str) -> None:
        try:
            await self.channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    def now_playing_embed(self, progress: bool = False) -> discord.Embed:
        track = self.current
        embed = discord.Embed(title="⏸️ 已暫停" if self.paused else "🎶 正在播放", color=COLOR,
                              description=track_line(track) if track else "沒有播放中的歌曲")
        if not track:
            return embed
        if progress and track.duration:
            ratio = min(self.elapsed / track.duration, 1)
            bar = "▬" * int(ratio * 16) + "🔘" + "▬" * (16 - int(ratio * 16))
            embed.add_field(name="進度", value=f"`{ms.format_duration(self.elapsed) if self.elapsed >= 1 else '0:00'}` "
                                              f"{bar} `{ms.format_duration(track.duration)}`", inline=False)
        if track.requester:
            embed.add_field(name="點播", value=track.requester.mention)
        embed.add_field(name="來源", value=track.source)
        embed.add_field(name="音量", value=f"{self.volume}%")
        embed.add_field(name="循環", value=LOOP_NAMES[self.loop])
        embed.add_field(name="佇列", value=f"還有 {len(self.queue)} 首")
        if self.queue:
            embed.add_field(name="下一首", value=track_line(self.queue[0]), inline=False)
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)
        return embed

    async def send_now_playing(self) -> None:
        await self.clear_message(delete=True)
        try:
            self.message = await self.channel.send(embed=self.now_playing_embed(), view=PlayerControls(self),
                                                   allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            self.message = None

    async def refresh_message(self) -> None:
        if self.message:
            try:
                await self.message.edit(embed=self.now_playing_embed(), view=PlayerControls(self))
            except discord.HTTPException:
                pass

    async def clear_message(self, delete: bool = False) -> None:
        """上一則「正在播放」：換歌時刪掉，停止時拿掉按鈕。"""
        if not self.message:
            return
        try:
            if delete:
                await self.message.delete()
            else:
                await self.message.edit(view=None)
        except discord.HTTPException:
            pass
        self.message = None


class PlayerControls(discord.ui.View):
    """「正在播放」訊息下方的按鈕。"""

    def __init__(self, player: GuildPlayer):
        super().__init__(timeout=None)
        self.player = player
        self.pause_button.emoji = "▶️" if player.paused else "⏸️"
        self.pause_button.label = "繼續" if player.paused else "暫停"
        self.loop_button.label = LOOP_NAMES[player.loop]
        self.loop_button.style = (discord.ButtonStyle.secondary if player.loop == "off"
                                  else discord.ButtonStyle.success)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.player.cog.players.get(interaction.guild_id) is not self.player:
            await reply(interaction, "這個播放器已經結束了。")
            return False
        if err := same_channel_error(interaction, self.player):
            await reply(interaction, err)
            return False
        return True

    @discord.ui.button(emoji="⏸️", label="暫停", style=discord.ButtonStyle.primary)
    async def pause_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not (self.player.pause() or self.player.resume()):
            return await reply(interaction, "目前沒有播放中的歌曲。")
        await interaction.response.edit_message(embed=self.player.now_playing_embed(),
                                                view=PlayerControls(self.player))

    @discord.ui.button(emoji="⏭️", label="跳過", style=discord.ButtonStyle.secondary)
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self.player.skip()
        await self.player.say(f"⏭️ {interaction.user.mention} 跳過了這首歌。")

    @discord.ui.button(emoji="🔁", label="循環", style=discord.ButtonStyle.secondary)
    async def loop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.player.loop = LOOP_NEXT[self.player.loop]
        await interaction.response.edit_message(embed=self.player.now_playing_embed(),
                                                view=PlayerControls(self.player))

    @discord.ui.button(emoji="⏹️", label="停止", style=discord.ButtonStyle.danger)
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await self.player.say(f"⏹️ {interaction.user.mention} 停止了播放並清空佇列。")
        await self.player.stop()

    @discord.ui.button(emoji="📜", label="佇列", style=discord.ButtonStyle.secondary)
    async def queue_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=queue_embed(self.player), ephemeral=True)


def same_channel_error(interaction: discord.Interaction, player: GuildPlayer | None) -> str | None:
    """操作播放器的人要和 Bot 在同一個語音頻道。"""
    voice = getattr(interaction.user, "voice", None)
    if not voice or not voice.channel:
        return "請先加入語音頻道。"
    if player and player.voice.channel and voice.channel.id != player.voice.channel.id:
        return f"請先加入 Bot 所在的語音頻道 {player.voice.channel.mention}。"
    return None


def queue_embed(player: GuildPlayer, page: int = 1) -> discord.Embed:
    per_page = 15
    pages = max(1, -(-len(player.queue) // per_page))
    page = min(max(page, 1), pages)
    embed = discord.Embed(title="📜 播放佇列", color=COLOR)
    if player.current:
        embed.add_field(name="正在播放", value=track_line(player.current), inline=False)
    start = (page - 1) * per_page
    lines = [f"`{i}.` {track_line(t)}" for i, t in enumerate(player.queue[start:start + per_page], start + 1)]
    embed.add_field(name=f"接下來（共 {len(player.queue)} 首）", value="\n".join(lines) or "佇列是空的", inline=False)
    total = sum(t.duration or 0 for t in player.queue)
    embed.set_footer(text=f"第 {page}/{pages} 頁 · 總長約 {ms.format_duration(total) if total else '0:00'}"
                          f" · 循環：{LOOP_NAMES[player.loop]} · 音量 {player.volume}%")
    return embed


class Music(commands.Cog):
    # 網頁後台「機器人設定」的指令分類（名稱、Material 圖示、排序）
    category = ("音樂", "music_note", 3)

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self.uids = itertools.count(1)
        self.ffmpeg = ms.find_ffmpeg()
        if self.ffmpeg:
            log.info("音樂功能使用 ffmpeg：%s", self.ffmpeg)
        else:
            log.warning("找不到 ffmpeg，音樂功能無法播放（請安裝 ffmpeg 或在 .env 設定 FFMPEG_PATH）")

    async def cog_unload(self) -> None:
        for player in list(self.players.values()):
            await player.stop()

    def get_player(self, interaction: discord.Interaction) -> GuildPlayer | None:
        return self.players.get(interaction.guild_id)

    async def check_player(self, interaction: discord.Interaction, need_track: bool = True) -> GuildPlayer | None:
        """取得播放器並檢查操作的人在同一個語音頻道；不行就回覆原因並回傳 None。"""
        player = self.get_player(interaction)
        if not player:
            await reply(interaction, "目前沒有在播放音樂，用 `/播放` 點一首歌吧！")
            return None
        if err := same_channel_error(interaction, player):
            await reply(interaction, err)
            return None
        if need_track and not player.current:
            await reply(interaction, "目前沒有播放中的歌曲。")
            return None
        return player

    # ───── /播放 ─────

    @app_commands.command(name="播放", description="播放 YouTube、Spotify、Bilibili 的音樂（貼上網址或輸入關鍵字）")
    @app_commands.describe(歌曲="網址（歌曲、專輯、播放清單）或搜尋關鍵字",
                           搜尋平台="輸入關鍵字時要到哪裡搜尋（預設 YouTube）",
                           插隊="加到佇列最前面，下一首就播")
    @app_commands.choices(搜尋平台=[app_commands.Choice(name="YouTube", value="youtube"),
                                    app_commands.Choice(name="Bilibili", value="bilibili")])
    @app_commands.guild_only()
    async def cmd_play(self, interaction: discord.Interaction, 歌曲: app_commands.Range[str, 1, 500],
                       搜尋平台: app_commands.Choice[str] | None = None, 插隊: bool = False):
        player = self.get_player(interaction)
        if err := same_channel_error(interaction, player):
            return await reply(interaction, err)
        try:
            self.check_can_play(player, interaction.user.voice.channel)
        except MusicError as e:
            return await reply(interaction, str(e))

        await interaction.response.defer(thinking=True)
        try:
            embed, _ = await self.enqueue(interaction.guild, interaction.user, interaction.user.voice.channel,
                                          interaction.channel, 歌曲, 搜尋平台.value if 搜尋平台 else "youtube", 插隊)
        except MusicError as e:
            return await interaction.followup.send(f"⚠️ {e}", allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(embed=embed)

    # ───── 點播（斜線指令和網頁後台共用） ─────

    def check_can_play(self, player: GuildPlayer | None, channel) -> None:
        """還沒開始解析前的檢查：ffmpeg、語音頻道權限、佇列上限。"""
        if not self.ffmpeg:
            raise MusicError("Bot 主機沒有安裝 ffmpeg，暫時無法播放音樂。")
        if not player:
            perms = channel.permissions_for(channel.guild.me)
            missing = [name for name, ok in (("連接", perms.connect), ("說話", perms.speak)) if not ok]
            if missing:
                raise MusicError(f"Bot 在 {channel.mention} 缺少權限：{'、'.join(missing)}。")
            if channel.user_limit and len(channel.members) >= channel.user_limit and not perms.move_members:
                raise MusicError(f"{channel.mention} 已經滿了。")
        if player and len(player.queue) >= QUEUE_LIMIT:
            raise MusicError(f"佇列已經有 {QUEUE_LIMIT} 首了，請先等它播一些。")

    async def enqueue(self, guild: discord.Guild, member: discord.Member, voice_channel,
                      text_channel: discord.abc.Messageable, query: str, platform: str,
                      front: bool) -> tuple[discord.Embed, str]:
        """解析 → 需要的話加入語音頻道 → 加進佇列。回傳（要發的 Embed, 給網頁看的簡短說明）。"""
        try:
            playlist, tracks = await ms.resolve(query, platform)
        except ms.SourceError as e:
            raise MusicError(str(e)) from None
        except Exception:
            log.exception("解析音樂來源失敗：%s", query)
            raise MusicError("讀取這個來源時發生錯誤，請換個網址或關鍵字試試。") from None
        for track in tracks:
            track.requester = member

        player = self.players.get(guild.id)  # 解析期間可能有人建立或結束了播放器
        if not player:
            if voice_channel is None:
                raise MusicError("播放器剛好結束了，請再點播一次。")
            try:
                voice = await voice_channel.connect(self_deaf=True, timeout=20)
            except (discord.ClientException, asyncio.TimeoutError, discord.HTTPException) as e:
                log.warning("加入語音頻道失敗：%s", e)
                raise MusicError(f"無法加入 {voice_channel.mention}，請稍後再試。") from None
            player = GuildPlayer(self, guild, voice, text_channel)
            self.players[guild.id] = player
        else:
            player.channel = text_channel

        playing = player.current is not None
        added = player.add(tracks, front=front)
        if added == 0:
            raise MusicError(f"佇列已經有 {QUEUE_LIMIT} 首了。")
        if playlist:
            note = getattr(tracks, "note", None)
            lines = [f"**{discord.utils.escape_markdown(playlist)}**",
                     f"共 {added} 首" + (f"（佇列快滿了，只加入前 {added} 首）" if added < len(tracks) else "")]
            if note:
                lines.append(f"-# {note}")
            embed = discord.Embed(color=COLOR, title=("⏭️ 播放清單已插隊" if front and playing else "📥 已加入播放清單"),
                                  description="\n".join(lines))
            first = tracks[0]
            embed.add_field(name="第一首" if playing else "即將播放", value=track_line(first), inline=False)
            total = sum(t.duration or 0 for t in tracks[:added])
            if total:
                embed.add_field(name="總長度", value=ms.format_duration(total))
            if first.thumbnail:
                embed.set_thumbnail(url=first.thumbnail)
            summary = f"已加入播放清單「{playlist}」，共 {added} 首" + (f"（{note}）" if note else "")
        else:
            track = tracks[0]
            title = ("⏭️ 已插隊到下一首" if front else "📥 已加入佇列") if playing else "🎶 即將播放"
            embed = discord.Embed(color=COLOR, description=track_line(track), title=title)
            if playing:
                position = 1 if front else len(player.queue)
                embed.add_field(name="佇列位置", value=f"第 {position} 首")
            if track.thumbnail:
                embed.set_thumbnail(url=track.thumbnail)
            summary = f"{title.split(' ', 1)[1]}：{track.title}"
        embed.set_footer(text=f"由 {member.display_name} 點播", icon_url=member.display_avatar.url)
        if playing:
            await player.refresh_message()
        return embed, summary

    # ───── 網頁後台 ─────

    @staticmethod
    def track_dict(track: ms.Track) -> dict:
        req = track.requester
        return {
            "uid": track.uid, "title": track.title, "link": track.link, "source": track.source,
            "duration": track.duration, "thumbnail": track.thumbnail,
            "requester": {"name": req.display_name, "avatar": req.display_avatar.url} if req else None,
        }

    def web_state(self, guild: discord.Guild) -> dict:
        """網頁後台「音樂」頁的即時狀態。"""
        player = self.players.get(guild.id)
        state = {"ffmpeg": bool(self.ffmpeg), "active": player is not None}
        if not player:
            return state
        voice = player.voice
        channel = voice.channel
        current = None
        if player.current:
            current = self.track_dict(player.current)
            current["elapsed"] = round(player.elapsed, 1)
            current["loading"] = not (voice.is_playing() or voice.is_paused())
            current["seeking"] = player.seeking
        state.update({
            "channel": {"id": str(channel.id), "name": channel.name,
                        "listeners": sum(not m.bot for m in channel.members)} if channel else None,
            "paused": player.paused,
            "loop": player.loop,
            "volume": player.volume,
            "current": current,
            "queue": [self.track_dict(t) for t in player.queue],
            "total": sum(t.duration or 0 for t in player.queue),
        })
        return state

    async def web_play(self, guild: discord.Guild, member: discord.Member, query: str, platform: str,
                       front: bool, voice_channel=None) -> str:
        """網頁後台點播。還沒在播放時加入指定的語音頻道（沒指定就用點播者所在的頻道）。"""
        player = self.players.get(guild.id)
        if not player:
            voice_channel = voice_channel or (member.voice.channel if member.voice else None)
            if voice_channel is None:
                raise MusicError("請選擇要加入的語音頻道（或先自己加入一個語音頻道）。")
        else:
            voice_channel = player.voice.channel
        self.check_can_play(player, voice_channel)
        # 網頁點播的通知發在語音頻道的文字聊天室；已經在播放時沿用原本的頻道
        text_channel = player.channel if player else voice_channel
        embed, summary = await self.enqueue(guild, member, voice_channel, text_channel, query, platform, front)
        embed.set_footer(text=f"由 {member.display_name} 從網頁後台點播", icon_url=member.display_avatar.url)
        try:
            await text_channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        log.info("%s 從網頁後台點播（%s）：%s", member, guild.name, query)
        return summary

    async def web_action(self, guild: discord.Guild, member: discord.Member, action: str, value=None) -> str:
        """網頁後台的播放控制，回傳結果說明；做不到就丟出 MusicError。"""
        player = self.players.get(guild.id)
        if not player:
            raise MusicError("目前沒有在播放音樂。")
        who = member.mention

        def find(uid) -> int:
            for i, t in enumerate(player.queue):
                if str(t.uid) == str(uid):
                    return i
            raise MusicError("佇列已經變動，找不到這首歌，請重新整理。")

        if action == "pause":
            if not player.pause():
                raise MusicError("目前沒有播放中的歌曲。")
            await player.say(f"⏸️ {who} 從網頁後台暫停了播放。")
            result = "已暫停"
        elif action == "resume":
            if not player.resume():
                raise MusicError("目前沒有暫停。")
            await player.say(f"▶️ {who} 從網頁後台繼續播放。")
            result = "繼續播放"
        elif action == "skip":
            if not player.current:
                raise MusicError("目前沒有播放中的歌曲。")
            title = player.current.title
            player.skip()
            await player.say(f"⏭️ {who} 從網頁後台跳過了 **{discord.utils.escape_markdown(title)}**。")
            return f"已跳過：{title}"
        elif action == "stop":
            await player.say(f"⏹️ {who} 從網頁後台停止了播放並清空佇列。")
            await player.stop()
            return "已停止播放並離開語音頻道"
        elif action == "seek":
            try:
                target = float(value)
            except (TypeError, ValueError):
                raise MusicError("時間不正確。") from None
            position = await player.seek(target)
            await player.say(f"⏩ {who} 從網頁後台把進度調到 `{ms.format_duration(position) if position >= 1 else '0:00'}`。")
            return f"已跳到 {ms.format_duration(position) if position >= 1 else '0:00'}"
        elif action == "loop":
            if value not in LOOP_NAMES:
                raise MusicError("循環模式不正確。")
            player.loop = value
            result = f"循環模式：{LOOP_NAMES[value]}"
        elif action == "volume":
            try:
                percent = int(value)
            except (TypeError, ValueError):
                raise MusicError("音量不正確。") from None
            player.set_volume(min(max(percent, 1), 200))
            result = f"音量：{player.volume}%"
        elif action == "shuffle":
            if len(player.queue) < 2:
                raise MusicError("佇列裡的歌不到 2 首，不用打亂。")
            random.shuffle(player.queue)
            result = f"已打亂佇列裡的 {len(player.queue)} 首歌"
        elif action == "clear":
            count = len(player.queue)
            player.queue.clear()
            await player.say(f"🧹 {who} 從網頁後台清空了佇列（{count} 首）。")
            result = f"已清空佇列（{count} 首）"
        elif action == "remove":
            track = player.queue.pop(find(value))
            result = f"已從佇列移除：{track.title}"
        elif action in ("front", "play_now"):
            track = player.queue.pop(find(value))
            player.queue.insert(0, track)
            if action == "play_now" and player.current:
                player.skip()
                await player.say(f"⏭️ {who} 從網頁後台改播 **{discord.utils.escape_markdown(track.title)}**。")
                return f"立即播放：{track.title}"
            result = f"已移到下一首：{track.title}"
        else:
            raise MusicError("不支援的操作。")
        await player.refresh_message()
        return result

    # ───── 控制 ─────

    @app_commands.command(name="暫停", description="暫停播放")
    @app_commands.guild_only()
    async def cmd_pause(self, interaction: discord.Interaction):
        if not (player := await self.check_player(interaction)):
            return
        if not player.pause():
            return await reply(interaction, "已經是暫停狀態了，用 `/繼續` 繼續播放。")
        await interaction.response.send_message(f"⏸️ {interaction.user.mention} 暫停了播放。",
                                                allowed_mentions=discord.AllowedMentions.none())
        await player.refresh_message()

    @app_commands.command(name="繼續", description="繼續播放")
    @app_commands.guild_only()
    async def cmd_resume(self, interaction: discord.Interaction):
        if not (player := await self.check_player(interaction)):
            return
        if not player.resume():
            return await reply(interaction, "目前沒有暫停。")
        await interaction.response.send_message(f"▶️ {interaction.user.mention} 繼續播放。",
                                                allowed_mentions=discord.AllowedMentions.none())
        await player.refresh_message()

    @app_commands.command(name="跳過", description="跳過目前這首歌")
    @app_commands.guild_only()
    async def cmd_skip(self, interaction: discord.Interaction):
        if not (player := await self.check_player(interaction)):
            return
        title = player.current.title
        player.skip()
        await interaction.response.send_message(f"⏭️ {interaction.user.mention} 跳過了 **{discord.utils.escape_markdown(title)}**。",
                                                allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="停止", description="停止播放、清空佇列並離開語音頻道")
    @app_commands.guild_only()
    async def cmd_stop(self, interaction: discord.Interaction):
        if not (player := await self.check_player(interaction, need_track=False)):
            return
        await interaction.response.send_message(f"⏹️ {interaction.user.mention} 停止了播放並清空佇列。",
                                                allowed_mentions=discord.AllowedMentions.none())
        await player.stop()

    @app_commands.command(name="佇列", description="查看接下來要播放的歌曲")
    @app_commands.describe(頁數="第幾頁（每頁 15 首）")
    @app_commands.guild_only()
    async def cmd_queue(self, interaction: discord.Interaction, 頁數: app_commands.Range[int, 1, 100] = 1):
        player = self.get_player(interaction)
        if not player:
            return await reply(interaction, "目前沒有在播放音樂。")
        await interaction.response.send_message(embed=queue_embed(player, 頁數), ephemeral=True)

    @app_commands.command(name="正在播放", description="查看目前播放的歌曲和進度")
    @app_commands.guild_only()
    async def cmd_now(self, interaction: discord.Interaction):
        player = self.get_player(interaction)
        if not player or not player.current:
            return await reply(interaction, "目前沒有播放中的歌曲。")
        await interaction.response.send_message(embed=player.now_playing_embed(progress=True), ephemeral=True)

    @app_commands.command(name="循環", description="設定循環模式")
    @app_commands.describe(模式="關閉 / 單曲循環 / 佇列循環")
    @app_commands.choices(模式=[app_commands.Choice(name=n, value=k) for k, n in LOOP_NAMES.items()])
    @app_commands.guild_only()
    async def cmd_loop(self, interaction: discord.Interaction, 模式: app_commands.Choice[str]):
        if not (player := await self.check_player(interaction, need_track=False)):
            return
        player.loop = 模式.value
        await interaction.response.send_message(f"🔁 循環模式：**{模式.name}**")
        await player.refresh_message()

    @app_commands.command(name="隨機", description="把佇列裡的歌曲隨機排序")
    @app_commands.guild_only()
    async def cmd_shuffle(self, interaction: discord.Interaction):
        if not (player := await self.check_player(interaction, need_track=False)):
            return
        if len(player.queue) < 2:
            return await reply(interaction, "佇列裡的歌不到 2 首，不用打亂。")
        random.shuffle(player.queue)
        await interaction.response.send_message(f"🔀 已打亂佇列裡的 {len(player.queue)} 首歌。")
        await player.refresh_message()

    @app_commands.command(name="音量", description="調整音量（1～200%，預設 20%，會記住這個伺服器的設定）")
    @app_commands.describe(百分比="1～200")
    @app_commands.guild_only()
    async def cmd_volume(self, interaction: discord.Interaction, 百分比: app_commands.Range[int, 1, 200]):
        if not (player := await self.check_player(interaction, need_track=False)):
            return
        player.set_volume(百分比)
        await interaction.response.send_message(f"🔊 音量已調整為 **{百分比}%**。")
        await player.refresh_message()

    @app_commands.command(name="移除", description="從佇列移除一首歌")
    @app_commands.describe(位置="佇列中的位置（用 /佇列 查看）")
    @app_commands.guild_only()
    async def cmd_remove(self, interaction: discord.Interaction, 位置: app_commands.Range[int, 1, QUEUE_LIMIT]):
        if not (player := await self.check_player(interaction, need_track=False)):
            return
        if 位置 > len(player.queue):
            return await reply(interaction, f"佇列只有 {len(player.queue)} 首。")
        track = player.queue.pop(位置 - 1)
        await interaction.response.send_message(f"🗑️ 已從佇列移除 {track_line(track)}",
                                                allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
        await player.refresh_message()

    # ───── 語音頻道狀態 ─────

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState):
        player = self.players.get(member.guild.id)
        if not player:
            return
        if member.id == self.bot.user.id:
            if after.channel is None:  # Bot 被踢出語音頻道
                player.task.cancel()
            return
        channel = player.voice.channel
        if not channel:
            return
        listeners = [m for m in channel.members if not m.bot]
        if not listeners and not player.alone_task:
            player.alone_task = asyncio.create_task(self._leave_when_alone(player))
        elif listeners and player.alone_task:
            player.alone_task.cancel()
            player.alone_task = None

    async def _leave_when_alone(self, player: GuildPlayer) -> None:
        try:
            await asyncio.sleep(ALONE_TIMEOUT)
        except asyncio.CancelledError:
            return
        player.alone_task = None
        channel = player.voice.channel
        if self.players.get(player.guild.id) is player and channel and not [m for m in channel.members if not m.bot]:
            await player.say("👋 語音頻道裡沒有人了，先離開囉。")
            await player.stop()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
