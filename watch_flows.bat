@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
python -u tools\watch_flows.py >> "..\50_记录\日志\巡检.log" 2>&1
