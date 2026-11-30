@echo off
cd /d "%~dp0"
title AI Chat Lite

if not exist ".env" goto missing_env
if not exist ".venv\Scripts\python.exe" goto missing_python
if /I "%~1"=="--check" goto check_ok

echo Starting AI Chat Lite...
echo Keep this window open while using the application.
echo Press Ctrl+C or close this window to stop the server.
echo.

start "" "http://127.0.0.1:8765"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8765

echo.
echo Application stopped.
pause
exit /b 0

:missing_env
echo The .env file was not found.
echo Copy .env.example to .env and add your OpenRouter API key.
pause
exit /b 1

:missing_python
echo The virtual environment was not found.
echo Install Python 3.11 or newer and follow README.md.
pause
exit /b 1

:check_ok
echo Launcher check passed.
exit /b 0
