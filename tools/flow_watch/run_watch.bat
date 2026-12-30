@echo off
rem Task Scheduler goi file nay luc 7:00 moi ngay voi --every-days 7 (xem install_task.ps1):
rem chi kiem that moi tuan mot lan.
rem Chay agent theo doi Flow: do giao dien -> sua tren nhanh rieng -> bao cao.
cd /d "%~dp0..\.."
set PYTHONIOENCODING=utf-8
set ELECTRON_RUN_AS_NODE=
if not exist "reports\flow-watch" mkdir "reports\flow-watch"
".venv\Scripts\python.exe" "tools\flow_watch\watch.py" %* >> "reports\flow-watch\task_stdout.log" 2>&1
