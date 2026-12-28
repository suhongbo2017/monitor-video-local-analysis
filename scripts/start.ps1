param(
  [switch]$Stop,
  [switch]$Status,
  [switch]$InstallAutostart,
  [switch]$UninstallAutostart,
  [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path $Root 'logs'
$PidFile = Join-Path $Logs 'server.pid'
$DaemonPidFile = Join-Path $Logs 'daemon.pid'
$StopFlag = Join-Path $Logs 'daemon.stop'
$OutLog = Join-Path $Logs 'server.out.log'
$ErrLog = Join-Path $Logs 'server.err.log'
$DaemonLog = Join-Path $Logs 'daemon.log'
$DaemonScript = Join-Path $PSScriptRoot 'server_daemon.py'
$ScriptPath = Join-Path $PSScriptRoot 'start.ps1'
$HealthUrl = "http://127.0.0.1:$Port/api/health"
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if ($pyCmd) { $Python = $pyCmd.Source }
}

function Get-ListenerAny {
  $lines = & netstat -ano -p tcp 2>$null
  foreach ($line in $lines) {
    if ($line -match "^\s*TCP\s+127\.0\.0\.1:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") { return [int]$Matches[1] }
    if ($line -match "^\s*TCP\s+0\.0\.0\.0:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") { return [int]$Matches[1] }
  }
  return $null
}

function Get-PidFileValue([string]$Path) {
  if (-not (Test-Path $Path)) { return $null }
  try {
    $raw = (Get-Content -Path $Path -TotalCount 1).Trim()
    if ($raw -match '^\d+$') { return [int]$raw }
  } catch { }
  return $null
}

function Test-ProcessAlive($ProcessId) {
  if (-not $ProcessId) { return $false }
  return [bool](Get-Process -Id ([int]$ProcessId) -ErrorAction SilentlyContinue)
}

function Test-Health {
  try {
    $resp = Invoke-WebRequest -UseBasicParsing -Uri $HealthUrl -TimeoutSec 2 -ErrorAction Stop
    return ($resp.StatusCode -eq 200)
  } catch {
    return $false
  }
}

function Show-LogTail {
  foreach ($path in @($ErrLog, $OutLog, $DaemonLog)) {
    if (Test-Path $path) {
      Write-Host "--- $path (最后 15 行) ---"
      Get-Content -Path $path -Tail 15 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
    }
  }
}

function Stop-ManagedServer {
  New-Item -ItemType Directory -Force -Path $Logs | Out-Null
  $dpid = Get-PidFileValue $DaemonPidFile
  $spid = Get-PidFileValue $PidFile
  Set-Content -Path $StopFlag -Value (Get-Date).ToString('o') -Encoding ASCII
  $deadline = (Get-Date).AddSeconds(12)
  while ((Get-Date) -lt $deadline) {
    if (-not (Test-ProcessAlive $dpid) -and -not (Test-Health) -and -not (Get-ListenerAny)) { break }
    Start-Sleep -Milliseconds 400
  }
  if (Test-ProcessAlive $dpid) {
    try { Stop-Process -Id $dpid -Force -ErrorAction SilentlyContinue } catch { }
  }
  if (Test-ProcessAlive $spid) {
    try { Stop-Process -Id $spid -Force -ErrorAction SilentlyContinue } catch { }
  }
  $listener = Get-ListenerAny
  if ($listener) {
    try {
      $info = Get-CimInstance Win32_Process -Filter "ProcessId=$listener"
      if ($info -and $info.CommandLine -match '-m\s+app') {
        Stop-Process -Id $listener -Force -ErrorAction SilentlyContinue
      }
    } catch { }
  }
  Remove-Item -Path $StopFlag, $PidFile, $DaemonPidFile -ErrorAction SilentlyContinue
  Write-Host "已停止受管服务（端口 $Port）"
}

if ($Status) {
  $listener = Get-ListenerAny
  $healthy = Test-Health
  $spid = Get-PidFileValue $PidFile
  $dpid = Get-PidFileValue $DaemonPidFile
  Write-Host "端口 ${Port} 监听 PID: $(if ($listener) { $listener } else { '无' })"
  Write-Host "健康检查 ${HealthUrl}: $(if ($healthy) { 'ok' } else { '不可用' })"
  Write-Host "受管服务 PID: $(if ($spid) { $spid } else { '无' })"
  Write-Host "守护 PID: $(if ($dpid) { $dpid } else { '无' })"
  Write-Host "日志: $OutLog | $ErrLog | $DaemonLog"
  if ($healthy) { exit 0 } else { exit 1 }
}

if ($Stop) {
  Stop-ManagedServer
  exit 0
}

if ($InstallAutostart) {
  $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  $runValue = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptPath`""
  if (-not (Test-Path $runKey)) { New-Item -Path $runKey -Force | Out-Null }
  Set-ItemProperty -Path $runKey -Name 'ImouVideoServer' -Value $runValue
  Write-Host "已安装当前用户登录自启动（HKCU Run\\ImouVideoServer）：$runValue"
  exit 0
}

if ($UninstallAutostart) {
  $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  $existing = Get-ItemProperty -Path $runKey -Name 'ImouVideoServer' -ErrorAction SilentlyContinue
  if ($existing) {
    Remove-ItemProperty -Path $runKey -Name 'ImouVideoServer' -ErrorAction SilentlyContinue
    Write-Host "已移除当前用户登录自启动（HKCU Run\\ImouVideoServer）"
  } else {
    Write-Host "未安装当前用户登录自启动（HKCU Run\\ImouVideoServer 不存在）"
  }
  exit 0
}

# ---------------- 默认：确保恰好一个 8000 实例常驻 ----------------
if (Test-Health) {
  $listener = Get-ListenerAny
  Write-Host "服务已在运行：$HealthUrl（PID $listener），不重复启动"
  exit 0
}

$existing = Get-ListenerAny
if ($existing) {
  Write-Error "端口 $Port 已被 PID $existing 占用但健康检查失败（$HealthUrl）；不启动第二实例，请先排查或执行 stop"
  exit 1
}

if (-not (Test-Path $Python)) {
  Write-Error "找不到 Python 解释器：$Python（请先创建 .venv 并安装依赖）"
  exit 1
}

New-Item -ItemType Directory -Force -Path $Logs | Out-Null
Remove-Item -Path $StopFlag -ErrorAction SilentlyContinue

$daemonCmd = "`"$Python`" `"$DaemonScript`" --port $Port --python `"$Python`""
$startupInfo = ([wmiclass]'Win32_ProcessStartup').CreateInstance()
$startupInfo.ShowWindow = 0
$created = ([wmiclass]'Win32_Process').Create($daemonCmd, $Root, $startupInfo)
if (-not $created -or $created.ReturnValue -ne 0) {
  Write-Error "通过 WMI 启动守护失败（ReturnValue=$($created.ReturnValue)）"
  exit 1
}

$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline) {
  if (Test-Health) { break }
  Start-Sleep -Milliseconds 500
}
if (Test-Health) {
  $listener = Get-ListenerAny
  Write-Host "服务已启动并脱离当前会话常驻：http://127.0.0.1:$Port/（PID $listener）"
  Write-Host "守护 PID=$($created.ProcessId)，日志：$OutLog / $ErrLog / $DaemonLog"
  exit 0
}

Write-Error "服务启动超时（45 秒）：$HealthUrl 仍不可用"
Show-LogTail
exit 1
