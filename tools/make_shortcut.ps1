<#
.SYNOPSIS
    Tao icon "VEO3 FS" ngoai Desktop va ngay trong thu muc app.

.DESCRIPTION
    File .bat khong mang duoc icon rieng - chi .lnk moi co IconLocation. Ma .lnk
    luu duong dan TUYET DOI nen khong dong goi san vao ZIP duoc, phai sinh tren
    may tung nguoi. VEO3.bat goi script nay o moi lan chay (ghi de, chay nhieu
    lan khong hai) nen icon bi xoa nham cung tu tao lai.

    Shortcut tro toi runtime\pythonw.exe (khong sinh cua so console) chay launcher.py.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\make_shortcut.ps1 -AppDir "C:\VEO3-FS"
#>

[CmdletBinding()]
param(
    # Thu muc goc cua app. De trong = thu muc cha cua tools\
    # (KHONG dat mac dinh la $PSScriptRoot: khi chay bang -File, PowerShell 5.1
    #  chua gan $PSScriptRoot luc tinh gia tri mac dinh cua param.)
    [string] $AppDir
)

$ErrorActionPreference = 'Stop'

if (-not $AppDir) { $AppDir = Split-Path $PSScriptRoot -Parent }
$AppDir  = (Resolve-Path $AppDir).Path
$target  = Join-Path $AppDir 'runtime\pythonw.exe'
$icon    = Join-Path $AppDir 'assets\veo3.ico'
$name    = 'VEO3 FS.lnk'

if (-not (Test-Path $target)) { throw "Khong tim thay $target" }

$shell = New-Object -ComObject WScript.Shell

# Desktop + ngay trong thu muc app (de nguoi dung mo thu muc ra la thay icon dung).
# Dung [Environment]::GetFolderPath chu khong dung $shell.SpecialFolders('Desktop'):
# cu phap goi thuoc tinh co tham so cua COM khong chay duoc trong PowerShell 5.1.
$desktop = [Environment]::GetFolderPath('Desktop')
$places = @($desktop, $AppDir) | Where-Object { $_ } | Select-Object -Unique

foreach ($place in $places) {
    $linkPath = Join-Path $place $name
    $sc = $shell.CreateShortcut($linkPath)
    $sc.TargetPath       = $target
    $sc.Arguments        = 'launcher.py'
    $sc.WorkingDirectory = $AppDir
    $sc.Description      = 'VEO3 FS - Tu dong hoa Thoi trang'
    if (Test-Path $icon) { $sc.IconLocation = "$icon,0" }
    $sc.Save()
    Write-Host "OK: $linkPath"
}
