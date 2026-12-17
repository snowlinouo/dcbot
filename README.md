# 反應複誦 Bot

成員在訊息上按 ➕ 反應 → Bot 用該成員的**伺服器頭像與伺服器暱稱**（透過 Webhook）把那則訊息的文字再發一次。

另外還有新成員歡迎詞，以及可用 Discord 帳號登入的網頁後台。

## 一、建立 Bot（Discord Developer Portal）

1. 到 https://discord.com/developers/applications → **New Application**
2. 左側 **Bot**：
   - 按 **Reset Token** 複製 Token（之後填進 `.env`）
   - 往下開啟 **Privileged Gateway Intents** 中的
     - ✅ **SERVER MEMBERS INTENT**
     - ✅ **MESSAGE CONTENT INTENT**
3. 左側 **OAuth2 → URL Generator**：
   - Scopes：勾 `bot`
   - Bot Permissions：勾
     - View Channels（檢視頻道）
     - Read Message History（讀取訊息歷史）
     - Manage Webhooks（管理 Webhook）
     - Send Messages（傳送訊息，用於歡迎詞）
     - Send Messages in Threads（在討論串中傳送訊息，若要支援討論串）
   - 複製產生的網址，用瀏覽器開啟，把 Bot 邀請到伺服器

## 二、設定與啟動（Windows）

1. 安裝 Python 3.10 以上（安裝時勾選 *Add Python to PATH*）
2. 把 `.env.example` 複製一份改名為 `.env`，填入 `DISCORD_TOKEN=你的Token`
3. 雙擊 `start.bat`（第一次會自動建立虛擬環境並安裝套件）

看到 `已登入：...` 就代表成功。

手動啟動方式：
```
pip install -r requirements.txt
python bot.py
```

## 三、設定選項（.env）

| 變數 | 說明 | 預設 |
|---|---|---|
| `TARGET_EMOJI` | 觸發的表情。自訂表情填名稱或 ID；留空 = 任何表情 | `➕` |
| `ALLOWED_CHANNEL_IDS` | 只在這些頻道運作（逗號分隔 ID）；留空 = 全部 | 空 |
| `DISCORD_CLIENT_SECRET` | 網頁後台用的 OAuth2 Client Secret；留空 = 不啟動網頁 | 空 |
| `WEB_BASE_URL` | 網頁後台的網址 | `http://localhost:8080` |
| `WEB_HOST` / `WEB_PORT` | 網頁後台監聽的位址 / 連接埠 | `127.0.0.1` / `8080` |

> `TARGET_EMOJI`、`ALLOWED_CHANNEL_IDS` 是**預設值**；在網頁後台儲存過某個伺服器的設定後，那個伺服器就改用網頁上的設定。

> 頻道 ID：Discord 設定 → 進階 → 開啟「開發者模式」，再對頻道按右鍵 →「複製頻道 ID」。

## 四、新成員歡迎詞

新成員加入伺服器時，Bot 會在指定頻道發送歡迎詞。可以在網頁後台設定，或用斜線指令 `/歡迎`（限管理員），
先在「動作」選要做什麼，Bot 會再用選單或按鈕帶你完成：

| `/歡迎` 的動作 | 說明 |
|---|---|
| 設定歡迎詞 | 從選單選擇歡迎頻道，再跳出輸入視窗填寫歡迎詞（可換行），送出後自動啟用 |
| 開啟／關閉 | 顯示目前狀態，按「啟用」或「停用」按鈕切換 |
| 查看目前設定 | 顯示狀態、頻道與歡迎詞內容 |
| 發送測試 | 以你自己當作新成員，實際在歡迎頻道發送一次 |

歡迎詞中可使用的替換文字：

| 文字 | 換成 |
|---|---|
| `{user}` | @提及新成員 |
| `{name}` | 新成員名稱 |
| `{server}` | 伺服器名稱 |
| `{count}` | 目前成員數 |

- 設定存在 `settings.json`，重開 Bot 也會保留；每個伺服器各自設定。也可以在網頁後台修改（見下一節）。
- 需要 **SERVER MEMBERS INTENT**（上面步驟已開啟），Bot 在歡迎頻道需有「傳送訊息」權限。
- 加入的是 Bot 時不會發送歡迎詞；歡迎詞只會 @ 到新成員本人，不會觸發 @everyone 或身分組。

## 五、網頁後台

用瀏覽器登入 Discord 帳號，就能管理 Bot 所在伺服器的設定（歡迎詞、反應複誦的表情與頻道）。
只有在該伺服器擁有「**管理伺服器**」或「**管理員**」權限的成員才看得到、改得了那個伺服器。

網頁跟 Bot 跑在同一個程式裡，啟動 Bot 就會一起啟動。設定步驟：

1. Developer Portal → 你的應用程式 → **OAuth2**
   - **Client Secret**：按 Reset Secret，複製後填進 `.env` 的 `DISCORD_CLIENT_SECRET`
   - **Redirects**：按 Add Redirect，填 `http://localhost:8080/callback`（= `WEB_BASE_URL` + `/callback`），記得按 Save
2. 重新啟動 Bot，看到 `網頁後台已啟動：http://localhost:8080` 後用瀏覽器打開該網址
3. 按「使用 Discord 登入」→ 選擇伺服器 → 修改設定 → 儲存

說明：
- 列表也會顯示你有管理權限、但 Bot 還沒加入的伺服器，點一下可以邀請 Bot。
- 登入狀態存在記憶體裡，Bot 重開後要重新登入。
- 預設只有執行 Bot 的這台電腦能打開網頁。要讓其他人從外面用網址連入，請看下一節。

## 六、用自己的網域對外開放（Cloudflare Tunnel）

網域在 Cloudflare 的話，可以用免費的 **Cloudflare Tunnel** 讓 `https://bot.你的網域` 連到這台電腦上的網頁：
不用開路由器的 port、不會公開家裡的 IP，HTTPS 憑證由 Cloudflare 自動處理。Bot 的程式不用改。

> Bot 和網頁仍然在這台電腦上執行，**電腦關機就會下線**。

1. **建立 Tunnel**：Cloudflare 後台 → **Zero Trust** → **Networks** → **Tunnels** → **Create a tunnel**
   → 類型選 **Cloudflared** → 取個名字（例如 `dcbot`）
2. **安裝連接程式**：環境選 **Windows**，照畫面下載安裝 cloudflared，再用「以系統管理員身分執行」的
   PowerShell 貼上畫面給的 `cloudflared.exe service install ...` 指令。它會變成 Windows 服務，開機自動執行。
   畫面下方顯示 **Connected** 就代表連上了。
3. **設定網址**：下一步 **Public Hostname**（或 Tunnel 設定裡的 Published application routes）
   - Subdomain：`bot`（可自訂）　Domain：選你的網域
   - Service：Type 選 **HTTP**，URL 填 **`127.0.0.1:8080`**
     （請填 `127.0.0.1` 而不是 `localhost`，避免 cloudflared 改用 IPv6 而連不上）
4. **修改 `.env`**：
   ```
   WEB_BASE_URL=https://bot.你的網域
   WEB_HOST=127.0.0.1
   WEB_PORT=8080
   ```
   `WEB_HOST` 維持 `127.0.0.1` 即可（只接受 cloudflared 從本機轉過來的連線，比較安全）。
5. **Discord Developer Portal** → OAuth2 → **Redirects** 加入 `https://bot.你的網域/callback`，按 Save。
6. 重新啟動 Bot，打開 `https://bot.你的網域` 登入。

疑難排解：
- 打開網址出現 **502 / Bad gateway**：Bot 沒有在執行，或 `WEB_PORT` 和 Tunnel 設定的連接埠不一致。
- 登入後出現 **redirect_uri 無效**：Developer Portal 的 Redirects 跟 `WEB_BASE_URL` + `/callback` 不完全一樣
  （注意 `https`、子網域、結尾不要多一個 `/`）。
- 任何人都打得開登入頁，但只有在伺服器擁有「管理伺服器」權限的帳號，才看得到、改得了該伺服器。

## 說明

- 頭像與名稱使用成員的**伺服器個人檔案**（伺服器暱稱、伺服器頭像）；沒設定的話會用帳號本身的。
- 複誦的訊息不會觸發任何 @ 提及。
- 訊息沒有文字但有附件時，會改送附件連結。
- 若出現「權限不足」的訊息，請確認 Bot 在該頻道有「管理 Webhook」權限。
