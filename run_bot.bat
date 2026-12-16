@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   Daily Chores Telegram Bot (@dailyroutezzbot)
echo   Press Ctrl+C to stop
echo ==================================================

:loop
python -m bot.main
if %ERRORLEVEL% EQU 0 goto end
echo.
echo [WARN] Bot exited with code %ERRORLEVEL%. Restarting in 5 seconds...
timeout /t 5 /nobreak >nul
goto loop

:end
echo Bot stopped cleanly.
endlocal
