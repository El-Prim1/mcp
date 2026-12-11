@echo off
chcp 65001 > nul
cd /d "%~dp0"

set PUBLIC_BASE_URL=https://tracing-employee-fiddle.ngrok-free.dev

echo [1/3] Stopping previous MCP server instance (if any)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*mcp_server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1

echo [2/3] Restarting ngrok tunnel...
taskkill /F /IM ngrok.exe >nul 2>&1
timeout /t 1 > nul
start "Ngrok Tunnel" cmd /k "ngrok http --domain=tracing-employee-fiddle.ngrok-free.dev 8000"

timeout /t 3 > nul

echo [3/3] Starting Custom GitHub MCP server...
.\venv\Scripts\python.exe mcp_server.py

pause
