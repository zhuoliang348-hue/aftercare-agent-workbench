param([string]$BaseUrl = 'http://127.0.0.1:8765')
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
if (-not $dockerExe) { throw '找不到 Docker Desktop 命令。' }
$health = Invoke-RestMethod "$BaseUrl/api/health"
if ($health.mode -ne 'demo') { throw '此验收脚本只运行免费演示模式，以免发起付费模型调用。' }
$orders = Invoke-RestMethod "$BaseUrl/api/orders"
$before = $orders | Where-Object id -eq 'O1002'
if (-not $before) { throw '未找到 O1002 演示订单。' }
$receipts = Invoke-RestMethod "$BaseUrl/api/receipts"
$receiptCount = @($receipts).Count
$body = @{ message = '请取消这笔待发货订单。'; order_id = 'O1002'; strategy = 'multi' } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post "$BaseUrl/api/runs" -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
if ($run.status -ne 'awaiting_approval') { throw 'O1002 应为未处理的待发货演示订单，当前无法创建确认场景。' }
& $dockerExe compose restart app
if ($LASTEXITCODE -ne 0) { throw '容器重启失败。' }
$ready = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    try {
        $health = Invoke-RestMethod "$BaseUrl/api/health" -TimeoutSec 2
        if ($health.status -eq 'ok') { $ready = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
}
if (-not $ready) { throw '重启后服务未恢复。' }
$restored = Invoke-RestMethod "$BaseUrl/api/runs/$($run.id)"
if ($restored.status -ne 'awaiting_approval' -or $restored.approval_token -ne $run.approval_token) {
    throw '容器重启后，待确认方案或确认凭据丢失。'
}
$decline = @{ approve = $false; approval_token = $restored.approval_token } | ConvertTo-Json
$cancelled = Invoke-RestMethod -Method Post "$BaseUrl/api/runs/$($run.id)/resume" -ContentType 'application/json' -Body $decline
$orders = Invoke-RestMethod "$BaseUrl/api/orders"
$after = $orders | Where-Object id -eq 'O1002'
if ($cancelled.status -ne 'cancelled' -or $after.version -ne $before.version -or $after.status -ne $before.status) {
    throw '撤回申请不应变更订单。'
}
$receipts = Invoke-RestMethod "$BaseUrl/api/receipts"
if (@($receipts).Count -ne $receiptCount) { throw '撤回申请不应创建业务回执。' }
New-Item -ItemType Directory -Path artifacts -Force | Out-Null
$report = @{ passed = $true; checked_at = (Get-Date).ToString('o'); checks = @('container restart', 'persisted approval and token', 'decline without order mutation', 'no extra receipt'); run_id = $run.id }
$report | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 artifacts/docker-smoke.json
$report | ConvertTo-Json -Depth 4
