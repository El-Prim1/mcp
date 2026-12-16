# Starts the Tailscale Funnel (permanent public URL) and the MCP server.
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$envFile = Join-Path $root ".env"
$py = Join-Path $root "venv\Scripts\python.exe"

# 0) Locate tailscale.exe
$ts = "C:\Program Files\Tailscale\tailscale.exe"
if (-not (Test-Path $ts)) {
    $cmd = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    if ($cmd) { $ts = $cmd.Source } else { throw "tailscale.exe not found. Install Tailscale first." }
}
if (-not (Test-Path $py)) { throw "Python venv not found at $py" }

# 1) Stop old MCP server instance
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*mcp_server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# Wait: port 8000 must be free before starting the server.
$deadline = (Get-Date).AddSeconds(10)
$portBusy = $true
while ($portBusy -and (Get-Date) -lt $deadline) {
    $portBusy = $false
    $c = $null
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", 8000)
    } catch { }
    if ($c) { $c.Close(); $portBusy = $true }
    if ($portBusy) { Start-Sleep -Seconds 1 }
}

# 2) Get permanent public URL from Tailscale (needs `tailscale up` + HTTPS certificates)
$status = & $ts status --json | ConvertFrom-Json
if (-not $status -or -not $status.Self) { throw "Tailscale is not connected. Run: tailscale up" }
$hostName = $status.CertDomains | Select-Object -First 1
if (-not $hostName) {
    $hostName = "$($status.Self.DNSName)".TrimEnd('.')
}
if (-not $hostName) { throw "Could not determine Tailscale DNS name. Enable MagicDNS/HTTPS in the Tailscale admin console." }
$url = "https://$hostName"

# 3) Ensure Funnel -> http://127.0.0.1:8000
$oldPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$funnelStatus = (& $ts funnel status 2>&1 | Out-String)
if ($funnelStatus -notmatch [regex]::Escape($hostName) -or $funnelStatus -notmatch '127\.0\.0\.1:8000') {
    & $ts funnel --bg --yes 8000 | Out-Null
    Start-Sleep -Seconds 2
}
$ErrorActionPreference = $oldPref

# 4) Update PUBLIC_BASE_URL in .env
$content = @(Get-Content $envFile)
$new = $content | ForEach-Object {
    if ($_ -match '^\s*PUBLIC_BASE_URL\s*=') { "PUBLIC_BASE_URL = $url" } else { $_ }
}
if (-not ($new | Where-Object { $_ -match '^\s*PUBLIC_BASE_URL\s*=' })) {
    $new += "PUBLIC_BASE_URL = $url"
}
[System.IO.File]::WriteAllText($envFile, (($new -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))

# 5) Start the MCP server (with logs for diagnostics)
New-Item -ItemType Directory -Force -Path (Join-Path $root "tools") | Out-Null
$outLog = Join-Path $root "tools\server.out.log"
$errLog = Join-Path $root "tools\server.err.log"
Start-Process -FilePath $py -ArgumentList "mcp_server.py" -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog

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
Write-Host "MCP endpoint: $url/mcp"
