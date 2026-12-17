@echo off
REM ============================================================
REM  VEO3 FS - CHE DO GO LOI
REM  Chi dung khi bam icon "VEO3 FS" ma app khong hien len.
REM  Kieu chay cu: giu cua so den de doc duoc loi truc tiep.
REM  Cach dung binh thuong: bam icon "VEO3 FS" ngoai Desktop.
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0"
title VEO3 FS - go loi

set "PY=%~dp0runtime\python.exe"

if not exist "%PY%" (
    echo [LOI] Thieu thu muc runtime\ - ban giai nen chua day du?
    echo Hay xoa thu muc nay va giai nen lai file ZIP.
    pause
    exit /b 1
)

if not exist "outputs"  mkdir "outputs"
if not exist "profiles" mkdir "profiles"

echo Che do go loi: app se mo trong TAB trinh duyet o localhost:8501
echo Moi thong bao loi hien ngay trong cua so nay - chup man hinh gui nguoi quan tri.
echo (Dong cua so nay la tat app.)
echo.

"%PY%" -m streamlit run app.py

echo.
echo App da dung. Neu co loi o tren, chup man hinh nay gui cho nguoi quan tri.
pause
