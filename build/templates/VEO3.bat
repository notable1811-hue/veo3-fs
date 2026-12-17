@echo off
REM ============================================================
REM  VEO3 FS - ban portable.
REM  Chay lan dau: nhay dup file nay. No se tao icon "VEO3 FS"
REM  ngoai Desktop; tu lan sau chi can bam icon do.
REM  Khong can cai Python: da co san trong thu muc runtime\
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0"
title VEO3 FS

set "PY=%~dp0runtime\python.exe"
set "PYW=%~dp0runtime\pythonw.exe"

if not exist "%PY%" (
    echo [LOI] Thieu thu muc runtime\ - ban giai nen chua day du?
    echo Hay xoa thu muc nay va giai nen lai file ZIP.
    pause
    exit /b 1
)

REM Lan chay dau: tao .env tu file mau
if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [i] Da tao file .env tu mau. Mo bang Notepad de dien API key neu can.
    )
)

if not exist "outputs"  mkdir "outputs"
if not exist "profiles" mkdir "profiles"

REM Canh bao neu khong thay Chrome (chi canh bao, van cho chay tiep)
set "CHROME_OK="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe"      set "CHROME_OK=1"
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME_OK=1"
if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe"      set "CHROME_OK=1"
if not defined CHROME_OK (
    echo.
    echo [CANH BAO] Khong tim thay Google Chrome tren may nay.
    echo App can Chrome that de dang nhap va dieu khien Google Flow.
    echo Tai tai: https://www.google.com/chrome/
    echo.
    pause
)

REM Tao/lam moi icon "VEO3 FS" ngoai Desktop. Loi o day khong duoc chan viec
REM chay app - van bam duoc file .bat nay nhu thuong.
if exist "%~dp0tools\make_shortcut.ps1" (
    if not exist "%~dp0logs" mkdir "%~dp0logs"
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\make_shortcut.ps1" > "%~dp0logs\shortcut.log" 2>&1
    if errorlevel 1 (
        echo [i] Khong tao duoc icon ngoai Desktop - xem logs\shortcut.log
        echo     App van chay binh thuong.
        pause
    ) else (
        echo [i] Da tao icon "VEO3 FS" ngoai Desktop. Lan sau chi can bam icon do.
    )
)

echo Dang khoi chay VEO3 FS...

REM pythonw.exe = khong sinh cua so den. Cua so app se hien ra sau vai giay.
start "" "%PYW%" "%~dp0launcher.py"

REM Thoat ngay - khong de lai cua so den nao.
exit /b 0
