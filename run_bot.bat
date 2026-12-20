@echo off
cd /d "%~dp0"
title Daily Tasks Bot
:loop
python -m bot
echo Bot stopped. Restarting in 10 seconds... (Ctrl+C to quit)
timeout /t 10 /nobreak >nul
goto loop
