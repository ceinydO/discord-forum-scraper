@echo off
REM Zamyka Discorda i uruchamia go z portem debugowania 9222 (potrzebne do --tryb app)
taskkill /F /IM Discord.exe >nul 2>&1
timeout /t 2 >nul
start "" "%LOCALAPPDATA%\Discord\Update.exe" --processStart Discord.exe --process-start-args "--remote-debugging-port=9222"
echo Discord uruchomiony. Sprawdz w przegladarce: http://127.0.0.1:9222/json
