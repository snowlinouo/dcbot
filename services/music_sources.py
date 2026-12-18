"""
音樂來源解析：把使用者輸入的連結或關鍵字變成可以播放的歌曲。

- YouTube、Bilibili：用 yt-dlp 取得音訊串流網址（支援單曲與播放清單）。
- Spotify：Spotify 不提供音訊串流，所以讀取 Spotify 頁面上的歌名與歌手，
  再到 YouTube 搜尋同一首歌播放（不需要 Spotify API 金鑰）。
- 其他文字：當作關鍵字搜尋 YouTube（或 Bilibili）。
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import aiohttp
import yt_dlp

from core import config

log = logging.getLogger("dcbot")

MAX_TRACKS = 500          # 一次最多加入幾首（播放清單）
MIX_LIMIT = 50            # YouTube 合輯（Mix）是自動產生、幾乎無限長的清單，只取前面這幾首
SPOTIFY_EMBED_LIMIT = 100 # 沒有 Spotify API 金鑰時，嵌入頁最多只給這麼多首
SEARCH_CANDIDATES = 5     # 關鍵字搜尋時取前幾個結果備用（第一個播不了就換下一個）

SPOTIFY_RE = re.compile(
    r"(?:https?://open\.spotify\.com/(?:intl-[\w-]+/)?|spotify:)(track|album|playlist|artist)[/:]([A-Za-z0-9]+)")
SPOTIFY_SHORT_RE = re.compile(r"https?://(?:spotify\.link|spoti\.fi)/\S+")
URL_RE = re.compile(r"https?://\S+")
YOUTUBE_RE = re.compile(r"https?://(?:(?:www|m|music)\.)?(?:youtube\.com|youtu\.be)/", re.I)
BILIBILI_RE = re.compile(r"https?://(?:[\w-]+\.)?(?:bilibili\.com|b23\.tv)/", re.I)

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class TrackList(list):
    """resolve() 回傳的歌曲列表；note 是要附在「已加入播放清單」訊息裡的提醒（例如只讀到前 100 首）。"""
    note: str | None = None


class SourceError(Exception):
    """給使用者看的錯誤訊息。"""


@dataclass
class Track:
    title: str
    url: str | None = None              # 可直接交給 yt-dlp 的網址；None = 播放時才搜尋 search
    display_url: str | None = None      # 顯示用的網址（Spotify 歌曲會顯示 Spotify 連結）
    source: str = "YouTube"             # YouTube / Bilibili / Spotify / 其他網站名稱
    duration: float | None = None       # 秒
    thumbnail: str | None = None
    requester: object = None            # discord.Member
    search: str | None = None           # 播放時要搜尋的關鍵字（Spotify 歌曲）
    alternates: list[str] = field(default_factory=list)  # 播不了時改播的備用網址
    uid: int = 0                        # 加入佇列時編號（網頁後台用）

    @property
    def link(self) -> str | None:
        return self.display_url or self.url


def format_duration(seconds: float | None) -> str:
    if not seconds:
        return "直播" if seconds == 0 else "?"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


# ───────────── ffmpeg ─────────────

def find_ffmpeg() -> str | None:
    """依序找 .env 的 FFMPEG_PATH、PATH、winget 安裝位置。"""
    if config.FFMPEG_PATH and os.path.isfile(config.FFMPEG_PATH):
        return config.FFMPEG_PATH
    if found := shutil.which("ffmpeg"):
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    for pattern in (os.path.join(local, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", "ffmpeg.exe"),
                    os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
                    r"C:\ffmpeg\bin\ffmpeg.exe"):
        if matches := sorted(glob.glob(pattern)):
            return matches[-1]
    return None


# ───────────── yt-dlp ─────────────

class _YtdlpLogger:
    """yt-dlp 的訊息改寫到 Bot 的紀錄（預設會直接印到畫面上）。"""

    def debug(self, msg: str) -> None:
        pass

    info = warning = debug

    def error(self, msg: str) -> None:
        log.debug("yt-dlp：%s", msg)


def _ydl_options(**extra) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "logger": _YtdlpLogger(),
        "noplaylist": True,
        "source_address": "0.0.0.0",   # 強制 IPv4，避免部分網路環境連不到
        "js_runtimes": {"deno": {}, "node": {}},  # YouTube 需要 JavaScript 執行環境（已安裝 Node.js）
    }
    if config.YTDLP_COOKIES and os.path.isfile(config.YTDLP_COOKIES):
        opts["cookiefile"] = config.YTDLP_COOKIES
    opts.update(extra)
    return opts


def _extract(query: str, **extra) -> dict:
    for attempt in range(3):
        try:
            with yt_dlp.YoutubeDL(_ydl_options(**extra)) as ydl:
                return ydl.extract_info(query, download=False)
        except yt_dlp.utils.DownloadError as e:
            # Bilibili 偶爾會回 HTTP 412（請求太頻繁），稍等再試
            if "412" not in str(e) or attempt == 2:
                raise
            time.sleep(1.5 * (attempt + 1))


def _clean_error(e: Exception) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
    if "Sign in to confirm your age" in text:
        return "這部影片有年齡限制，需要在 .env 設定 YTDLP_COOKIES 才能播放。"
    if "Private video" in text:
        return "這是私人影片。"
    if "Video unavailable" in text or "deleted" in text:
        return "影片無法播放（可能已刪除或有地區限制）。"
    if "Unsupported URL" in text:
        return "不支援這個網址。"
    return text[:300]


def _source_name(info: dict, url: str) -> str:
    if BILIBILI_RE.match(url):
        return "Bilibili"
    key = (info.get("ie_key") or info.get("extractor_key") or info.get("extractor") or "").lower()
    if "youtube" in key or "youtu" in url:
        return "YouTube"
    if "bili" in key:
        return "Bilibili"
    return info.get("extractor_key") or info.get("extractor") or "網站"


def _entry_url(entry: dict) -> str | None:
    url = entry.get("webpage_url") or entry.get("url")
    if url and not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={entry.get('id') or url}"
    return url


def _thumbnail(info: dict) -> str | None:
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = info.get("thumbnails") or []
    return thumbs[-1].get("url") if thumbs else None


def youtube_playlist(url: str) -> tuple[str, str | None] | None:
    """YouTube 網址裡有 list= 參數 → (播放清單網址, 目前影片 ID)；沒有就回傳 None。"""
    m = YOUTUBE_RE.match(url)
    if not m:
        return None
    query = parse_qs(urlsplit(url).query)
    list_id = (query.get("list") or [""])[0]
    if not list_id:
        return None
    host = "music.youtube.com" if "music.youtube.com" in url else "www.youtube.com"
    if list_id.startswith(("RD", "UL")):  # YouTube 自動產生的合輯（Mix）要從影片網址才讀得到
        video = (query.get("v") or [""])[0]
        if not video:
            return None
        return f"https://{host}/watch?v={video}&list={list_id}", video
    return f"https://{host}/playlist?list={list_id}", (query.get("v") or [None])[0]


async def resolve_url(url: str) -> tuple[str | None, list[Track]]:
    """YouTube / Bilibili / 其他 yt-dlp 支援的網址 → (播放清單名稱或 None, 歌曲)。

    YouTube 的「播放清單中的影片」網址（watch?v=…&list=…）會加入整個清單，從那首開始播，
    前面的歌接在最後面。
    """
    start_video = None
    extra = {}
    if pl := youtube_playlist(url):
        url, start_video = pl
        extra["noplaylist"] = False
    try:
        info = await asyncio.to_thread(_extract, url, extract_flat="in_playlist", **extra)
    except yt_dlp.utils.DownloadError as e:
        raise SourceError(_clean_error(e)) from None
    if info.get("_type") == "playlist" or "entries" in info:
        entries = [x for x in (info.get("entries") or []) if x]
        is_mix = "list=RD" in url or "list=UL" in url
        if is_mix:
            entries = entries[:MIX_LIMIT]
        elif start_video:
            pos = next((i for i, x in enumerate(entries) if x.get("id") == start_video), 0)
            entries = entries[pos:] + entries[:pos]
        tracks = TrackList()
        if len(entries) > MAX_TRACKS:
            tracks.note = f"清單有 {len(entries)} 首，只讀取前 {MAX_TRACKS} 首"
        elif is_mix:
            tracks.note = f"YouTube 合輯是自動產生的，只取前 {MIX_LIMIT} 首"
        for entry in entries[:MAX_TRACKS]:
            if not (entry_url := _entry_url(entry)):
                continue
            title = entry.get("title") or entry_url
            if title in ("[Deleted video]", "[Private video]"):
                continue
            tracks.append(Track(title=title, url=entry_url, source=_source_name(entry, entry_url),
                                duration=entry.get("duration"), thumbnail=_thumbnail(entry)))
        if not tracks:
            raise SourceError("這個播放清單裡沒有可以播放的內容。")
        return info.get("title") or "播放清單", tracks
    page = info.get("webpage_url") or url
    return None, [Track(title=info.get("title") or page, url=page, source=_source_name(info, page),
                        duration=info.get("duration"), thumbnail=_thumbnail(info))]


async def _search_entries(query: str, platform: str, limit: int) -> list[dict]:
    prefix = "bilisearch" if platform == "bilibili" else "ytsearch"
    try:
        info = await asyncio.to_thread(_extract, f"{prefix}{limit}:{query}", extract_flat=True)
    except yt_dlp.utils.DownloadError as e:
        raise SourceError(_clean_error(e)) from None
    entries = [e for e in (info.get("entries") or []) if e and _entry_url(e)]
    if platform == "bilibili":  # Bilibili 搜尋結果可能包含課程等非影片內容
        entries = [e for e in entries if "/video/" in _entry_url(e)]
    if not entries:
        raise SourceError(f"找不到「{query}」的搜尋結果。")
    return entries


def _entry_track(entry: dict, fallback_title: str = "") -> Track:
    url = _entry_url(entry)
    return Track(title=entry.get("title") or fallback_title or url, url=url, source=_source_name(entry, url),
                 duration=entry.get("duration"), thumbnail=_thumbnail(entry))


async def search(query: str, platform: str = "youtube", duration: float | None = None) -> Track:
    """關鍵字搜尋，回傳第一個結果（其餘結果當備用）。duration：優先選長度接近的（Spotify 用）。"""
    entries = await _search_entries(query, platform, SEARCH_CANDIDATES)
    if duration:  # 長度相差 15 秒內的排前面
        entries.sort(key=lambda e: 0 if e.get("duration") and abs(e["duration"] - duration) <= 15 else 1)
    track = _entry_track(entries[0], query)
    track.alternates = [_entry_url(e) for e in entries[1:]]
    return track


async def search_results(query: str, platform: str = "youtube", limit: int = 10) -> list[Track]:
    """關鍵字搜尋，回傳多個結果讓人挑（網頁後台用）。"""
    if platform == "bilibili":  # 每筆都要再讀一次影片資訊，太多會被 Bilibili 限速
        limit = min(limit, 6)
    entries = await _search_entries(query, platform, limit)

    async def detail(entry: dict) -> dict:
        # Bilibili 的搜尋結果只有網址，沒有標題、長度、縮圖 → 逐一讀取影片資訊（同時進行，約 2～3 秒）
        if entry.get("title"):
            return entry
        try:
            info = await asyncio.to_thread(_extract, _entry_url(entry), extract_flat=True)
        except Exception:
            return entry
        if "entries" in info:  # 多 P 影片：標題用整個影片的
            info = {**(next((e for e in info["entries"] if e), None) or {}), "title": info.get("title")}
        return {**entry, **{k: info.get(k) for k in ("title", "duration", "thumbnail", "thumbnails") if info.get(k)}}

    entries = await asyncio.gather(*(detail(e) for e in entries))
    return [_entry_track(e, _entry_url(e)) for e in entries]


async def stream_info(track: Track) -> dict:
    """播放前才取得音訊網址（YouTube 的網址幾小時後就會失效）。回傳 yt-dlp 的 info。"""
    if not track.url:  # Spotify 歌曲：到 YouTube 找同一首
        found = await search(track.search or track.title, duration=track.duration)
        track.url, track.alternates = found.url, found.alternates
        track.thumbnail = track.thumbnail or found.thumbnail
    last_error = "無法播放"
    for url in [track.url, *track.alternates]:
        try:
            info = await asyncio.to_thread(_extract, url, format="bestaudio/best")
        except yt_dlp.utils.DownloadError as e:
            last_error = _clean_error(e)
            continue
        if "entries" in info:  # Bilibili 多 P 影片等
            info = next((e for e in info["entries"] if e), None)
            if not info:
                continue
        if not info.get("url"):
            continue
        if track.source != "Spotify":
            track.title = info.get("title") or track.title
            track.url = info.get("webpage_url") or url
        track.duration = track.duration or info.get("duration")
        track.thumbnail = track.thumbnail or _thumbnail(info)
        if info.get("is_live"):
            track.duration = 0
        return info
    raise SourceError(last_error)


def downloader_command(info: dict, ffmpeg: str | None) -> tuple[list[str], str]:
    """
    串流用的 yt-dlp 指令：把音訊寫到 stdout，再交給 ffmpeg 轉成 Discord 的格式。
    不讓 ffmpeg 直接讀網址，因為 YouTube 要分段請求、Bilibili 要帶 Referer，交給 yt-dlp 處理最穩。
    沿用剛剛取得的 info（--load-info-json），不用再解析一次。回傳 (指令, 暫存檔路徑)。
    """
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".info.json", delete=False) as f:
        json.dump(yt_dlp.YoutubeDL.sanitize_info(info), f)
    cmd = [sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-progress", "--no-part",
           "--load-info-json", f.name, "-f", "bestaudio/best", "-o", "-"]
    if ffmpeg:
        cmd += ["--ffmpeg-location", ffmpeg]  # 直播（HLS）會用到
    if config.YTDLP_COOKIES and os.path.isfile(config.YTDLP_COOKIES):
        cmd += ["--cookies", config.YTDLP_COOKIES]
    return cmd, f.name


# ───────────── Spotify ─────────────

async def _spotify_entity(session: aiohttp.ClientSession, kind: str, sid: str) -> dict:
    async with session.get(f"https://open.spotify.com/embed/{kind}/{sid}") as resp:
        if resp.status == 404:
            raise SourceError("找不到這個 Spotify 項目。")
        if resp.status != 200:
            raise SourceError(f"讀取 Spotify 失敗（HTTP {resp.status}）。")
        html = await resp.text()
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    try:
        return json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise SourceError("讀不懂這個 Spotify 頁面（Spotify 可能改版了）。") from None


_spotify_token: tuple[str, float] | None = None  # (token, 到期時間)


async def _spotify_api_token(session: aiohttp.ClientSession) -> str | None:
    """用 .env 的 Spotify 應用程式金鑰換取 API token（Client Credentials）；沒設定或失敗就回傳 None。"""
    global _spotify_token
    if not (config.SPOTIFY_CLIENT_ID and config.SPOTIFY_CLIENT_SECRET):
        return None
    if _spotify_token and _spotify_token[1] > time.time() + 60:
        return _spotify_token[0]
    auth = aiohttp.BasicAuth(config.SPOTIFY_CLIENT_ID, config.SPOTIFY_CLIENT_SECRET)
    async with session.post("https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
                            auth=auth) as resp:
        if resp.status != 200:
            log.warning("Spotify API 金鑰驗證失敗（HTTP %s），請確認 .env 的 SPOTIFY_CLIENT_ID / SECRET", resp.status)
            return None
        data = await resp.json()
    _spotify_token = (data["access_token"], time.time() + data.get("expires_in", 3600))
    return _spotify_token[0]


async def _spotify_api_tracks(session: aiohttp.ClientSession, kind: str, sid: str) -> tuple[str, list[dict]] | None:
    """用 Spotify Web API 讀完整的播放清單 / 專輯（可超過 100 首）。讀不到（例如 Spotify 官方編輯的清單）回傳 None。"""
    token = await _spotify_api_token(session)
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}"}
    async with session.get(f"https://api.spotify.com/v1/{kind}s/{sid}", headers=headers,
                           params={"fields": "name"} if kind == "playlist" else None) as resp:
        if resp.status != 200:
            log.info("Spotify API 讀不到 %s/%s（HTTP %s），改用嵌入頁", kind, sid, resp.status)
            return None
        name = (await resp.json()).get("name") or "Spotify"
    items: list[dict] = []
    url = f"https://api.spotify.com/v1/{kind}s/{sid}/tracks"
    params = {"limit": 100 if kind == "playlist" else 50}
    while url and len(items) < MAX_TRACKS:
        async with session.get(url, headers=headers, params=params) as resp:
            if resp.status != 200:
                break
            page = await resp.json()
        for item in page.get("items") or []:
            track = item.get("track", item) if kind == "playlist" else item
            if track and track.get("name") and track.get("type", "track") == "track":
                items.append({"title": track["name"], "uri": track.get("uri"), "duration": track.get("duration_ms"),
                              "subtitle": ", ".join(a.get("name", "") for a in track.get("artists") or [])})
        url, params = page.get("next"), None
    return (name, items) if items else None


async def resolve_spotify(text: str) -> tuple[str | None, list[Track]]:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
        m = SPOTIFY_RE.search(text)
        if not m and (short := SPOTIFY_SHORT_RE.search(text)):  # spotify.link 短網址
            async with session.get(short.group(0)) as resp:
                m = SPOTIFY_RE.search(str(resp.url)) or SPOTIFY_RE.search(await resp.text())
        if not m:
            raise SourceError("看不懂這個 Spotify 連結（支援歌曲、專輯、播放清單、藝人）。")
        kind, sid = m.groups()
        full = await _spotify_api_tracks(session, kind, sid) if kind in ("playlist", "album") else None
        entity = None if full else await _spotify_entity(session, kind, sid)

    def make(title, artists, duration_ms, uri):
        track_id = (uri or "").rsplit(":", 1)[-1]
        return Track(title=f"{artists} - {title}" if artists else title, search=f"{artists} {title}".strip(),
                     display_url=f"https://open.spotify.com/track/{track_id}" if track_id else None,
                     source="Spotify", duration=(duration_ms or 0) / 1000 or None)

    if full:
        name, items = full
        tracks = TrackList(make(t["title"], t["subtitle"], t["duration"], t["uri"]) for t in items[:MAX_TRACKS])
        if len(items) > MAX_TRACKS:
            tracks.note = f"只讀取前 {MAX_TRACKS} 首"
        return name, tracks
    if kind == "track":
        artists = ", ".join(a.get("name", "") for a in entity.get("artists") or [])
        return None, [make(entity.get("name") or entity.get("title"), artists, entity.get("duration"),
                           entity.get("uri"))]
    tracks = TrackList(make(t.get("title"), t.get("subtitle"), t.get("duration"), t.get("uri"))
                       for t in (entity.get("trackList") or [])[:MAX_TRACKS] if t.get("title"))
    if kind in ("playlist", "album") and len(entity.get("trackList") or []) >= SPOTIFY_EMBED_LIMIT:
        tracks.note = (f"Spotify 只提供前 {SPOTIFY_EMBED_LIMIT} 首"
                       + ("" if config.SPOTIFY_CLIENT_ID else "（在 .env 設定 Spotify API 金鑰可讀取完整清單）"))
    if not tracks:
        raise SourceError("這個 Spotify 項目裡沒有歌曲。")
    return entity.get("name") or entity.get("title") or "Spotify", tracks


# ───────────── 入口 ─────────────

async def resolve(query: str, platform: str = "youtube") -> tuple[str | None, list[Track]]:
    """使用者輸入 → (播放清單名稱或 None, 歌曲)。"""
    query = query.strip().strip("<>")
    if SPOTIFY_RE.search(query) or SPOTIFY_SHORT_RE.search(query):
        return await resolve_spotify(query)
    if m := URL_RE.search(query):
        return await resolve_url(m.group(0))
    return None, [await search(query, platform)]
