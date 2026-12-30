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
$PortArgumentExplicit = $PSBoundParameters.ContainsKey('Port')
if (-not $PortArgumentExplicit -and (Test-Path (Join-Path $Root '.env'))) {
  try {
    foreach ($line in Get-Content -Path (Join-Path $Root '.env') -Encoding UTF8) {
      if ($line -match '^\s*APP_PORT\s*=\s*(\d+)\s*$') {
        $candidate = [int]$Matches[1]
        if ($candidate -ge 1 -and $candidate -le 65535) { $Port = $candidate }
        break
      }
    }
  } catch { }
}
$HealthUrl = "http://127.0.0.1:$Port/api/health"
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if ($pyCmd) { $Python = $pyCmd.Source }
}

function Get-ListenerAny {
  $lines = & netstat -ano -p tcp 2>$null
  foreach ($line in $lines) {
    if ($line -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") { return [int]$Matches[1] }
  }
  return $null
}

function Get-AccessUrls {
  $dotEnv = Join-Path $Root '.env'
  $appHost = '127.0.0.1'
  if (Test-Path $dotEnv) {
    try {
      foreach ($line in Get-Content -Path $dotEnv -Encoding UTF8) {
        if ($line -match '^\s*APP_HOST\s*=\s*(.*?)\s*$') {
          $value = $Matches[1].Trim().Trim('"').Trim("'")
          if ($value) { $appHost = $value }
          break
        }
      }
    } catch { }
  }
  $local = "http://127.0.0.1:$Port/"
  $lan = @()
  if ($appHost -and $appHost -notmatch '^(127\.0\.0\.1|localhost|::1)$') {
    if ($appHost -match '^(0\.0\.0\.0|::)$') {
      try {
        $lan = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
          Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } |
          Select-Object -ExpandProperty IPAddress -Unique |
          ForEach-Object { "http://${_}:$Port/" })
      } catch { $lan = @() }
    } else {
      $lan = @("http://${appHost}:$Port/")
    }
  }
  return @{ AppHost = $appHost; Local = $local; Lan = $lan }
}

function Show-AccessUrls {
  $info = Get-AccessUrls
  Write-Host "本机访问：$($info.Local)"
  foreach ($url in $info.Lan) { Write-Host "局域网访问：$url" }
  if ($info.AppHost -and $info.AppHost -notmatch '^(127\.0\.0\.1|localhost|::1)$') {
    $authFile = Join-Path $Root 'data\auth.json'
    if (-not (Test-Path $authFile)) {
      Write-Host "提示：尚未设置管理员访问密码；请在服务器本机打开页面设置后，局域网其它电脑才能登录访问。"
    }
  }
}

function Test-IsAdmin {
  try {
    return [bool](([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))
  } catch { return $false }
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
  Show-AccessUrls
  if ($healthy) { exit 0 } else { exit 1 }
}

if ($Stop) {
  Stop-ManagedServer
  exit 0
}

if ($InstallAutostart) {
  $taskName = 'ImouVideoServer'
  $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  $runValue = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptPath`""
  $installedTask = $false
  if (Test-IsAdmin) {
    try {
      $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptPath`""
      $trigger = New-ScheduledTaskTrigger -AtStartup
      $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
      $taskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
      Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $taskSettings -Force | Out-Null
      Write-Host "已安装开机自启动计划任务（SYSTEM，开机启动，无需登录桌面）：$taskName"
      $installedTask = $true
    } catch {
      Write-Host "无法创建 SYSTEM 开机计划任务：$($_.Exception.Message)"
    }
  }
  if (-not $installedTask) {
    if (-not (Test-Path $runKey)) { New-Item -Path $runKey -Force | Out-Null }
    Set-ItemProperty -Path $runKey -Name 'ImouVideoServer' -Value $runValue
    Write-Host "已安装当前用户登录自启动（HKCU Run\\ImouVideoServer）：$runValue"
    Write-Host "提示：如需无人值守开机自启，请以管理员身份运行 start.cmd -InstallAutostart 安装 SYSTEM 计划任务。"
  }
  exit 0
}

if ($UninstallAutostart) {
  try {
    Unregister-ScheduledTask -TaskName 'ImouVideoServer' -Confirm:$false -ErrorAction Stop
    Write-Host "已移除开机自启动计划任务：ImouVideoServer"
  } catch { }
  $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  $existing = Get-ItemProperty -Path $runKey -Name 'ImouVideoServer' -ErrorAction SilentlyContinue
  if ($existing) {
    Remove-ItemProperty -Path $runKey -Name 'ImouVideoServer' -ErrorAction SilentlyContinue
    Write-Host "已移除当前用户登录自启动（HKCU Run\\ImouVideoServer）"
  } else {
    Write-Host "未发现当前用户登录自启动（HKCU Run\\ImouVideoServer 不存在）"
  }
  exit 0
}

# ---------------- 默认：确保恰好一个 8000 实例常驻 ----------------
if (Test-Health) {
  $listener = Get-ListenerAny
  Write-Host "服务已在运行：$HealthUrl（PID $listener），不重复启动"
  Show-AccessUrls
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
  Show-AccessUrls
  exit 0
}

Write-Error "服务启动超时（45 秒）：$HealthUrl 仍不可用"
Show-LogTail
exit 1
