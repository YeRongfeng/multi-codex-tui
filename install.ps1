<#
.SYNOPSIS
    One-line Windows installer and updater for multi-codex and mcx (multi-codex-tui).
.EXAMPLE
    # Remote one-line install or update (PowerShell 5.1 & 7+, no BOM)
    irm https://raw.githubusercontent.com/YeRongfeng/multi-codex-tui/main/install.ps1 | iex

    # Local clone install or update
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

    Write-Step "uv not found; installing uv to manage multi-codex and mcx cleanly..."
    try {
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
        Refresh-SessionPath
        $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
        if ($uvCmd) { return $uvCmd.Source }
        if (Test-Path $localUv) { return $localUv }
    } catch {
        Write-WarnMsg "Auto-install of uv failed: $($_.Exception.Message)"
    }
    return $null
}

# Detect whether running from a local git clone of multi-codex-tui
$scriptDir = $null
if ($PSScriptRoot) {
    $candidate = Join-Path $PSScriptRoot "pyproject.toml"
    if (Test-Path $candidate) {
        $scriptDir = $PSScriptRoot
    }
}

$repoGitUrl = "git+https://github.com/$Repo.git@$Branch"
if ($scriptDir -and $Update -and (Test-Path (Join-Path $scriptDir ".git"))) {
    Write-Step "Pulling latest source (git pull --ff-only)..."
    git -C $scriptDir pull --ff-only
}

$uvBin = Ensure-Uv

if ($uvBin) {
    Write-Step "Using uv: $uvBin"

    if (-not $SkipMultiCodex) {
        Write-Step "Installing / upgrading multi-codex..."
        & $uvBin tool install --upgrade multi-codex
        if ($LASTEXITCODE -ne 0) {
            Write-WarnMsg "multi-codex returned exit code $LASTEXITCODE; continuing with mcx..."
        }
    }

    if ($scriptDir) {
        if ($Editable) {
            Write-Step "Installing local mcx in editable mode: $scriptDir"
            & $uvBin tool install --force --editable $scriptDir
        } else {
            Write-Step "Installing mcx from local source: $scriptDir"
            & $uvBin tool install --force $scriptDir
        }
    } else {
        Write-Step "Installing / updating mcx from GitHub: $repoGitUrl"
        & $uvBin tool install --force --reinstall $repoGitUrl
    }
    if ($LASTEXITCODE -ne 0) {
        throw "mcx install failed (exit $LASTEXITCODE). If mcx is currently running, press q to exit and retry."
    }
} else {
    Write-WarnMsg "uv unavailable; falling back to pipx / pip..."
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
        throw "Neither uv, pipx, nor python was found. Please install Python 3.9+ or uv first."
    }
}

# Ensure ~/.local/bin is in user PATH
$localBin = Join-Path $HOME ".local\bin"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $localBin) {
    Write-Step "Adding $localBin to user PATH..."
    $newUserPath = if ($userPath) { "$userPath;$localBin" } else { $localBin }
    [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
    Write-WarnMsg "User PATH updated; open a new terminal if mcx is not recognized yet."
}
Refresh-SessionPath

Write-Host ""
$mcVer = try { (& multi-codex --version 2>&1) } catch { "(not detected)" }
$mcxVer = try { (& mcx --version 2>&1) } catch { "(open a new terminal and run: mcx --version)" }
Write-Ok "Installation complete!"
Write-Host "  multi-codex : $mcVer"
Write-Host "  mcx         : $mcxVer"
Write-Host ""
Write-Host "Tip: Run 'mcx' in a NORMAL (non-Administrator) terminal so Codex Desktop can access ~/.cx." -ForegroundColor Gray
