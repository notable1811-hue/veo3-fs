# Giu app VEO3 FS chay lien tuc tren VPS: app chet (loi, het RAM...) thi 10 giay sau tu bat lai.
# Duoc tac vu "VEO3 FS App" (tao boi setup_vps.ps1) goi moi lan dang nhap Windows.
# Log nam o logs\streamlit.log (loi cua chinh app van o logs\app.log nhu cu).

$Dir = Split-Path -Parent $PSScriptRoot
Set-Location $Dir
New-Item -ItemType Directory -Force "$Dir\logs" | Out-Null

while ($true) {
    "$(Get-Date -Format s) Khoi dong app" | Add-Content "$Dir\logs\streamlit.log"
    & "$Dir\.venv\Scripts\python.exe" -m streamlit run app.py `
        --server.port 8501 --server.address 0.0.0.0 --server.headless true `
        *>> "$Dir\logs\streamlit.log"
    "$(Get-Date -Format s) App da dung (ma $LASTEXITCODE), bat lai sau 10 giay" | Add-Content "$Dir\logs\streamlit.log"
    Start-Sleep 10
}
