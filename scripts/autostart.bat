@echo off
rem 開機自動執行用（由工作排程器的「dcbot」工作呼叫，見 README「開機自動執行」）。
rem 沒有視窗；紀錄寫到 logs\bot.log。Bot 意外結束時，30 秒後自動重新啟動。停止請執行 scripts\stop.bat。
chcp 65001 >nul
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if not exist logs mkdir logs

:loop
rem 紀錄超過 5 MB 就換新檔（保留一份舊的 bot.old.log）
for %%F in (logs\bot.log) do if %%~zF GTR 5000000 move /y logs\bot.log logs\bot.old.log >nul
echo [%date% %time%] ===== 啟動 Bot ===== >> logs\bot.log
".venv\Scripts\python.exe" bot.py >> logs\bot.log 2>&1
set CODE=%errorlevel%
if "%CODE%"=="3" (
    rem 已經有其他 Bot 在執行（例如用 start.bat 開的），等它結束再接手
    echo [%date% %time%] ===== 已有其他 Bot 在執行，5 分鐘後再試 ===== >> logs\bot.log
    ping -n 301 127.0.0.1 >nul
) else (
    echo [%date% %time%] ===== Bot 已結束（代碼 %CODE%），30 秒後重新啟動 ===== >> logs\bot.log
    ping -n 31 127.0.0.1 >nul
)
goto loop
