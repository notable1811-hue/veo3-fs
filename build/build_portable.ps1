<#
.SYNOPSIS
    Dong goi VEO3 FS thanh ban portable (khong can cai Python) va nen thanh ZIP.

.DESCRIPTION
    Tai Python embeddable tu python.org, cai toan bo thu vien theo
    build\requirements.lock.txt, copy code, sinh launcher + huong dan,
    quet an toan (chan lo .env / profiles / API key) roi nen thanh ZIP.

    Script nay CHI danh cho may build. No KHONG nam trong ZIP phat hanh.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File build\build_portable.ps1
    powershell -ExecutionPolicy Bypass -File build\build_portable.ps1 -Version 1.1.0
#>

[CmdletBinding()]
param(
    [string] $Version       = "1.0.0",
    [string] $PythonVersion = "3.12.10",
    # Bo qua buoc nen ZIP (dung khi chi muon dung thu muc de test nhanh)
    [switch] $NoZip,
    # Dung lai runtime da tai ve lan truoc thay vi tai lai tu dau
    [switch] $ReuseRuntime
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# ---------------------------------------------------------------- duong dan
$BuildDir = $PSScriptRoot
$Root     = Split-Path $BuildDir -Parent
$CacheDir = Join-Path $BuildDir '_cache'
$DistRoot = Join-Path $Root 'dist'
$Name     = "VEO3-FS-v$Version"
# Thu muc stage PHAI ten 'VEO3-FS': ZipFile.CreateFromDirectory(..., includeBaseDirectory=$true)
# lay ten thu muc nay lam thu muc goc trong ZIP. Explorer khi Extract All lai tu tao them mot
# thu muc theo ten file ZIP, nen neu stage ten 'VEO3-FS-v1.0.0' se ra thu muc long hai tang
# trung ten. De ten 'VEO3-FS' thi nguoi dung go dich 'C:\' la duoc dung 'C:\VEO3-FS'.
$StageParent = Join-Path $DistRoot "v$Version"
$Stage    = Join-Path $StageParent 'VEO3-FS'
$Runtime  = Join-Path $Stage 'runtime'
$SitePkgs = Join-Path $Runtime 'Lib\site-packages'
$Lock     = Join-Path $BuildDir 'requirements.lock.txt'
$Templates= Join-Path $BuildDir 'templates'

function Step($n, $msg) { Write-Host "`n[$n] $msg" -ForegroundColor Cyan }
function Info($msg)     { Write-Host "    $msg" -ForegroundColor DarkGray }
function Ok($msg)       { Write-Host "    OK: $msg" -ForegroundColor Green }
function SizeMB($path) {
    if (-not (Test-Path $path)) { return 0 }
    $s = (Get-ChildItem $path -Recurse -File -ErrorAction SilentlyContinue |
          Measure-Object -Property Length -Sum).Sum
    if ($null -eq $s) { return 0 }
    return [math]::Round($s / 1MB, 1)
}

Write-Host "=== Build VEO3 FS portable $Version (Python $PythonVersion) ===" -ForegroundColor White

if (-not (Test-Path $Lock)) {
    throw "Thieu $Lock. Sinh bang: .venv\Scripts\python.exe -m pip freeze > build\requirements.lock.txt"
}

# ---------------------------------------------------------------- 1. don dep
Step 1 "Don thu muc dich"
if (Test-Path $Stage) {
    if ($ReuseRuntime -and (Test-Path (Join-Path $Runtime 'python.exe'))) {
        Info "Giu lai runtime\ (-ReuseRuntime), xoa phan con lai"
        Get-ChildItem $Stage -Force | Where-Object { $_.Name -ne 'runtime' } |
            Remove-Item -Recurse -Force
    } else {
        Remove-Item $Stage -Recurse -Force
    }
}

# Don thu muc stage kieu cu (dist\VEO3-FS-v<ver>\) con sot tu cac ban build truoc khi
# doi bo cuc - neu khong se de lai vai tram MB rac. Chi xoa THU MUC, khong dung den file ZIP.
$legacy = Join-Path $DistRoot $Name
if ((Test-Path $legacy -PathType Container) -and (Test-Path (Join-Path $legacy 'VEO3.bat'))) {
    Info "Xoa thu muc stage kieu cu: $legacy"
    Remove-Item $legacy -Recurse -Force
}

New-Item -ItemType Directory -Path $Stage -Force | Out-Null
New-Item -ItemType Directory -Path $CacheDir -Force | Out-Null
Ok $Stage

# ---------------------------------------------------------------- 2. runtime
if ($ReuseRuntime -and (Test-Path (Join-Path $Runtime 'python.exe'))) {
    Step 2 "Dung lai Python embeddable co san"
} else {
    Step 2 "Tai Python $PythonVersion embeddable"
    $embedZip = Join-Path $CacheDir "python-$PythonVersion-embed-amd64.zip"
    if (-not (Test-Path $embedZip)) {
        $url = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
        Info $url
        # ProgressPreference=SilentlyContinue tang toc Invoke-WebRequest rat nhieu
        $prev = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
        try   { Invoke-WebRequest -Uri $url -OutFile $embedZip -UseBasicParsing }
        finally { $ProgressPreference = $prev }
    } else {
        Info "Dung ban da tai trong _cache"
    }
    Expand-Archive -Path $embedZip -DestinationPath $Runtime -Force
    Ok "runtime\ ($(SizeMB $Runtime) MB)"

    # ---- 2b. Bat 'import site' trong ._pth
    # Day la buoc SONG CON: embeddable Python mac dinh TAT site, khong co buoc nay
    # thi pip khong chay duoc va site-packages khong bao gio duoc nap.
    Step '2b' "Bat 'import site' trong python._pth"
    $pth = Get-ChildItem $Runtime -Filter 'python*._pth' | Select-Object -First 1
    if (-not $pth) { throw "Khong tim thay file python*._pth trong runtime\" }
    $lines = Get-Content $pth.FullName
    $lines = $lines -replace '^\s*#\s*import\s+site\s*$', 'import site'
    if ($lines -notcontains 'import site') { $lines += 'import site' }
    if ($lines -notcontains 'Lib\site-packages') { $lines += 'Lib\site-packages' }
    # '.' de app.py o thu muc goc import duoc flow_engine, ui, ... khi chay -m streamlit
    if ($lines -notcontains '.') { $lines += '.' }
    $lines | Set-Content $pth.FullName -Encoding ascii
    Ok ($pth.Name + ': ' + (($lines | Where-Object { $_ -and $_ -notmatch '^#' }) -join ' | '))

    # ---- 2c. pip
    Step '2c' "Cai pip vao runtime"
    $getPip = Join-Path $CacheDir 'get-pip.py'
    if (-not (Test-Path $getPip)) {
        $prev = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
        try   { Invoke-WebRequest -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getPip -UseBasicParsing }
        finally { $ProgressPreference = $prev }
    }
    & "$Runtime\python.exe" $getPip --no-warn-script-location --no-cache-dir
    if ($LASTEXITCODE -ne 0) { throw "get-pip.py that bai (exit $LASTEXITCODE)" }
    Ok "pip san sang"
}

# ---------------------------------------------------------------- 3. thu vien
Step 3 "Cai thu vien theo requirements.lock.txt (mat vai phut)"
# Buoc 4 xoa pip khoi runtime, nen khi -ReuseRuntime thi phai cai lai pip truoc.
# Kiem tra bang su ton tai cua thu muc, KHONG chay `python -m pip` roi bat stderr:
# PowerShell 5.1 bien stderr cua native exe thanh NativeCommandError va $ErrorActionPreference='Stop' se dung script.
if (-not (Test-Path (Join-Path $SitePkgs 'pip'))) {
    Info "runtime khong con pip (da bi cat giam) - cai lai"
    $getPip = Join-Path $CacheDir 'get-pip.py'
    if (-not (Test-Path $getPip)) {
        $prev = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
        try   { Invoke-WebRequest -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getPip -UseBasicParsing }
        finally { $ProgressPreference = $prev }
    }
    & "$Runtime\python.exe" $getPip --no-warn-script-location --no-cache-dir
    if ($LASTEXITCODE -ne 0) { throw "Cai lai pip that bai (exit $LASTEXITCODE)" }
}
& "$Runtime\python.exe" -m pip install -r $Lock --no-warn-script-location --no-cache-dir
if ($LASTEXITCODE -ne 0) { throw "pip install that bai (exit $LASTEXITCODE)" }
Ok "site-packages: $(SizeMB $SitePkgs) MB"

# ---------------------------------------------------------------- 4. cat giam
Step 4 "Cat giam runtime"
$before = SizeMB $Runtime

# pip/setuptools/wheel: chi can luc build, ban phat hanh khong cai them gi
foreach ($p in 'pip', 'setuptools', 'wheel', 'pkg_resources', '_distutils_hack') {
    Get-ChildItem $SitePkgs -Filter "$p*" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq $p -or $_.Name -like "$p-*" } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}
Remove-Item (Join-Path $Runtime 'Scripts') -Recurse -Force -ErrorAction SilentlyContinue

# __pycache__ se duoc sinh lai luc chay, khong can dong goi
Get-ChildItem $Runtime -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Sort-Object { $_.FullName.Length } -Descending |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# LUU Y: KHONG xoa *.dist-info. Streamlit doc version cua chinh no qua
# importlib.metadata; mat dist-info la app khong khoi dong duoc.

Ok "$before MB -> $(SizeMB $Runtime) MB"

# ---------------------------------------------------------------- 5. copy code
Step 5 "Copy code ung dung"
# licensing.py di kem (chi chua khoa CONG KHAI). tools\make_license.py va khoa
# RIENG KHONG BAO GIO duoc dong goi - ai co chung la tu phat hanh duoc ban quyen.
$files = @(
    'app.py', 'launcher.py', 'browser_common.py',
    'flow_engine.py', 'flow_selectors.py',
    'fb_engine.py', 'fb_selectors.py', 'fb_content.py',
    'voice_engine.py', 'video_export.py', 'watermark.py', 'licensing.py',
    'wm_alpha.npy', '.env.example'
)
foreach ($f in $files) {
    $src = Join-Path $Root $f
    if (-not (Test-Path $src)) { throw "Thieu file bat buoc: $f" }
    Copy-Item $src -Destination $Stage -Force
    Info $f
}

# File TUY CHON: thieu thi app van chay, chi mat mot phan tinh nang.
# wm_inset.json = bang vi tri watermark da hoc theo co anh. Thieu no thi nhanh du
# phong cua watermark.py tat, va anh co nen kho (den neon sat glyph) se khong khu
# duoc watermark. Sinh lai bang: python -c "import watermark; watermark.calibrate_insets()"
$optional = @('wm_inset.json')
foreach ($f in $optional) {
    $src = Join-Path $Root $f
    if (Test-Path $src) { Copy-Item $src -Destination $Stage -Force; Info $f }
    else { Write-Host "    CANH BAO: thieu $f - anh nen kho se khong khu duoc watermark" -ForegroundColor Yellow }
}

# ui\ - chi lay .py, bo __pycache__
$uiDst = Join-Path $Stage 'ui'
New-Item -ItemType Directory -Path $uiDst -Force | Out-Null
Get-ChildItem (Join-Path $Root 'ui') -Filter '*.py' -File |
    ForEach-Object { Copy-Item $_.FullName -Destination $uiDst -Force }
Info "ui\ ($((Get-ChildItem $uiDst -Filter '*.py').Count) file .py)"

# .streamlit\config.toml
$stDst = Join-Path $Stage '.streamlit'
New-Item -ItemType Directory -Path $stDst -Force | Out-Null
$cfgDst = Join-Path $stDst 'config.toml'
Copy-Item (Join-Path $Root '.streamlit\config.toml') -Destination $cfgDst -Force

# Ban phat hanh KHONG duoc ban traceback ra man hinh nguoi dung. Trong repo giu
# "full" de con go loi; o day ha xuong "none" - loi day du van vao logs\app.log
# va nguoi dung gui log bang VEO3-GO-LOI.bat.
$cfg = Get-Content $cfgDst -Raw -Encoding UTF8
$new = $cfg -replace '(?m)^\s*showErrorDetails\s*=.*$', 'showErrorDetails = "none"'
if ($new -eq $cfg) { throw "Khong tim thay showErrorDetails trong .streamlit\config.toml" }
[System.IO.File]::WriteAllText($cfgDst, $new, (New-Object System.Text.UTF8Encoding $false))
Info ".streamlit\config.toml (showErrorDetails -> none)"

# assets\ - icon cho shortcut Desktop (.ico) va favicon cua cua so app (.png).
# Sinh lai bang: .venv\Scripts\python.exe build\make_icon.py
$asDst = Join-Path $Stage 'assets'
New-Item -ItemType Directory -Path $asDst -Force | Out-Null
foreach ($a in 'veo3.ico', 'veo3.png') {
    $src = Join-Path $Root "assets\$a"
    if (-not (Test-Path $src)) { throw "Thieu assets\$a - chay: .venv\Scripts\python.exe build\make_icon.py" }
    Copy-Item $src -Destination $asDst -Force
}
Info "assets\ (veo3.ico, veo3.png)"

# Thay favicon mac dinh cua Streamlit bang icon V3.
# Cua so `chrome --app` lay icon tren taskbar tu favicon cua trang; neu chi dua
# vao page_icon trong set_page_config thi khong chac (Streamlit van phuc vu
# /favicon.png tinh). Ghi de o day thi icon cua so LUON khop icon Desktop.
$stFav = Join-Path $SitePkgs 'streamlit\static\favicon.png'
if (Test-Path $stFav) {
    Copy-Item (Join-Path $Root 'assets\veo3.png') -Destination $stFav -Force
    Info "streamlit\static\favicon.png <- veo3.png"
} else {
    throw "Khong tim thay $stFav - Streamlit doi cau truc static?"
}

# tools\make_shortcut.ps1 - VEO3.bat goi de tao icon ngoai Desktop
$tlDst = Join-Path $Stage 'tools'
New-Item -ItemType Directory -Path $tlDst -Force | Out-Null
$shSrc = Join-Path $Root 'tools\make_shortcut.ps1'
if (-not (Test-Path $shSrc)) { throw "Thieu tools\make_shortcut.ps1" }
Copy-Item $shSrc -Destination $tlDst -Force
Info "tools\make_shortcut.ps1"
Ok "code: $(SizeMB $Stage) MB (chua tinh runtime)"

# ---------------------------------------------------------------- 6. launcher
Step 6 "Sinh launcher + huong dan + VERSION"
Copy-Item (Join-Path $Templates 'VEO3.bat')        -Destination $Stage -Force
Copy-Item (Join-Path $Templates 'VEO3-GO-LOI.bat') -Destination $Stage -Force
# UTF-8 co BOM de Notepad hien tieng Viet dung
$guide = Get-Content (Join-Path $Templates 'HUONG_DAN.txt') -Raw -Encoding UTF8
[System.IO.File]::WriteAllText((Join-Path $Stage 'HUONG_DAN.txt'), $guide, (New-Object System.Text.UTF8Encoding $true))

@(
    "VEO3 FS $Version"
    "Ngay build : $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    "Python     : $PythonVersion (embeddable)"
    "Streamlit  : $((Select-String -Path $Lock -Pattern '^streamlit==' | Select-Object -First 1).Line)"
    ""
    "Bao loi hoac can ban moi: lien he nguoi quan tri nhom."
) | Set-Content (Join-Path $Stage 'VERSION') -Encoding UTF8
Ok "VEO3.bat, VEO3-GO-LOI.bat, HUONG_DAN.txt, VERSION"

# ---------------------------------------------------------------- 7. an toan
Step 7 "QUET AN TOAN truoc khi nen"
$problems = @()

# 7a. File/thu muc tuyet doi khong duoc lot ra.
# 'logs' va 'ui-profile' do launcher sinh luc chay thu - lot vao ZIP la mang
# ca log va ho so trinh duyet cua may build di.
# 'license.key' la giay phep cua MOT khach cu the - lot vao ZIP la moi nguoi
# nhan ZIP deu dung chung mot giay phep.
foreach ($bad in '.env', '.venv', 'profiles', 'outputs', 'CLAUDE.md', '.vscode',
                 'logs', 'ui-profile', 'license.key') {
    $hit = Get-ChildItem $Stage -Recurse -Force -Filter $bad -ErrorAction SilentlyContinue
    foreach ($h in $hit) { $problems += "Co file/thu muc cam: $($h.FullName)" }
}

# Khoa RIENG cua nguoi ban: ai co la tu phat hanh duoc ban quyen. Quet rieng
# bang wildcard vi vong lap tren so khop TEN CHINH XAC, khong bat duoc mau ten.
$privHit = Get-ChildItem $Stage -Recurse -Force -Filter '*private*.key' -ErrorAction SilentlyContinue
foreach ($h in $privHit) { $problems += "Co KHOA RIENG trong ban phat hanh: $($h.FullName)" }

# 7b. Quet noi dung cac file text nho tim dau vet API key / secret
$keyPat = 'AIza[0-9A-Za-z_\-]{20,}|BEGIN [A-Z ]*PRIVATE KEY|"private_key"'
Get-ChildItem $Stage -Recurse -File -Include '*.py','*.txt','*.bat','*.toml','*.json','*.md','VERSION','.env*' -ErrorAction SilentlyContinue |
    Where-Object { $_.Length -lt 2MB -and $_.FullName -notlike "$Runtime*" } |
    ForEach-Object {
        $m = Select-String -Path $_.FullName -Pattern $keyPat -ErrorAction SilentlyContinue
        if ($m) { $problems += "Nghi ngo secret trong: $($_.FullName) (dong $($m[0].LineNumber))" }
    }

# 7c. .env.example phai co GEMINI_API_KEY nhung phai de TRONG
$exPath = Join-Path $Stage '.env.example'
$exLine = Select-String -Path $exPath -Pattern '^\s*GEMINI_API_KEY\s*=\s*(.*)$'
if (-not $exLine) {
    $problems += ".env.example thieu dong GEMINI_API_KEY="
} elseif ($exLine.Matches[0].Groups[1].Value.Trim() -ne '') {
    $problems += ".env.example CO SAN gia tri GEMINI_API_KEY - phai de trong!"
}
# 7d. Engine VoiceStudio dung model OmniVoice (CC BY-NC, chi phi thuong mai) ->
# KHONG duoc bat san cho khach thue.
if (Select-String -Path $exPath -Pattern '^\s*VOICESTUDIO_ENABLED\s*=\s*(1|true|yes)\s*$' -Quiet) {
    $problems += ".env.example BAT SAN VOICESTUDIO_ENABLED - model OmniVoice chi phi thuong mai, phai tat!"
}

if ($problems.Count -gt 0) {
    Write-Host ""
    Write-Host "  !!! DUNG BUILD - phat hien van de an toan:" -ForegroundColor Red
    $problems | ForEach-Object { Write-Host "      - $_" -ForegroundColor Red }
    Write-Host ""
    throw "Quet an toan that bai. KHONG nen ZIP. Sua cac muc tren roi build lai."
}
Ok "Sach: khong co .env / profiles / API key lot ra"

# ---------------------------------------------------------------- 8. smoke test
Step 8 "Smoke test: import thu vien bang chinh runtime portable"
$probe = @'
import sys
sys.path.insert(0, r"__STAGE__")
mods = ["streamlit", "playwright.sync_api", "cv2", "numpy", "PIL",
        "moviepy", "dotenv", "imageio_ffmpeg", "edge_tts", "google.genai",
        "google.cloud.texttospeech",
        # licensing PHAI co ten rieng o day: launcher.py chi `import licensing`
        # BEN TRONG check_license(), nen import "launcher" khong dung toi no -
        # module hong se lot qua smoke test va chi vo o may khach.
        "launcher", "licensing",
        "browser_common", "flow_engine", "flow_selectors",
        "fb_engine", "fb_selectors", "fb_content",
        "voice_engine", "video_export", "watermark",
        "ui", "ui.state", "ui.common", "ui.gallery", "ui.sidebar", "ui.trim",
        "ui.tab_images", "ui.tab_video", "ui.tab_voice", "ui.tab_post"]
bad = []
for m in mods:
    try:
        __import__(m)
    except Exception as e:
        bad.append(f"{m}: {type(e).__name__}: {e}")
import streamlit, imageio_ffmpeg
print("streamlit", streamlit.__version__)
print("ffmpeg", imageio_ffmpeg.get_ffmpeg_exe())
if bad:
    print("IMPORT LOI:")
    for b in bad:
        print("  -", b)
    sys.exit(1)
print("Tat ca import OK")
'@ -replace '__STAGE__', $Stage.Replace('\', '\\')

$probeFile = Join-Path $CacheDir 'smoke.py'
Set-Content $probeFile $probe -Encoding UTF8
& "$Runtime\python.exe" $probeFile
if ($LASTEXITCODE -ne 0) { throw "Smoke test that bai - ban portable khong chay duoc, xem loi import o tren." }
Ok "runtime portable import duoc toan bo thu vien"

# ---- 8b. launcher tu nap duoc licensing (KHONG duoc bom sys.path)
# Smoke test o tren CO bom $Stage vao sys.path, nen no che mat mot lop bug that:
# `._pth` cua Python embeddable THAY THE sys.path va khong them thu muc cua
# script, khien `import licensing` trong launcher.check_license() that bai. Vi
# check_license() fail-open (loi thi cho chay), cong ban quyen bi bo qua TRONG IM
# LANG - build van pass, ZIP van ra, chi la khach dung mien phi vinh vien.
# Probe nay nap launcher.py THEO DUONG DAN FILE, dung nhu cach `pythonw launcher.py`
# chay that, va KHONG bom sys.path.
Step '8b' "Kiem tra launcher tu nap duoc licensing"
$probe2 = @'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("launcher", r"__STAGE__\launcher.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.error_box = lambda msg, title="x": None      # chan MessageBox (modal)
m.check_license()
if "licensing" not in sys.modules:
    print("LOI: launcher KHONG import duoc licensing -> cong ban quyen se bi bo qua.")
    print("     Kiem tra dong sys.path.insert(APP_DIR) o dau launcher.py.")
    sys.exit(1)
print("launcher nap duoc licensing")
'@ -replace '__STAGE__', $Stage.Replace('\', '\\')

$probe2File = Join-Path $CacheDir 'smoke_launcher.py'
Set-Content $probe2File $probe2 -Encoding UTF8
& "$Runtime\python.exe" $probe2File
if ($LASTEXITCODE -ne 0) { throw "launcher khong nap duoc licensing - cong ban quyen se khong hoat dong." }
Ok "launcher nap duoc licensing (cong ban quyen se chay dung)"

# Hai smoke test vua sinh ra rac trong stage - don lai truoc khi nen.
# __pycache__: sinh ra khi import module.
# logs\: check_license() o buoc 8b ghi 'Ban quyen: chua bat' vao logs\app.log.
#        Da tung lot ra ZIP that (ban 1.3.0 dau tien) - xem canh bao ben duoi.
Get-ChildItem $Stage -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Sort-Object { $_.FullName.Length } -Descending |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path $Stage 'logs') -Recurse -Force -ErrorAction SilentlyContinue

# ---- 8c. QUET LAI file cam SAU khi smoke test da chay
# BAT BUOC, dung bo: buoc 7 quet TRUOC khi smoke test chay, nen moi thu smoke
# test sinh ra deu lot qua. Lan build 1.3.0 dau tien da ship ca logs\app.log
# theo dung duong nay. Quet lai o day la chot chan cuoi cung truoc khi nen.
Step '8c' "Quet lai file cam sau smoke test"
$late = @()
foreach ($bad in '.env', '.venv', 'profiles', 'outputs', 'CLAUDE.md', '.vscode',
                 'logs', 'ui-profile', 'license.key') {
    $hit = Get-ChildItem $Stage -Recurse -Force -Filter $bad -ErrorAction SilentlyContinue
    foreach ($h in $hit) { $late += "Co file/thu muc cam: $($h.FullName)" }
}
if ($late.Count -gt 0) {
    Write-Host ""
    $late | ForEach-Object { Write-Host "      - $_" -ForegroundColor Red }
    throw "Smoke test da sinh ra file cam. KHONG nen ZIP."
}
Ok "Sach sau smoke test"

# ---------------------------------------------------------------- 9. nen ZIP
if ($NoZip) {
    Step 9 "Bo qua nen ZIP (-NoZip)"
} else {
    Step 9 "Nen ZIP"
    $zip = Join-Path $DistRoot "$Name.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $Stage, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Ok "$zip ($([math]::Round((Get-Item $zip).Length / 1MB, 1)) MB)"
}

Write-Host ""
Write-Host "=== XONG ===" -ForegroundColor Green
Write-Host "Thu muc : $Stage  ($(SizeMB $Stage) MB)" -ForegroundColor White
if (-not $NoZip) {
    Write-Host "File ZIP: $(Join-Path $DistRoot "$Name.zip")" -ForegroundColor White
}
Write-Host ""
Write-Host "Buoc tiep theo:" -ForegroundColor Yellow
Write-Host "  1. Test tren MAY CHUA CAI PYTHON (build tren may nay se pass gia tao)."
Write-Host "  2. Upload ZIP len Google Drive, chia se link cho nhom."
Write-Host "  3. Nhac moi nguoi doc HUONG_DAN.txt truoc khi chay."
