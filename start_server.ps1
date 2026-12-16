# Starts the Cloudflare tunnel (cloudflared) and the MCP server.
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$cfBin = Join-Path $root "tools\cloudflared.exe"
$cfLog = Join-Path $root "tools\cloudflared.log"
$envFile = Join-Path $root ".env"
$py = Join-Path $root "venv\Scripts\python.exe"

# 1) Stop old MCP server instance and old cloudflared tunnel
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*mcp_server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-Process | Where-Object { $_.Name -like 'cloudflared*' } | ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# Wait. Port 8000 must be free before starting the server.
$deadline = (Get-Date).AddSeconds(10)
$portBusy = $true
while ($portBusy -and (Get-Date) -lt $deadline) {
    $portBusy = $false
    $c = $null
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", 8000)
    } catch { }
    if ($c) {
        $c.Close()
        $portBusy = $true
    }
    if ($portBusy) { Start-Sleep -Seconds 1 }
}

# 2) Start the cloudflared quick tunnel -> http://127.0.0.1:8000
if (-not (Test-Path $cfBin)) { throw "cloudflared.exe not found at $cfBin" }
Set-Content -Path $cfLog -Value ""
$cf = Start-Process -FilePath $cfBin -ArgumentList @("tunnel", "--url", "http://127.0.0.1:8000", "--logfile", $cfLog) -WindowStyle Hidden

# 3) Wait for the public URL (https://xxx.trycloudflare.com)
$url = $null
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $cfLog) {
        $content = Get-Content $cfLog -Raw
        if ($content -match 'https://[\w.-]+\.trycloudflare\.com') { $url = $Matches[0]; break }
    }
}
if (-not $url) { throw "cloudflared did not report a URL" }

# 4) Update PUBLIC_BASE_URL in .env
$content = @(Get-Content $envFile)
$new = $content | ForEach-Object {
    if ($_ -match '^\s*PUBLIC_BASE_URL\s*=') { "PUBLIC_BASE_URL = $url" } else { $_ }
}
Set-Content -Path $envFile -Value $new

# 5) Start the MCP server
Start-Process -FilePath $py -ArgumentList "mcp_server.py" -WorkingDirectory $root -WindowStyle Hidden

# 6) Wait for the local health endpoint to return 200
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if (-not $ok) { throw "server did not become healthy" }

Write-Host "MCP server started. Public URL: $url"
