@echo off
chcp 65001 >nul
cd /d "%~dp0"
python dxa_client.py
pause
