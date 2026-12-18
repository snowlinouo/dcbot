"""讀取 .env 的設定（參考 .env.example）。"""

import os

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


# Discord Bot Token
TOKEN = _env("DISCORD_TOKEN")

# 反應複誦的預設值（各伺服器可在網頁後台另外設定）
#   TARGET_EMOJI：Unicode 表情直接填字元（例如 ➕），自訂表情填名稱或 ID；設成空白 = 任何表情都觸發
#   ALLOWED_CHANNEL_IDS：只在這些頻道運作（逗號分隔頻道 ID），留空 = 所有頻道
TARGET_EMOJI = os.getenv("TARGET_EMOJI", "➕").strip()
ALLOWED_CHANNEL_IDS = {int(c) for c in _env("ALLOWED_CHANNEL_IDS").split(",") if c.strip().isdigit()}

# 網頁後台（CLIENT_SECRET 留空 = 不啟動網頁）
CLIENT_ID = _env("DISCORD_CLIENT_ID")  # 留空 = 自動使用 Bot 的應用程式 ID
CLIENT_SECRET = _env("DISCORD_CLIENT_SECRET")
WEB_BASE_URL = _env("WEB_BASE_URL", "http://localhost:8080")
WEB_HOST = _env("WEB_HOST", "127.0.0.1")
WEB_PORT = int(_env("WEB_PORT", "8080"))

# 音樂功能（選填）
#   FFMPEG_PATH：ffmpeg.exe 的完整路徑；留空 = 自動尋找（PATH、winget 安裝位置）
#   YTDLP_COOKIES：YouTube cookies.txt 的路徑，播放年齡限制影片時才需要
#   SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET：Spotify Developer 應用程式的金鑰；
#     沒填的話 Spotify 播放清單 / 專輯最多只讀得到前 100 首
FFMPEG_PATH = _env("FFMPEG_PATH")
YTDLP_COOKIES = _env("YTDLP_COOKIES")
SPOTIFY_CLIENT_ID = _env("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = _env("SPOTIFY_CLIENT_SECRET")
