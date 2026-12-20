# Starts ngrok (with a permanent static domain) and the MCP server.
param(
    [string]$Domain = ""
)
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$envFile = Join-Path $root ".env"
$py = Join-Path $root "venv\Scripts\python.exe"
$toolsDir = Join-Path $root "tools"

if (-not (Test-Path $py)) { throw "Python venv not found at $py" }

# 0) Locate ngrok.exe
$ngrok = $null
$cmd = Get-Command ngrok.exe -ErrorAction SilentlyContinue
if ($cmd) { $ngrok = $cmd.Source }
if (-not $ngrok) {
    $candidates = @(
        (Join-Path $root "ngrok.exe"),
        (Join-Path $toolsDir "ngrok.exe"),
        (Join-Path $env:LOCALAPPDATA "ngrok\ngrok.exe"),
        "C:\Program Files\ngrok\ngrok.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { $ngrok = $p; break }
    }
}
if (-not $ngrok) {
    throw "ngrok.exe not found. Install ngrok from Microsoft Store or https://ngrok.com/download, then run: ngrok config add-authtoken <TOKEN>"
}

# 1) Static domain: -Domain parameter, PUBLIC_BASE_URL env var, or PUBLIC_BASE_URL in .env
if (-not $Domain) { $Domain = $env:PUBLIC_BASE_URL }
if (-not $Domain -and (Test-Path $envFile)) {
    $line = Get-Content $envFile | Where-Object { $_ -match '^\s*PUBLIC_BASE_URL\s*=' } | Select-Object -Last 1
    if ($line) { $Domain = ($line -split '=', 2)[1] }
}
if ($Domain) {
    $Domain = $Domain.Trim().Trim('"').Trim("'")
    $Domain = $Domain -replace '^https?://', ''
    $Domain = $Domain -replace '/.*$', ''
}
if (-not $Domain) {
    throw "Static ngrok domain is not set. Add PUBLIC_BASE_URL=https://your-name.ngrok-free.app to .env. Get a free static domain at https://dashboard.ngrok.com/domains"
}

# 2) Stop old MCP server and old ngrok instances
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*mcp_server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'ngrok.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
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

# 3) Start ngrok with the static domain -> http://127.0.0.1:8000
New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
$ngrokOut = Join-Path $toolsDir "ngrok.out.log"
$ngrokErr = Join-Path $toolsDir "ngrok.err.log"
Start-Process -FilePath $ngrok -ArgumentList @("http", "8000", "--url=$Domain", "--log=stdout") -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $ngrokOut -RedirectStandardError $ngrokErr

# 4) Read the public URL from the ngrok local API
$url = $null
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:4040/api/tunnels" -UseBasicParsing -TimeoutSec 3
        $tunnels = ($resp.Content | ConvertFrom-Json).tunnels
        $t = @($tunnels) | Where-Object { $_.public_url -like "https://*" } | Select-Object -First 1
        if (-not $t) { $t = @($tunnels) | Select-Object -First 1 }
        if ($t -and $t.public_url) { $url = [string]$t.public_url; break }
    } catch { }
}
if (-not $url) {
    $logText = @()
    if (Test-Path $ngrokOut) { $logText += (Get-Content $ngrokOut -Tail 15) }
    if (Test-Path $ngrokErr) { $logText += (Get-Content $ngrokErr -Tail 15) }
    throw "ngrok did not open a tunnel. Check the authtoken (ngrok config add-authtoken <TOKEN>) and domain '$Domain'. Log: $($logText -join ' | ')"
}

$tunnelUri = [uri]$url
if ($tunnelUri.Host -ne $Domain) {
    throw "ngrok returned '$url', but the static domain is '$Domain'. Check PUBLIC_BASE_URL in .env."
}
$url = $tunnelUri.GetLeftPart([System.UriPartial]::Authority)

# 5) Update PUBLIC_BASE_URL in .env
if (-not (Test-Path $envFile)) { Set-Content -Path $envFile -Value "" }
$content = @(Get-Content $envFile)
$new = $content | ForEach-Object {
    if ($_ -match '^\s*PUBLIC_BASE_URL\s*=') { "PUBLIC_BASE_URL = $url" } else { $_ }
}
if (-not ($new | Where-Object { $_ -match '^\s*PUBLIC_BASE_URL\s*=' })) {
    $new += "PUBLIC_BASE_URL = $url"
}
[System.IO.File]::WriteAllText($envFile, (($new -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))

# 6) Check that mcp_server.py contains the two-step log download fix.
$serverFile = Join-Path $root "mcp_server.py"
if (-not (Test-Path $serverFile)) { throw "mcp_server.py not found at $serverFile" }
if (-not (Select-String -Path $serverFile -Pattern "job.url}/logs" -SimpleMatch -Quiet)) {
    throw "mcp_server.py is outdated (job logs fix missing). Run 'git pull' to get commit a57087c or newer, then start again."
}

# 7) Start the MCP server (with logs for diagnostics)
$outLog = Join-Path $toolsDir "server.out.log"
$errLog = Join-Path $toolsDir "server.err.log"
Start-Process -FilePath $py -ArgumentList "mcp_server.py" -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog

# 8) Wait for the local health endpoint to return 200
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if (-not $ok) {
    if (Test-Path $errLog) { Write-Host (Get-Content $errLog -Tail 20 | Out-String) }
    throw "server did not become healthy"
}

Write-Host "MCP server started. Public URL: $url"
Write-Host "MCP endpoint: $url/mcp"
