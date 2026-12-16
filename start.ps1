# Launch ScoreSnap Studio (Web App + Phone Wi-Fi Server)
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Host "Virtual environment not found. Please run setup first." -ForegroundColor Red
    exit 1
}

$LanIp = & $PythonExe -c "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('8.8.8.8', 80)); print(s.getsockname()[0]); s.close()" 2>$null
if (-not $LanIp) { $LanIp = "<your-PC-LAN-IP>" }

Write-Host ""
Write-Host "  ======================================================" -ForegroundColor DarkGray
Write-Host "   ScoreSnap Studio — Web App & Mobile OMR Server" -ForegroundColor Yellow
Write-Host "  ======================================================" -ForegroundColor DarkGray
Write-Host "   PC Browser:    http://localhost:8000" -ForegroundColor Green
Write-Host "   Phone (Wi-Fi): http://${LanIp}:8000" -ForegroundColor Cyan
Write-Host "   Tip: Click 'Phone' in the top bar for a scannable QR code!" -ForegroundColor Gray
Write-Host ""

Set-Location $ProjectDir
& $PythonExe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
