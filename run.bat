@echo off
REM Khoi chay VEO3 FS bang DUNG venv cua du an.
REM Cach dung: nhay dup chuot vao file nay, hoac go run.bat trong terminal.

set "VENV_PY=%~dp0.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [LOI] Khong tim thay venv tai: %VENV_PY%
    echo Hay tao venv va cai thu vien truoc:
    echo     python -m venv "%~dp0.venv"
    echo     "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
    echo     "%VENV_PY%" -m playwright install chromium
    pause
    exit /b 1
)

echo Dang khoi chay VEO3 FS bang: %VENV_PY%
"%VENV_PY%" -m streamlit run "%~dp0app.py"
pause
