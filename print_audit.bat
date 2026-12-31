@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
python -u tools\print_audit.py --fix >> "..\50_记录\日志\打印补检.log" 2>&1
