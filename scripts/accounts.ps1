$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$dockerExe = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe'
if (-not (Test-Path -LiteralPath $dockerExe)) { $dockerExe = (Get-Command docker).Source }
Write-Host '本机随机演示账户（用户名 / 密码 / 角色），请勿发布或截图分享：'
& $dockerExe compose exec -T app python -c "from pathlib import Path; print(Path('/data/local-accounts.txt').read_text())"
if ($LASTEXITCODE -ne 0) { throw '请先启动项目，再读取初始账户。' }
