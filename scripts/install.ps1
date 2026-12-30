param(
  [switch]$Dev,
  [switch]$Force,
  [switch]$SkipModel,
  [switch]$SkipSdk,
  [string]$SdkZip = "",
  [string]$PipIndex = "",
  [switch]$Autostart,
  [switch]$LocalOnly,
  [switch]$NoFirewall,
  [switch]$NoStart,
  [switch]$NoBrowser,
  [switch]$Check,
  [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $Root '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$ReqFile = Join-Path $Root 'requirements.txt'
if ($Dev) { $ReqFile = Join-Path $Root 'requirements-dev.txt' }
$EnvFile = Join-Path $Root '.env'
$EnvExample = Join-Path $Root '.env.example'
$StartScript = Join-Path $Root 'scripts\start.ps1'
$CheckScript = Join-Path $Root 'scripts\check_env.py'
$ConfigureScript = Join-Path $Root 'scripts\configure_lan.py'

function Write-Step([string]$Text) {
  Write-Host ""
  Write-Host "==> $Text" -ForegroundColor Cyan
}
function Write-Warn([string]$Text) {
  Write-Host "[提示] $Text" -ForegroundColor Yellow
}

function Invoke-StartScript([string[]]$Arguments) {
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $StartScript @Arguments | ForEach-Object { Write-Host $_ }
  return [int]$LASTEXITCODE
}

function Set-AccessMode([string]$Mode) {
  & $VenvPython $ConfigureScript --mode $Mode --json | Out-Null
  if ($LASTEXITCODE -ne 0) {
    Write-Error "保存访问模式失败：$Mode"
    exit 1
  }
}

function Get-AccessInfo {
  $raw = & $VenvPython $ConfigureScript --json 2>$null
  if ($LASTEXITCODE -ne 0 -or -not $raw) { return $null }
  try { return ($raw | ConvertFrom-Json) } catch { return $null }
}

function Ensure-LanFirewall([int]$FirewallPort) {
  $ruleName = "Imou Video Monitor TCP $FirewallPort"
  try {
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($existing) {
      Write-Host "已存在防火墙规则：$ruleName（专用网络 TCP $FirewallPort）"
      return $true
    }
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $FirewallPort -Profile Private -RemoteAddress LocalSubnet -ErrorAction Stop | Out-Null
    Write-Host "已添加 Windows 防火墙规则：$ruleName（仅专用网络 + 本地子网，TCP $FirewallPort）"
    return $true
  } catch {
    Write-Warn "未能自动添加 Windows 防火墙规则（通常需要管理员权限）。"
    Write-Host "请以管理员身份打开 PowerShell 执行："
    Write-Host "  New-NetFirewallRule -DisplayName `"$ruleName`" -Direction Inbound -Action Allow -Protocol TCP -LocalPort $FirewallPort -Profile Private -RemoteAddress LocalSubnet"
    return $false
  }
}

if ($Check) {
  if (-not (Test-Path $VenvPython)) {
    Write-Host "未找到虚拟环境：$VenvPython" -ForegroundColor Red
    Write-Host "请先双击 install.cmd 完成安装。"
    exit 1
  }
  if (Test-Path $CheckScript) {
    & $VenvPython $CheckScript
    exit $LASTEXITCODE
  }
  & $VenvPython --version
  Write-Host ".env: $(if (Test-Path $EnvFile) { '存在' } else { '缺失' })"
  exit 0
}

Write-Host "监控视频分析 · 一键安装" -ForegroundColor Cyan
Write-Host "项目目录：$Root"
Write-Host "安装内容：Python 虚拟环境 / 依赖 / .env / YOLO11n 模型 /（可选）大华 NetSDK / 启动服务 / 打开浏览器"

Write-Step "检查 Python 与虚拟环境"
$createdVenv = $false
if (-not (Test-Path $VenvPython)) {
  $createdVenv = $true
  $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
  $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
  if ($pyLauncher) {
    Write-Host "创建 .venv（py -3.11）..."
    & py -3.11 -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
      Write-Host "py -3.11 不可用，尝试默认 py..."
      & py -3 -m venv $VenvDir
    }
  } elseif ($pythonCmd) {
    Write-Host "创建 .venv（python）..."
    & $pythonCmd.Source -m venv $VenvDir
  } else {
    Write-Error "未找到 Python。请先安装 Python 3.11 x64（勾选 Add python.exe to PATH），然后重新双击 install.cmd。"
    exit 1
  }
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) {
    Write-Error "创建虚拟环境失败。请确认已安装 Python 3.11 x64。"
    exit 1
  }
} else {
  Write-Host "复用已有虚拟环境：$VenvPython"
}

& $VenvPython -c "import sys; ok=(3,10)<=sys.version_info[:2]<(3,13); print('Python', '.'.join(map(str, sys.version_info[:3]))); sys.exit(0 if ok else 1)"
if ($LASTEXITCODE -ne 0) {
  Write-Error "当前 .venv 的 Python 版本不受支持（需要 3.10–3.12，推荐 3.11）。请删除 .venv 后重新安装。"
  exit 1
}

Write-Step "安装 Python 依赖"
if ($createdVenv -or $Force) {
  & $VenvPython -m pip install --upgrade pip
  if ($LASTEXITCODE -ne 0) { Write-Error "升级 pip 失败，请检查网络或使用 -PipIndex 指定镜像。"; exit 1 }
}
$pipArgs = @('-m', 'pip', 'install')
if ($PipIndex) { $pipArgs += @('-i', $PipIndex) }
$pipArgs += @('-r', $ReqFile)
Write-Host "pip install -r $ReqFile"
& $VenvPython @pipArgs
if ($LASTEXITCODE -ne 0) {
  Write-Error "依赖安装失败。可尝试：install.cmd -PipIndex https://pypi.tuna.tsinghua.edu.cn/simple"
  exit 1
}

Write-Step "准备 .env 配置"
if (-not (Test-Path $EnvFile)) {
  if (-not (Test-Path $EnvExample)) {
    Write-Error "缺少配置模板：$EnvExample"
    exit 1
  }
  Copy-Item -Path $EnvExample -Destination $EnvFile
  Write-Host "已创建 .env（来自 .env.example）；大华 NVR 可在页面「配置」中填写。"
} else {
  Write-Host "保留已有 .env（不覆盖、不写入任何凭据）。"
}

Write-Step "配置访问方式与防火墙"
if ($LocalOnly) {
  Set-AccessMode 'local'
  Write-Host "仅本机模式：监听 127.0.0.1，不开放局域网。"
} else {
  Set-AccessMode 'lan'
  Write-Host "局域网模式：服务将监听 0.0.0.0，内网其它电脑可通过局域网地址访问。"
}
$access = Get-AccessInfo
$effectivePort = if ($access -and $access.port) { [int]$access.port } else { $Port }
if (-not $LocalOnly -and -not $NoFirewall) {
  $firewallOk = Ensure-LanFirewall -FirewallPort $effectivePort
  if (-not $firewallOk) {
    Write-Warn "如果其它电脑无法访问，请以管理员身份重新运行 install.cmd，或手动添加上述防火墙规则。"
  }
}
if (-not $LocalOnly) {
  Write-Host "首次访问请先在服务器本机浏览器打开 http://127.0.0.1:$effectivePort/ 设置管理员访问密码；"
  Write-Host "设置成功后，局域网其它电脑才会允许登录访问。"
}

if ($SkipModel) {
  Write-Host "跳过模型下载（-SkipModel）。"
} else {
  Write-Step "检查并下载 YOLO11n 模型"
  & $VenvPython (Join-Path $Root 'scripts\download_model.py')
  if ($LASTEXITCODE -ne 0) {
    Write-Warn "模型下载失败；首次视频分析时会再尝试自动下载（请检查网络）。"
  }
}

$sdkReady = $false
$sdkDir = Join-Path $Root '.cache\dahua_sdk\sdk\libs'
$sdkFound = $false
if ($SkipSdk) {
  Write-Host "跳过官方 SDK 安装（-SkipSdk）。"
} else {
  Write-Step "安装官方大华 NetSDK（局域网直连）"
  if (-not $SdkZip -and $env:DAHUA_SDK_ZIP) { $SdkZip = $env:DAHUA_SDK_ZIP }
  if (-not $SdkZip) {
    $downloads = Join-Path $env:USERPROFILE 'Downloads'
    if (Test-Path $downloads) {
      $candidate = Get-ChildItem -Path $downloads -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like 'General_NetSDK*Win64*.zip' -or $_.Name -like 'General_NetSDK*Win64*.7z' -or $_.Name -like '*NetSDK*Win64*.zip' -or $_.Name -like '*NetSDK*Win64*.7z' } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
      if ($candidate) {
        $SdkZip = $candidate.FullName
        Write-Host "自动发现 SDK 包：$SdkZip"
      }
    }
  }
  if ($SdkZip) {
    if (-not (Test-Path $SdkZip)) {
      Write-Warn "指定的 SDK 包不存在：$SdkZip"
    } else {
      $sdkFound = $true
      $sdkArgs = @((Join-Path $Root 'scripts\install_dahua_sdk.py'), '--zip', $SdkZip)
      if ($Force) { $sdkArgs += '--force' }
      & $VenvPython @sdkArgs
      if ($LASTEXITCODE -eq 0) {
        $sdkReady = $true
      } else {
        Write-Warn "SDK 安装失败；本地视频分析仍可使用，稍后可重新运行 install.cmd -SdkZip <官方压缩包>。"
      }
    }
  } else {
    Write-Warn "未找到官方 SDK 包。可从大华官网下载 Win64 包后运行：install.cmd -SdkZip <zip/7z 路径>"
    Write-Host "  官方页面：https://support.dahuatech.com/sdkindex/sdkExploit"
  }
}
if (-not $sdkReady) {
  $sdkReady = Test-Path (Join-Path $sdkDir 'dhnetsdk.dll')
}

if ($Autostart) {
  Write-Step "安装开机自启动"
  Invoke-StartScript @('-InstallAutostart') | Out-Null
}

if (-not $NoStart) {
  Write-Step "启动本地服务"
  $exit = Invoke-StartScript @('-Port', "$effectivePort")
  if ($exit -ne 0) {
    Write-Error "服务启动失败（端口 $effectivePort）。请检查上方错误，或运行 start.cmd -Status 查看日志。"
    exit $exit
  }
}

if (-not $NoStart -and -not $NoBrowser) {
  Write-Step "打开浏览器"
  $url = "http://127.0.0.1:$effectivePort/"
  try {
    Start-Process $url
    Write-Host "已打开：$url"
  } catch {
    Write-Host "请手动打开：$url"
  }
}

Write-Host ""
Write-Host "安装完成。" -ForegroundColor Green
$access = Get-AccessInfo
Write-Host "本机访问：http://127.0.0.1:$effectivePort/"
if ($access -and $access.lan_urls -and $access.lan_urls.Count -gt 0) {
  foreach ($lanUrl in $access.lan_urls) {
    Write-Host "局域网访问：$lanUrl"
  }
}
Write-Host "下一步：首次请在本机页面设置管理员访问密码；之后进入「配置」页新增或修改大华 NVR 并保存（自动写入 .env）；进入「大华直连」查询/下载录像。"
if ($sdkReady) {
  Write-Host "SDK 状态：已安装（dhnetsdk.dll 就绪）"
} else {
  Write-Host "SDK 状态：未安装（仅本地视频分析可用）"
}
Write-Host "常用命令：start.cmd -Status / start.cmd -Stop / start.cmd -InstallAutostart / install.cmd -Check"
exit 0
