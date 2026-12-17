"""
Discord 機器人的進入點：執行 `python bot.py`（或雙擊 start.bat）啟動。

程式結構：
  config.py            讀取 .env 設定
  core/client.py       Bot 本體：載入功能模組、同步斜線指令、啟動網頁後台
  core/tree.py         斜線指令的共用處理（停用指令、錯誤訊息）
  cogs/echo.py         反應複誦、Webhook 指令
  cogs/members.py      成員異動訊息（加入 / 離開 / 禁言 / 踢出 / 停權 / 加入私訊）、/歡迎
  cogs/moderation.py   /禁言、/踢出、/停權 等管理指令
  member_events.py     成員異動訊息的變數、預設內容、Embed 產生與發送
  settings.py          每個伺服器的設定（settings.json）
  web.py               網頁後台
"""

import logging

import config
from core.client import DCBot


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if not config.TOKEN:
        raise SystemExit("找不到 DISCORD_TOKEN，請先把 .env.example 複製成 .env 並填入 Bot Token。")
    DCBot().run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
