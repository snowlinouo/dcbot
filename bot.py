"""
Discord 機器人的進入點：執行 `python bot.py`（或雙擊 scripts/start.bat）啟動。

程式結構：
  bot.py                  進入點（本檔）
  core/                   核心
    config.py             讀取 .env 設定
    settings.py           每個伺服器的設定（data/settings.json）
    client.py             Bot 本體：載入功能模組、同步斜線指令、啟動網頁後台
    tree.py               斜線指令的共用處理（停用指令、錯誤訊息）
  cogs/                   斜線指令與事件（每個功能一個檔案）
    echo.py               反應複誦、Webhook 指令
    members.py            成員異動訊息、/歡迎
    moderation.py         /禁言、/踢出、/停權 等管理指令
    music.py              音樂播放
  services/               Cog 和網頁後台共用的邏輯
    member_events.py      成員異動訊息的變數、預設內容、Embed 產生與發送
    music_sources.py      解析 YouTube / Spotify / Bilibili 連結與搜尋
  web/                    網頁後台
    dashboard.py          頁面與 API
    static/               CSS、JS、圖片
  scripts/                start.bat / stop.bat / autostart.bat
  data/                   執行時產生的資料（settings.json、bot.lock）
"""

import logging
import os
import sys
from pathlib import Path

from core import config
from core.client import DCBot

# 同一時間只能有一個 Bot 在執行（否則每則訊息都會被回應兩次）。
# 執行中會鎖住這個檔案，並把 PID 寫在裡面，stop.bat 用它來停止 Bot。
LOCK_FILE = Path(__file__).resolve().parent / "data" / "bot.lock"
ALREADY_RUNNING = 3  # 結束代碼：已經有一個 Bot 在執行


def acquire_single_instance_lock():
    """鎖住 bot.lock；已經被別的 Bot 鎖住就回傳 None。程式結束時系統會自動解鎖。"""
    LOCK_FILE.parent.mkdir(exist_ok=True)
    f = open(LOCK_FILE, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(1 << 30)  # 鎖在離 PID 文字很遠的位置（1 GB 處，不佔空間），讓 stop.bat 仍然讀得到 PID
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if not config.TOKEN:
        raise SystemExit("找不到 DISCORD_TOKEN，請先把 .env.example 複製成 .env 並填入 Bot Token。")
    lock = acquire_single_instance_lock()
    if lock is None:
        print("Bot 已經在執行中（可能是開機自動執行的那一個），不會再啟動第二個。\n"
              "要停止原本的 Bot，請執行 scripts\\stop.bat。", file=sys.stderr)
        sys.exit(ALREADY_RUNNING)
    DCBot().run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
