param([switch]$NoBuild)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$dockerCommand = Get-Command docker -ErrorAction SilentlyContinue
$dockerCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe'),
    (Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe')
)
$dockerExe = if ($dockerCommand) { $dockerCommand.Source } else {
    $dockerCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (-not $dockerExe) { throw '请先启动 Docker Desktop，并将 Docker 命令加入 PATH。' }
$composeArgs = @('compose')
if ((Test-Path -LiteralPath '.env') -and (Test-Path -LiteralPath '.env.commerce')) {
    $composeArgs += @('--env-file', '.env', '--env-file', '.env.commerce')
}
if ($NoBuild) { & $dockerExe @composeArgs up -d } else { & $dockerExe @composeArgs up -d --build }
if ($LASTEXITCODE -ne 0) { throw 'Docker 启动失败，请检查上方信息。' }
Write-Host 'Aftercare Lab: http://localhost:8765'

