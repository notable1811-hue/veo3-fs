# Cai VEO3 FS len VPS Windows (Windows Server 2019/2022 hoac Windows 10/11).
# Chay MOT lan, trong PowerShell "Run as Administrator", NGAY TREN VPS (qua Remote Desktop):
#
#   Set-ExecutionPolicy -Scope Process Bypass -Force
#   irm https://raw.githubusercontent.com/notable1811-hue/veo3-fs/main/deploy/setup_vps.ps1 | iex
#
# Script lam: cai Python 3.12 + Git + Google Chrome -> clone repo vao C:\VEO3FS -> tao venv
# + cai thu vien -> mo tuong lua cong 8501 -> tao tac vu tu chay app moi lan dang nhap Windows.
# Chay lai nhieu lan van an toan (buoc nao da xong thi bo qua).

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"     # Invoke-WebRequest nhanh hon nhieu khi tat thanh tien trinh
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = "https://github.com/notable1811-hue/veo3-fs.git"
$Dir  = "C:\VEO3FS"
$Port = 8501
$Tmp  = Join-Path $env:TEMP "veo3_setup"
New-Item -ItemType Directory -Force $Tmp | Out-Null

function Step($m) { Write-Host "`n=== $m" -ForegroundColor Cyan }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}

# --- 1. Python 3.12 -----------------------------------------------------------------------
Step "Python 3.12"
$py = "C:\Program Files\Python312\python.exe"
if (-not (Test-Path $py)) {
    $f = Join-Path $Tmp "python.exe"
    Invoke-WebRequest "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe" -OutFile $f
    Start-Process $f -Wait -ArgumentList "/quiet", "InstallAllUsers=1", "PrependPath=1", "Include_test=0"
}
& $py --version

# --- 2. Git -------------------------------------------------------------------------------
Step "Git"
Refresh-Path
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    $rel = Invoke-RestMethod "https://api.github.com/repos/git-for-windows/git/releases/latest"
    $url = ($rel.assets | Where-Object { $_.name -match '^Git-.*-64-bit\.exe$' } | Select-Object -First 1).browser_download_url
    $f = Join-Path $Tmp "git.exe"
    Invoke-WebRequest $url -OutFile $f
    Start-Process $f -Wait -ArgumentList "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES"
    Refresh-Path
}
git --version

# --- 3. Google Chrome (engine mo chrome.exe THAT, khong dung Chromium cua Playwright) -------
Step "Google Chrome"
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ }
if (-not $chrome) {
    $f = Join-Path $Tmp "chrome.msi"
    Invoke-WebRequest "https://dl.google.com/dl/chrome/install/googlechromestandaloneenterprise64.msi" -OutFile $f
    Start-Process msiexec.exe -Wait -ArgumentList "/i", "`"$f`"", "/qn", "/norestart"
}
Write-Host "Chrome OK"

# --- 4. Ma nguon --------------------------------------------------------------------------
Step "Tai ma nguon vao $Dir"
if (Test-Path "$Dir\.git") { git -C $Dir pull --ff-only } else { git clone $Repo $Dir }

# --- 5. Moi truong ao + thu vien ----------------------------------------------------------
Step "Cai thu vien Python (mat vai phut)"
if (-not (Test-Path "$Dir\.venv\Scripts\python.exe")) { & $py -m venv "$Dir\.venv" }
& "$Dir\.venv\Scripts\python.exe" -m pip install --upgrade pip -q
& "$Dir\.venv\Scripts\python.exe" -m pip install -r "$Dir\requirements.txt" -q

# --- 6. File cau hinh .env ----------------------------------------------------------------
Step "File cau hinh .env"
if (-not (Test-Path "$Dir\.env")) {
    Copy-Item "$Dir\.env.example" "$Dir\.env"
    Write-Host "Da tao $Dir\.env tu mau. PHAI dan noi dung .env that (key Gemini, APP_PASSWORD...) vao file nay." -ForegroundColor Yellow
}

# --- 7. Tuong lua -------------------------------------------------------------------------
Step "Mo cong $Port tren tuong lua Windows"
if (-not (Get-NetFirewallRule -DisplayName "VEO3 FS $Port" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName "VEO3 FS $Port" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
}

# --- 8. Tu chay app khi dang nhap Windows -------------------------------------------------
# Chrome phai co man hinh desktop that (dang nhap Google/Facebook, va Google chan trinh duyet
# headless), nen app chay theo PHIEN DANG NHAP cua nguoi dung, KHONG chay nhu dich vu he thong.
Step "Tao tac vu tu khoi dong 'VEO3 FS App'"
$action  = New-ScheduledTaskAction -Execute "powershell.exe" `
           -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Dir\deploy\run_app.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$set     = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
           -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "VEO3 FS App" -Action $action -Trigger $trigger -Settings $set `
    -RunLevel Limited -Force | Out-Null
Start-ScheduledTask -TaskName "VEO3 FS App"

$ip = try { (Invoke-RestMethod "https://api.ipify.org") } catch { "<IP-VPS>" }
Write-Host "`nXONG. App dang khoi dong (khoang 20 giay)." -ForegroundColor Green
Write-Host "  Tren VPS:      http://localhost:$Port"
Write-Host "  Cho nhan vien: http://${ip}:$Port   (hoi mat khau APP_PASSWORD trong .env)"
Write-Host "Viec tiep theo: dan .env that, mo app tren VPS, bam 'Mo & dang nhap Flow' cho tung User."
