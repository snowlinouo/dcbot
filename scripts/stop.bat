@echo off
rem 停止 Bot（開機自動執行的，或用 start.bat 開的都可以）。
chcp 65001 >nul
cd /d "%~dp0.."

rem 先停掉開機自動執行的工作，避免它在 Bot 結束後又自動重新啟動
schtasks /end /tn dcbot >nul 2>&1

rem 再依 data\bot.lock 裡的 PID 停止 Bot（會先確認那個程式真的是 bot.py）
powershell -NoProfile -Command "$id = 0; if (Test-Path data\bot.lock) { [int]::TryParse((Get-Content data\bot.lock -TotalCount 1), [ref]$id) | Out-Null }; $p = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq $id -and $_.CommandLine -match 'bot\.py' }; if ($p) { Stop-Process -Id $id -Force; Write-Output ('已停止 Bot（PID ' + $id + '）。') } else { Write-Output 'Bot 沒有在執行。' }"

if /i not "%~1"=="/q" pause
