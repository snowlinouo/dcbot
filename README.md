# dcbot

一個 Discord 機器人，附有可以用 Discord 帳號登入的網頁後台。

| 功能 | 說明 |
|---|---|
| **反應複誦** | 成員在訊息上按 ➕，Bot 會用該成員的伺服器頭像與暱稱，把那則訊息再發一次 |
| **成員異動訊息** | 成員加入、離開、被禁言、踢出、停權時自動發送訊息，可附加 Embed 卡片；也能私訊新成員 |
| **管理指令** | `/禁言`、`/解除禁言`、`/踢出`、`/停權`、`/解除停權` |
| **等級** | 成員發訊息得到經驗值升級（規則同 MEE6），升級公告、身分組獎勵、公開的網頁排行榜 |
| **音樂** | 在語音頻道播放 YouTube、Spotify、Bilibili 的歌曲、專輯、播放清單，或直接用關鍵字搜尋 |
| **網頁後台** | 用 Discord 登入，管理以上所有設定，還能分別開關每個斜線指令 |

## 目錄

1. [快速開始](#一快速開始)
2. [功能說明](#二功能說明)
3. [斜線指令一覽](#三斜線指令一覽)
4. [網頁後台](#四網頁後台)
5. [用自己的網域對外開放（Cloudflare Tunnel）](#五用自己的網域對外開放cloudflare-tunnel)
6. [設定檔](#六設定檔)
7. [專案結構](#七專案結構)
8. [疑難排解](#八疑難排解)

---

## 一、快速開始

### 1. 建立 Bot（Discord Developer Portal）

1. 到 https://discord.com/developers/applications → **New Application**
2. 左側 **Bot**：
   - 按 **Reset Token**，複製 Token（等一下填進 `.env`）
   - 往下開啟 **Privileged Gateway Intents** 的
     - ✅ **SERVER MEMBERS INTENT**（成員加入 / 離開）
     - ✅ **MESSAGE CONTENT INTENT**（讀取要複誦的訊息）
3. 左側 **OAuth2 → URL Generator**：
   - Scopes：勾 `bot`、`applications.commands`
   - Bot Permissions：勾下表的權限
   - 用瀏覽器打開產生的網址，把 Bot 邀請到伺服器

| 權限 | 用途 |
|---|---|
| View Channels（檢視頻道） | 基本 |
| Send Messages（傳送訊息） | 成員異動訊息 |
| Embed Links（嵌入連結） | Embed 卡片 |
| Read Message History（讀取訊息歷史） | 反應複誦 |
| Manage Webhooks（管理 Webhook） | 反應複誦 |
| Send Messages in Threads（在討論串中傳送訊息） | 在討論串裡複誦 |
| View Audit Log（檢視審核日誌） | 分辨「踢出」和「離開」、找出禁言 / 停權的執行者 |
| Moderate Members（禁言成員） | `/禁言` |
| Kick Members（踢出成員） | `/踢出` |
| Ban Members（停權成員） | `/停權` |
| Connect（連接） | 音樂：加入語音頻道 |
| Speak（說話） | 音樂：播放 |

> Bot 已經在伺服器裡、之後才新增功能的話，不用重新邀請：到「伺服器設定 → 身分組」，在 Bot 的身分組勾上缺少的權限就好。
> 網頁後台「所有伺服器」頁的「邀請 Bot」連結也已經包含上面全部的權限。

### 2. 安裝與啟動（Windows）

1. 安裝 Python 3.10 以上（安裝時勾選 *Add Python to PATH*）
   - 要用音樂功能的話，另外安裝 **FFmpeg** 和 **Node.js**（YouTube 需要），用 PowerShell 執行：
     `winget install Gyan.FFmpeg` 、 `winget install OpenJS.NodeJS.LTS`
2. 把 `.env.example` 複製一份，改名為 `.env`，填入 `DISCORD_TOKEN=你的Token`
3. 雙擊 `scripts\start.bat`（第一次會自動建立虛擬環境並安裝套件）

看到 `已登入：...` 就代表成功。斜線指令會在 Bot 上線時自動同步到每個伺服器。

手動啟動：

```powershell
pip install -r requirements.txt
python bot.py
```

### 3. 開機自動執行（選用）

用 Windows 的「工作排程器」在開機時於背景啟動 Bot，**不用登入**也會執行，沒有視窗。
`scripts\autostart.bat` 會把紀錄寫到 `logs\bot.log`，Bot 意外結束時 30 秒後自動重新啟動。

**設定**：用「以系統管理員身分執行」的 PowerShell，在專案資料夾執行（請先用 `scripts\start.bat` 跑過一次，建立好 `.venv`）：

```powershell
$repo = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument "/c `"$repo\scripts\autostart.bat`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtStartup; $trigger.Delay = "PT30S"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName dcbot -Action $action -Trigger $trigger -Principal $principal -Settings $settings
```

- 以你自己的帳號身分執行（不需要儲存密碼），開機後等 30 秒讓網路先連上。
- 沒有執行時間上限（工作排程器預設 3 天會強制停止，這裡已關掉）。

**常用操作**（PowerShell）：

| 要做什麼 | 指令 |
|---|---|
| 查看紀錄 | `Get-Content logs\bot.log -Tail 30 -Wait -Encoding UTF8` |
| 停止 Bot | 雙擊 `scripts\stop.bat` |
| 在背景啟動 | `Start-ScheduledTask dcbot` |
| 改完程式後重新啟動 | 先執行 `scripts\stop.bat`，再 `Start-ScheduledTask dcbot` |
| 取消開機自動執行 | `Unregister-ScheduledTask dcbot`（需系統管理員） |

> 同一時間只會有一個 Bot 在執行（兩個同時執行會重複回應）。背景的 Bot 在跑時雙擊 `scripts\start.bat`，會提示「Bot 已經在執行中」並結束；
> 要用 `start.bat` 看即時畫面，請先執行 `stop.bat`（都在 `scripts\` 資料夾）。
> 反過來，用 `start.bat` 開著 Bot 時，背景的自動執行會每 5 分鐘檢查一次，等它關掉後再接手。

---

## 二、功能說明

### 反應複誦

成員在訊息上按 ➕（可自訂），Bot 透過 Webhook，用**該成員的伺服器暱稱與伺服器頭像**（沒設定就用帳號本身的）把訊息的文字再發一次。

- 訊息沒有文字但有附件時，改送附件連結。
- 複誦的訊息不會觸發任何 @ 提及。
- 支援討論串、論壇、語音頻道的文字聊天。
- 觸發的表情、運作的頻道、開關，可以在網頁後台的「**反應複誦**」頁設定（沒設定過的伺服器用 `.env` 的預設值）。

### 成員異動訊息

成員有異動時，Bot 會在指定頻道自動發送訊息。在網頁後台的「**成員異動訊息**」頁設定。

| 事件 | 什麼時候發送 |
|---|---|
| 加入 | 有人加入伺服器 |
| 離開 | 有人離開伺服器（被踢出或停權時改發對應的訊息，不會重複發送） |
| 禁言 | 有人被禁言（`/禁言` 或 Discord 內建的禁言都算） |
| 踢出 | 有人被踢出（需要 Bot 有「檢視審核日誌」權限，否則會被當成「離開」） |
| 停權 | 有人被停權（`/停權` 或 Discord 內建的停權都算） |
| 加入私訊 | 新成員加入時私訊給他本人（對方關閉了伺服器成員私訊就收不到） |

每種事件各自可以設定：

- 開關、發送頻道（加入私訊不需要）
- 訊息文字（可以留空，只送 Embed）
- **Embed 卡片**：顏色、作者（名稱、圖示、連結）、標題與標題連結、內容、自訂欄位（可並排、排序，最多 25 個）、右上角縮圖、大圖、頁尾（文字、圖示）、顯示發送時間

頁面右邊有仿 Discord 的**即時預覽**；下方可以「儲存並發送測試」（用你自己當主角）或「換回預設內容」。

**可用的變數**：點選任一輸入框，下方會出現「插入可用參數」選單，點一下就會插入到游標位置（文字欄位的選單可以搜尋）。

文字欄位（訊息文字、作者名稱、標題、內容、自訂欄位、頁尾文字）：

| 變數 | 換成 | 變數 | 換成 |
|---|---|---|---|
| `{user}` | 標記成員 | `{server}` | 伺服器名稱 |
| `{user_name}` | 使用者名稱 | `{member_count}` | 目前成員人數 |
| `{user_display_name}` | 顯示名稱（有伺服器暱稱就用暱稱） | `{reason}` | 原因 |
| `{user_id}` | 使用者 ID | `{moderator}` | 執行者（標記） |
| `{user_created}` | 帳號建立日期（台灣時間） | `{moderator_name}` | 執行者（名稱） |
| | | `{duration}` | 禁言時長 |

網址欄位（作者圖示與連結、標題連結、縮圖、大圖、頁尾圖示）：`{user_avatar}` 成員頭像網址、`{server_icon}` 伺服器圖示網址。

- `{moderator}`、`{moderator_name}`、`{reason}` 只用在禁言 / 踢出 / 停權；`{duration}` 只用在禁言。
- 網址欄位（圖示、縮圖、大圖、連結）可以填 `{user_avatar}`、`{server_icon}`，或 `https://` 開頭的網址；不是網址的內容會被略過。
- 訊息只會 @ 到主角本人，不會觸發 @everyone 或身分組。加入 / 離開不會對 Bot 帳號發送。

### 管理指令

| 指令 | 說明 |
|---|---|
| `/禁言 成員 時長 [原因]` | 禁言 60 秒～28 天 |
| `/解除禁言 成員` | 解除禁言 |
| `/踢出 成員 [原因]` | 踢出伺服器 |
| `/停權 使用者 [刪除訊息] [原因]` | 停權，不在伺服器裡的人也可以；可一併刪除他最近 1 小時 / 24 小時 / 7 天的訊息 |
| `/解除停權 使用者id` | 解除停權 |

- 下指令的人和 Bot 都要有對應的權限（禁言成員 / 踢出成員 / 停權成員）。
- 對方的身分組必須比你和 Bot 都低；也不能對伺服器擁有者或自己使用。不符合時 Bot 會說明原因。
- 原因會寫進審核日誌，也會顯示在禁言 / 踢出 / 停權訊息的 `{reason}`；`{moderator}` 會顯示**真正下指令的人**，而不是 Bot。
- 處分後是否要在頻道發送訊息，由「成員異動訊息」的設定決定。

### `/歡迎`：用指令設定歡迎詞

不想開網頁時，可以用 `/歡迎`（限管理員）快速設定「加入」訊息。先在「動作」選一項，Bot 會再用選單或按鈕帶你完成：

| 動作 | 接下來 |
|---|---|
| 設定歡迎詞 | 從選單選頻道，再跳出輸入視窗填寫訊息文字（可換行），送出後自動啟用 |
| 開啟／關閉 | 顯示目前狀態，按「啟用」或「停用」按鈕切換 |
| 查看目前設定 | 顯示狀態、頻道與訊息文字 |
| 發送測試 | 用你自己當作新成員，在歡迎頻道實際發送一次 |

Embed 卡片請到網頁後台編輯。

### 等級

成員在伺服器發訊息就會得到經驗值，累積到一定程度升級。預設**關閉**，到網頁後台的「**等級**」頁（或總覽頁的狀態標籤）開啟。

- 每則訊息隨機得到 **15～25** 經驗值（乘上倍率），同一個人**每 60 秒最多計算一次**，洗版不會加更多。
- 從 L 級升到下一級需要 **5 × L² + 50 × L + 100** 經驗值（跟 MEE6 相同）：

  | 升級 | 需要的經驗值 | 累計總經驗值 |
  |---|---|---|
  | 0 → 1 | 100 | 100 |
  | 1 → 2 | 155 | 255 |
  | 5 → 6 | 475 | 1,625 |
  | 10 → 11 | 1,100 | 5,775 |
  | 20 → 21 | 3,100 | 26,950 |

網頁後台「等級」頁可以設定：

| 設定 | 說明 |
|---|---|
| 升級公告 | 發到：停用 / 目前頻道 / 私人訊息 / 自訂頻道；訊息可用 `{player}` `{user_name}` `{level}` `{xp}` `{rank}` `{server}` |
| 身分組獎勵 | 到達指定等級自動給身分組；可選「累積之前的獎勵」或「只保留最高等級的獎勵」，以及等級下降時是否拿掉 |
| 經驗值倍率 | x0.25 ～ x3 |
| 無經驗值身分組 / 頻道 | 「全部允許，除了勾選的」或「只允許勾選的」；討論串跟著它所在的頻道 |
| 公開排行榜 | 開啟：任何人用連結就能看；關閉：要用 Discord 登入、而且是伺服器成員才能看 |
| 重設經驗值 | 清除所有成員的經驗值與訊息數 |

**排行榜網頁**：`WEB_BASE_URL/leaderboard/伺服器ID`（`/排行榜` 指令下方有按鈕）。
顯示排名、頭像、訊息數、經驗值、等級與升級進度環；登入後會標出你自己、顯示你的等級卡片，有管理權限的人還會看到管理員工具。

| 指令 | 說明 | 誰能用 |
|---|---|---|
| `/等級 [成員]` | 查看自己或別人的等級、排名、升級進度 | 所有人 |
| `/排行榜` | 前 10 名，附完整排行榜網頁的連結 | 所有人 |
| `/給予經驗值 成員 數量`、`/移除經驗值 成員 數量` | 調整成員的經驗值（會同步身分組獎勵，不發升級公告） | 有「管理伺服器」權限的人 |

> 身分組獎勵需要 Bot 有「**管理身分組**」權限，而且 Bot 的身分組要排在獎勵身分組**之上**。

### 音樂

先加入語音頻道，再用 `/播放`，Bot 就會進到你的語音頻道開始播放。

| 可以貼的東西 | 怎麼播 |
|---|---|
| YouTube 影片、播放清單（`youtube.com`、`youtu.be`、`music.youtube.com`） | 直接播放 |
| Bilibili 影片（`bilibili.com`、`b23.tv` 短網址） | 直接播放 |
| Spotify 歌曲、專輯、播放清單、藝人（`open.spotify.com`、`spotify.link` 短網址） | Spotify 不開放音訊串流，所以 Bot 會讀取歌名與歌手，到 YouTube 找同一首來播（優先選長度相同的版本） |
| 一般文字 | 用關鍵字搜尋 YouTube；`搜尋平台` 選 Bilibili 就改搜尋 Bilibili |

- 播放清單一次最多加入 500 首，佇列上限也是 500 首。
- **播放清單**：
  - YouTube 貼「清單裡某部影片」的網址（`watch?v=…&list=…`）會加入整個清單，從那首開始播，前面的歌接在最後。
  - YouTube 自動產生的合輯（Mix，`list=RD…`）只取前 50 首。
  - Spotify 播放清單 / 專輯預設最多讀前 100 首；要讀完整清單，到 [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) 建立應用程式，
    把金鑰填進 `.env` 的 `SPOTIFY_CLIENT_ID`、`SPOTIFY_CLIENT_SECRET`（Spotify 官方編輯的清單 API 不開放，仍然只有前 100 首）。
- 第一個搜尋結果播不了（例如有年齡限制）時，會自動改播下一個結果。
- 每首歌開始時會發一則「正在播放」訊息，下面有 **暫停／繼續、跳過、循環、停止、佇列** 按鈕。
- 只有和 Bot 在**同一個語音頻道**的人才能操作。
- 佇列播完 3 分鐘沒有新歌，或語音頻道裡只剩 Bot 1 分鐘，Bot 會自動離開。
- 網頁後台的「**音樂**」頁也能控制播放（見下方說明），操作會在 Discord 發通知讓大家知道。
- 年齡限制的 YouTube 影片需要登入才能播：用瀏覽器擴充功能匯出 YouTube 的 `cookies.txt`，在 `.env` 填入 `YTDLP_COOKIES=檔案路徑`。

| 指令 | 說明 |
|---|---|
| `/播放 歌曲 [搜尋平台] [插隊]` | 網址或關鍵字；`插隊` 選 True 會排到下一首 |
| `/暫停`、`/繼續` | 暫停 / 繼續播放 |
| `/跳過` | 跳過目前這首 |
| `/停止` | 停止播放、清空佇列並離開語音頻道 |
| `/佇列 [頁數]` | 查看接下來的歌（每頁 15 首） |
| `/正在播放` | 目前的歌曲和播放進度 |
| `/循環 模式` | 關閉 / 單曲循環 / 佇列循環 |
| `/隨機` | 打亂佇列順序 |
| `/音量 百分比` | 1～200%（預設 20%）；每個伺服器會記住最後設定的音量，下次播放沿用 |
| `/移除 位置` | 從佇列移除一首歌 |

**網頁後台的「音樂」頁**（機器人管理員才能用，不需要在語音頻道裡）：

- 即時顯示正在播放的歌曲、進度、點播者，以及整個播放佇列（每 2 秒更新）
- 暫停／繼續、跳過、停止、循環模式、音量滑桿
- 佇列中每首歌可以「立即播放」「移到下一首」「移除」，也可以隨機排序或清空佇列
- 搜尋 YouTube / Bilibili 後挑一首「加入佇列」或「插隊」，也可以直接貼網址（含 Spotify）
- 還沒在播放時，可以選擇 Bot 要加入哪個語音頻道（預設是你目前所在的頻道），點播通知會發在該語音頻道的文字聊天室

### Webhook 管理

反應複誦是透過 Bot 建立的 Webhook 發送的。Webhook 被手動刪除或發送異常時，可以：

- 網頁後台的「**Webhook 管理**」頁：查看 Bot 建立的 Webhook、清除快取、刪除單一或全部 Webhook
- 指令 `/刪除webhook`（本頻道 / 整個伺服器）、`/清除webhook快取`（限管理員）

刪除後，下次有人按反應時 Bot 會自動重新建立。

---

## 三、斜線指令一覽

| 指令 | 說明 | 誰能用 |
|---|---|---|
| `/help [指令]` | 依分類列出所有指令；指定指令時顯示它的用法、參數與需要的權限 | 所有人 |
| `/歡迎` | 設定「加入」訊息 | 管理員 |
| `/禁言`、`/解除禁言` | 禁言 / 解除禁言 | 有「禁言成員」權限的人 |
| `/踢出` | 踢出成員 | 有「踢出成員」權限的人 |
| `/停權`、`/解除停權` | 停權 / 解除停權 | 有「停權成員」權限的人 |
| `/刪除webhook` | 刪除 Bot 建立的 Webhook | 管理員 |
| `/清除webhook快取` | 清除 Webhook 快取 | 管理員 |
| `/等級`、`/排行榜` | 等級與排行榜（見上方「等級」） | 所有人 |
| `/給予經驗值`、`/移除經驗值` | 調整成員經驗值 | 有「管理伺服器」權限的人 |
| `/播放`、`/暫停`、`/繼續`、`/跳過`、`/停止`、`/佇列`、`/正在播放`、`/循環`、`/隨機`、`/音量`、`/移除` | 音樂（見上方「音樂」） | 所有人（操作播放要在同一個語音頻道） |

網頁上也有不用登入就能看的**指令介紹頁**：`WEB_BASE_URL/command`，可以搜尋指令、查看參數說明（`/help` 的訊息下方有按鈕連過去）。

每個指令都可以在網頁後台的「**機器人設定**」頁分別關閉（關掉的指令也不會出現在該伺服器的 `/help` 裡）。關閉的指令會從**該伺服器**的指令列表中移除（其他伺服器不受影響）；
關閉指令不會停掉功能本身，例如關掉 `/歡迎` 後，加入訊息仍會照網頁上的設定發送。

---

## 四、網頁後台

用瀏覽器登入 Discord 帳號，就能管理 Bot 所在伺服器的設定。只有該伺服器的「**機器人管理員**」才看得到、改得了那個伺服器；
權限每次都以 Bot 看到的即時資料檢查。機器人管理員包含：

- 擁有「**管理伺服器**」或「**管理員**」權限的成員（自動）
- 擁有「機器人設定」頁指定的「**其他機器人管理員身分組**」的成員。這個名單只有擁有「管理伺服器」權限的人可以修改，
  被指定的機器人管理員看得到但改不了，避免自己再加其他人。

| 頁面 | 內容 |
|---|---|
| 總覽 | 各功能的狀態 |
| 成員異動訊息 | 6 種事件的訊息與 Embed 卡片、即時預覽 |
| 反應複誦 | 開關、觸發表情、運作頻道 |
| 等級 | 升級公告、身分組獎勵、經驗值倍率、無經驗值身分組 / 頻道、排行榜公開設定、重設經驗值 |
| 音樂 | 正在播放、播放控制、播放佇列、搜尋點播 |
| 排行榜（`/leaderboard/伺服器ID`） | 公開的等級排行榜（可設定為只限成員） |
| 指令介紹（`/command`） | 公開頁面：所有指令的說明、用法、參數、需要的權限，可搜尋 |
| Webhook 管理 | 查看 / 刪除 Bot 建立的 Webhook、清除快取 |
| 機器人設定 | 機器人管理員身分組、每個斜線指令的開關 |

網頁跟 Bot 跑在同一個程式裡，啟動 Bot 就會一起啟動。啟用步驟：

1. Developer Portal → 你的應用程式 → **OAuth2**
   - **Client Secret**：按 Reset Secret，複製後填進 `.env` 的 `DISCORD_CLIENT_SECRET`
   - **Redirects**：按 Add Redirect，填 `WEB_BASE_URL` 後面加上 `/callback`（預設是 `http://localhost:8080/callback`），記得按 Save
2. 重新啟動 Bot，看到 `網頁後台已啟動：...` 後，用瀏覽器打開該網址
3. 按「使用 Discord 登入」→ 選擇伺服器 → 修改設定 → 儲存

- 伺服器列表也會顯示你有管理權限、但 Bot 還沒加入的伺服器，點一下就能邀請 Bot。
- 介面採用 Google 的 Material Design 3，會跟著系統自動切換淺色 / 深色。
- 登入狀態存在記憶體裡，Bot 重開後要重新登入。
- 預設只有執行 Bot 的這台電腦打得開網頁。要讓其他人從外面用網址連入，請看下一節。

---

## 五、用自己的網域對外開放（Cloudflare Tunnel）

網域在 Cloudflare 的話，可以用免費的 **Cloudflare Tunnel** 讓 `https://bot.你的網域` 連到這台電腦上的網頁：
不用開路由器的 port、不會公開家裡的 IP，HTTPS 憑證由 Cloudflare 自動處理，Bot 的程式也不用改。

> Bot 和網頁仍然在這台電腦上執行，**電腦關機就會下線**。

1. **建立 Tunnel**：Cloudflare 後台 → **Zero Trust** → **Networks** → **Tunnels** → **Create a tunnel**
   → 類型選 **Cloudflared** → 取個名字（例如 `dcbot`）
2. **安裝連接程式**：環境選 **Windows**，照畫面下載安裝 cloudflared，再用「以系統管理員身分執行」的 PowerShell
   貼上畫面給的 `cloudflared.exe service install ...` 指令。它會變成 Windows 服務，開機自動執行；畫面下方顯示 **Connected** 就代表連上了。
3. **設定網址**：在 **Public Hostname**（或 Tunnel 設定裡的 Published application routes）新增
   - Subdomain：`bot`（可自訂）、Domain：選你的網域
   - Service：Type 選 **HTTP**，URL 填 **`127.0.0.1:8080`**
     （請填 `127.0.0.1` 而不是 `localhost`，避免 cloudflared 改用 IPv6 而連不上）
4. **修改 `.env`**：
   ```
   WEB_BASE_URL=https://bot.你的網域
   WEB_HOST=127.0.0.1
   WEB_PORT=8080
   ```
   `WEB_HOST` 維持 `127.0.0.1` 即可，只接受 cloudflared 從本機轉過來的連線，比較安全。
5. **Discord Developer Portal** → OAuth2 → **Redirects** 加入 `https://bot.你的網域/callback`，按 Save。
6. 重新啟動 Bot，打開 `https://bot.你的網域` 登入。

任何人都打得開登入頁，但只有該伺服器的機器人管理員（見上方「網頁後台」），才看得到、改得了該伺服器。

---

## 六、設定檔

### `.env`（參考 `.env.example`）

| 變數 | 說明 | 預設 |
|---|---|---|
| `DISCORD_TOKEN` | Bot Token（必填） | |
| `TARGET_EMOJI` | 反應複誦的預設觸發表情；自訂表情填名稱或 ID；設成空白 = 任何表情 | `➕` |
| `ALLOWED_CHANNEL_IDS` | 反應複誦預設只在這些頻道運作（逗號分隔 ID）；留空 = 所有頻道 | 空 |
| `DISCORD_CLIENT_SECRET` | 網頁後台用的 OAuth2 Client Secret；留空 = 不啟動網頁 | 空 |
| `DISCORD_CLIENT_ID` | 網頁後台用的應用程式 ID（選填，留空會自動使用 Bot 的） | 空 |
| `WEB_BASE_URL` | 網頁後台的網址 | `http://localhost:8080` |
| `WEB_HOST` / `WEB_PORT` | 網頁後台監聽的位址 / 連接埠 | `127.0.0.1` / `8080` |
| `FFMPEG_PATH` | 音樂：`ffmpeg.exe` 的完整路徑；留空 = 自動尋找（PATH、winget 安裝位置） | 空 |
| `YTDLP_COOKIES` | 音樂：YouTube 的 `cookies.txt` 路徑，播放年齡限制影片才需要 | 空 |
| `SPOTIFY_CLIENT_ID`、`SPOTIFY_CLIENT_SECRET` | 音樂：Spotify 應用程式金鑰，讀取超過 100 首的播放清單才需要 | 空 |

- `TARGET_EMOJI`、`ALLOWED_CHANNEL_IDS` 只是**預設值**；在網頁後台儲存過某個伺服器的反應複誦設定後，那個伺服器就改用網頁上的設定。
- 頻道 ID：Discord 設定 → 進階 → 開啟「開發者模式」，再對頻道按右鍵 →「複製頻道 ID」。

### `data/dcbot.db`（SQLite 資料庫）

網頁後台和斜線指令改的設定都存在這裡，每個伺服器各自一份，重開 Bot 也會保留。不需要手動編輯。

| 資料表 | 內容 |
|---|---|
| `guild_events` | 成員異動訊息（每種事件一列，內容是 JSON） |
| `guild_echo`、`echo_channels` | 反應複誦的開關、表情、限定頻道 |
| `disabled_commands` | 停用的斜線指令 |
| `guild_features` | 功能總開關 |
| `guild_music` | 音樂音量 |
| `level_config`、`level_rewards` | 等級系統設定、身分組獎勵 |
| `member_levels` | 每位成員的經驗值、訊息數（排行榜） |

- **備份**：Bot 沒在執行時，直接複製 `data\dcbot.db` 就是完整備份。要查看內容可以用 [DB Browser for SQLite](https://sqlitebrowser.org/)。
- **從舊版升級**：第一次啟動時會自動匯入舊的 `settings.json`（`data\` 或專案根目錄都可以），原檔改名成 `settings.json.imported` 保留。
- 舊版的歡迎詞會自動變成「加入」訊息（保留原本的文字，Embed 先關閉）；舊的變數 `{name}`、`{count}` 也還能用。

`.env`、`data/` 都已列在 `.gitignore`，不會被上傳到 GitHub。

---

## 七、專案結構

```
bot.py                   進入點（python bot.py / scripts\start.bat 啟動）
core/                    核心
  config.py              讀取 .env
  settings.py            讀寫設定資料庫 data/dcbot.db（SQLite）
  client.py              Bot 本體：載入功能模組、同步斜線指令、啟動網頁後台
  tree.py                斜線指令的共用處理（停用的指令、錯誤訊息）
cogs/                    各功能模組（discord.py 的 Cog）
  echo.py                反應複誦、/刪除webhook、/清除webhook快取
  members.py             成員異動訊息的事件偵測、/歡迎
  moderation.py          /禁言、/解除禁言、/踢出、/停權、/解除停權
  music.py               音樂播放器、/播放 等音樂指令、「正在播放」按鈕
  levels.py              等級系統：經驗值、升級公告、身分組獎勵、/等級、/排行榜
  help.py                /help 指令列表
services/                Cog 和網頁後台共用的邏輯
  member_events.py       成員異動訊息的變數、預設內容、Embed 產生與發送
  levels.py              等級規則：經驗值、升級門檻、身分組獎勵計算
  music_sources.py       音樂來源解析（YouTube / Bilibili 用 yt-dlp，Spotify 讀歌名後到 YouTube 搜尋）
web/                     網頁後台
  dashboard.py           登入、各設定頁、音樂頁的頁面與 API
  static/css/style.css   樣式
  static/js/             common.js（每頁共用）、members.js、bot.js、music.js、levels.js、commands.js
  static/img/            網站圖標
scripts/
  start.bat              Windows 一鍵啟動（有視窗）
  autostart.bat          開機自動執行用（背景執行，紀錄寫到 logs\bot.log）
  stop.bat               停止 Bot
data/                    執行時產生（不會上傳）：dcbot.db（設定資料庫）、bot.lock
logs/                    開機自動執行的紀錄（不會上傳）
```

**新增一個功能**：在 `cogs/` 新增一個檔案，寫一個 `commands.Cog` 類別，最後加上

```python
async def setup(bot):
    await bot.add_cog(你的類別(bot))
```

再把模組名稱（例如 `"cogs.你的檔名"`）加進 `core/client.py` 的 `EXTENSIONS`。裡面的斜線指令會自動同步到各伺服器，
也會自動出現在網頁後台「機器人設定」的開關列表。

---

## 八、疑難排解

| 狀況 | 怎麼辦 |
|---|---|
| 啟動時說找不到 `DISCORD_TOKEN` | 確認已把 `.env.example` 複製成 `.env` 並填入 Token |
| 反應複誦沒反應 / 出現「權限不足」 | 確認 Bot 在該頻道有「管理 Webhook」「讀取訊息歷史」權限；網頁後台「反應複誦」頁確認有開啟、表情和頻道設定正確 |
| 複誦的訊息馬上消失 | 可能被其他 Bot 或 AutoMod 刪除，Bot 的視窗紀錄會出現提示 |
| 成員異動訊息沒發出來 | 確認該事件有開啟、有選頻道，且 Bot 在該頻道有「傳送訊息」「嵌入連結」權限 |
| 被踢出卻發了「離開」、禁言沒有訊息 | Bot 缺少「檢視審核日誌」權限 |
| 管理指令說「身分組不低於 Bot」 | 到「伺服器設定 → 身分組」把 Bot 的身分組拖到比對方高的位置 |
| 新指令沒出現 / 關掉的指令還在 | Discord 用戶端可能要幾秒才更新，按 Ctrl+R 重新整理 |
| 等級身分組獎勵沒發 | Bot 需要「管理身分組」權限，且 Bot 的身分組要排在獎勵身分組之上（Bot 的視窗紀錄會有提示） |
| `/播放` 說主機沒有安裝 ffmpeg | 執行 `winget install Gyan.FFmpeg` 後重開 Bot，或在 `.env` 設定 `FFMPEG_PATH` |
| YouTube 突然都播不了 | YouTube 常改版，更新 yt-dlp：`.venv\Scripts\python.exe -m pip install -U "yt-dlp[default]"`，再重開 Bot |
| Bot 進了語音頻道但沒聲音 | 確認 Bot 在該頻道有「說話」權限、沒有被伺服器靜音，以及 `/音量` 不是太小 |
| 網頁打不開 | 確認 `.env` 有填 `DISCORD_CLIENT_SECRET`，且 Bot 的視窗有出現「網頁後台已啟動」 |
| 登入時說 **redirect_uri 無效** | Developer Portal 的 Redirects 要跟 `WEB_BASE_URL` + `/callback` 完全一樣（注意 `https`、子網域、結尾不要多一個 `/`） |
| 用自己的網域打開出現 **502 / Bad gateway** | Bot 沒有在執行，或 `WEB_PORT` 和 Tunnel 設定的連接埠不一致 |
