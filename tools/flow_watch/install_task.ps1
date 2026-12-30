# Cai tac vu Windows "VEO3 Flow Watch": agent theo doi Flow kiem MOI TUAN MOT LAN.
# Tac vu thuc day 7:00 moi ngay nhung watch.py --every-days chi kiem that khi da du
# so ngay tu lan kiem duoc gan nhat -> tuan nao may tat/app chiem profile thi tu kiem bu.
#   powershell -ExecutionPolicy Bypass -File tools\flow_watch\install_task.ps1 [-Time 07:00] [-EveryDays 7] [-Remove]
# Chay khi NGUOI DUNG DA DANG NHAP Windows (Chrome can cua so that de Google khong chan).
# May tat luc 7:00 thi Windows chay bu khi mo may (StartWhenAvailable).
param([string]$Time = "07:00", [int]$EveryDays = 7, [switch]$Remove)
$Name = "VEO3 Flow Watch"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Da go tac vu '$Name'."
    return
}
$bat = Join-Path $PSScriptRoot "run_watch.bat"
$action   = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" --every-days $EveryDays"
$trigger  = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
            -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
            -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive
Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Agent theo doi Google Flow cho VEO3 FS (do giao dien, sua tren nhanh rieng, cho duyet)" -Force | Out-Null
Write-Host "Da cai tac vu '$Name' kiem moi $EveryDays ngay (thuc day $Time hang ngay de kiem bu)."
