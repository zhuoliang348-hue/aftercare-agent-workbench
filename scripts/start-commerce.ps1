param([switch]$Native, [switch]$NoBuild, [string]$ProxyUrl = '')
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Set-Location $taskRoot
$dockerExe = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe'
if (-not (Test-Path -LiteralPath $dockerExe)) { $dockerExe = (Get-Command docker).Source }
python scripts/setup_commerce.py
if ($LASTEXITCODE -ne 0) { throw 'Commerce configuration failed' }
$commercePort = 9000
Get-Content -LiteralPath '.env.commerce' | ForEach-Object {
  if ($_ -match '^COMMERCE_PORT=(\d+)$') { $commercePort = [int]$Matches[1] }
}
$healthUrl = "http://localhost:$commercePort/health"

if (-not $Native) {
  if ($ProxyUrl) {
    $env:HTTP_PROXY = $ProxyUrl
    $env:HTTPS_PROXY = $ProxyUrl
    $env:NO_PROXY = 'localhost,127.0.0.1,host.docker.internal'
  }
  if ($NoBuild) {
    & $dockerExe compose --env-file .env.commerce -f compose.commerce.yaml --profile full up -d --no-build --pull never
  } else {
    & $dockerExe compose --env-file .env.commerce -f compose.commerce.yaml --profile full up -d --build
  }
  if ($LASTEXITCODE -ne 0) {
    throw 'Medusa startup failed. See Docker output above. For existing images use -NoBuild; to rebuild with your proxy use -ProxyUrl http://127.0.0.1:7897.'
  }
  Write-Host "Medusa container starting: $healthUrl"
  return
}
& $dockerExe compose --env-file .env.commerce -f compose.commerce.yaml up -d postgres
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL startup failed' }
try { if ((Invoke-WebRequest $healthUrl -TimeoutSec 3).StatusCode -eq 200) { Write-Host 'Medusa already running'; exit 0 } } catch {}
Set-Location (Join-Path $taskRoot 'integrations/medusa')
if (-not (Test-Path -LiteralPath 'node_modules/@medusajs/cli/cli.js')) {
  npm install --ignore-scripts --no-audit --no-fund
  if ($LASTEXITCODE -ne 0) { throw 'Medusa dependency installation failed' }
}
node node_modules/@medusajs/cli/cli.js db:migrate
if ($LASTEXITCODE -ne 0) { throw 'Medusa database migration failed' }
node scripts/migrate-aftercare.cjs
if ($LASTEXITCODE -ne 0) { throw 'Aftercare bridge migration failed; check duplicate-key preflight' }
$logRoot = Join-Path $taskRoot '.cache'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
$process = Start-Process -FilePath (Get-Command node).Source -ArgumentList @('node_modules/@medusajs/cli/cli.js','develop','--host','0.0.0.0','--port',([string]$commercePort)) -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot 'medusa.log') -RedirectStandardError (Join-Path $logRoot 'medusa-error.log')
Write-Host ('Medusa starting; PID ' + $process.Id + '; health ' + $healthUrl)
