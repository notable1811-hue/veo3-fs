# Cai tac vu Windows "VEO3 Flow Watch": chay agent theo doi Flow luc 7:00 moi sang.
#   powershell -ExecutionPolicy Bypass -File tools\flow_watch\install_task.ps1 [-Time 07:00] [-Remove]
# Chay khi NGUOI DUNG DA DANG NHAP Windows (Chrome can cua so that de Google khong chan).
# May tat luc 7:00 thi Windows chay bu khi mo may (StartWhenAvailable).
param([string]$Time = "07:00", [switch]$Remove)
$Name = "VEO3 Flow Watch"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Da go tac vu '$Name'."
    return
}
$bat = Join-Path $PSScriptRoot "run_watch.bat"
$action   = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`""
$trigger  = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
            -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
            -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive
Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Agent theo doi Google Flow cho VEO3 FS (do giao dien, sua tren nhanh rieng, cho duyet)" -Force | Out-Null
Write-Host "Da cai tac vu '$Name' chay luc $Time hang ngay."
