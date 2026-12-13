<#
.SYNOPSIS
    Windows 一键安装 / 更新 multi-codex 与 mcx (multi-codex-tui)
.EXAMPLE
    # 远程一行安装或更新（推荐）
    irm https://raw.githubusercontent.com/YeRongfeng/multi-codex-tui/main/install.ps1 | iex

    # 本地克隆后安装或更新
    .\install.ps1
    .\install.ps1 -Editable
    .\install.ps1 -Update
#>
param(
    [string]$Repo = "YeRongfeng/multi-codex-tui",
    [string]$Branch = "main",
    [switch]$Editable,
    [switch]$Update,
    [switch]$SkipMultiCodex
)

$ErrorActionPreference = "Stop"

function Write-Step([string]$msg) {
    Write-Host "[mcx-install] $msg" -ForegroundColor Cyan
}

function Write-Ok([string]$msg) {
    Write-Host "[mcx-install] OK: $msg" -ForegroundColor Green
}

function Write-WarnMsg([string]$msg) {
    Write-Host "[mcx-install] WARN: $msg" -ForegroundColor Yellow
}

function Refresh-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $localBin = Join-Path $HOME ".local\bin"
    $parts = @($machine, $user, $localBin) | Where-Object { $_ -and $_.Trim() -ne "" }
    $env:Path = ($parts -join ";")
}

function Ensure-Uv {
    Refresh-SessionPath
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) { return $uvCmd.Source }

    $localUv = Join-Path $HOME ".local\bin\uv.exe"
    if (Test-Path $localUv) { return $localUv }

    Write-Step "未检测到 uv，正在安装 uv（用于隔离管理 multi-codex 与 mcx，不污染全局 Python）..."
    try {
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
        Refresh-SessionPath
        $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
        if ($uvCmd) { return $uvCmd.Source }
        if (Test-Path $localUv) { return $localUv }
    } catch {
        Write-WarnMsg "自动安装 uv 失败：$($_.Exception.Message)"
    }
    return $null
}

# 判断是否处于本地源码仓库内运行
$scriptDir = $null
if ($PSScriptRoot) {
    $candidate = Join-Path $PSScriptRoot "pyproject.toml"
    if (Test-Path $candidate) {
        $scriptDir = $PSScriptRoot
    }
}

$repoGitUrl = "git+https://github.com/$Repo.git@$Branch"
if ($scriptDir -and $Update -and (Test-Path (Join-Path $scriptDir ".git"))) {
    Write-Step "正在拉取最新源码（git pull --ff-only）..."
    git -C $scriptDir pull --ff-only
}

$uvBin = Ensure-Uv

if ($uvBin) {
    Write-Step "使用 uv: $uvBin"

    if (-not $SkipMultiCodex) {
        Write-Step "安装 / 升级底层依赖 multi-codex..."
        & $uvBin tool install --upgrade multi-codex
        if ($LASTEXITCODE -ne 0) {
            Write-WarnMsg "multi-codex 安装或升级返回退出码 $LASTEXITCODE，继续安装 mcx..."
        }
    }

    if ($scriptDir) {
        if ($Editable) {
            Write-Step "以可编辑模式安装本地 mcx: $scriptDir"
            & $uvBin tool install --force --editable $scriptDir
        } else {
            Write-Step "从本地源码安装 mcx: $scriptDir"
            & $uvBin tool install --force $scriptDir
        }
    } else {
        Write-Step "从 GitHub 安装 / 更新 mcx: $repoGitUrl"
        & $uvBin tool install --force --reinstall $repoGitUrl
    }
    if ($LASTEXITCODE -ne 0) {
        throw "mcx 安装失败（exit $LASTEXITCODE）。如果 mcx 正在运行，请先按 q 关闭后重试。"
    }
} else {
    Write-WarnMsg "未找到 uv，回退使用 pipx / pip 安装..."
    $pipxCmd = Get-Command pipx -ErrorAction SilentlyContinue
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pipxCmd) {
        if (-not $SkipMultiCodex) { & $pipxCmd.Source install --force multi-codex }
        if ($scriptDir) {
            if ($Editable) { & $pipxCmd.Source install --force --editable $scriptDir }
            else { & $pipxCmd.Source install --force $scriptDir }
        } else {
            & $pipxCmd.Source install --force $repoGitUrl
        }
    } elseif ($pyCmd) {
        if (-not $SkipMultiCodex) { & $pyCmd.Source -m pip install --user --upgrade multi-codex }
        if ($scriptDir) {
            if ($Editable) { & $pyCmd.Source -m pip install --user -e $scriptDir }
            else { & $pyCmd.Source -m pip install --user --upgrade $scriptDir }
        } else {
            & $pyCmd.Source -m pip install --user --upgrade $repoGitUrl
        }
    } else {
        throw "未找到 uv、pipx 或 python，请先安装 Python 3.9+ 或 uv。"
    }
}

# 检查 ~/.local/bin 是否已加入用户 PATH
$localBin = Join-Path $HOME ".local\bin"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $localBin) {
    Write-Step "正在将 $localBin 加入当前用户 PATH..."
    $newUserPath = if ($userPath) { "$userPath;$localBin" } else { $localBin }
    [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
    Write-WarnMsg "已更新用户 PATH；如当前终端识别不到 mcx，请重开一个新终端窗口。"
}
Refresh-SessionPath

Write-Host ""
$mcVer = try { (& multi-codex --version 2>&1) } catch { "(未检测到)" }
$mcxVer = try { (& mcx --version 2>&1) } catch { "(请重开终端后运行 mcx --version)" }
Write-Ok "安装完成！"
Write-Host "  multi-codex : $mcVer"
Write-Host "  mcx         : $mcxVer"
Write-Host ""
Write-Host "提示：请使用【普通权限】终端运行 `mcx`（避免管理员权限导致新建目录被桌面端拒绝访问）。" -ForegroundColor Gray
