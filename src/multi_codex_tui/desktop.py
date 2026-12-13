"""跨平台 Codex Desktop 检测与启动模块（支持 Windows MSIX 标准启动 / 双目录隔离启动，以及 macOS multi-codex app）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class DesktopAppInfo:
    """本机 Codex 桌面端探测结果。"""

    available: bool
    platform_kind: str  # "windows_msix" | "macos" | "unsupported"
    summary: str
    package_family_name: Optional[str] = None
    app_id: str = "App"
    install_location: Optional[str] = None
    executable_rel: str = "app/ChatGPT.exe"


def _ps_quote(value: str) -> str:
    """单引号转义用于 PowerShell 字面量。"""
    return "'" + value.replace("'", "''") + "'"


def detect_desktop_app() -> DesktopAppInfo:
    """探测本机是否安装了 Codex 桌面端。"""
    if sys.platform == "win32":
        return _detect_windows_msix()
    if sys.platform == "darwin":
        app_path = Path("/Applications/ChatGPT.app")
        if app_path.exists():
            return DesktopAppInfo(
                available=True,
                platform_kind="macos",
                summary="macOS Codex Desktop (/Applications/ChatGPT.app)",
                install_location=str(app_path),
            )
        return DesktopAppInfo(
            available=False,
            platform_kind="macos",
            summary="未检测到 /Applications/ChatGPT.app",
        )
    return DesktopAppInfo(
        available=False,
        platform_kind="unsupported",
        summary="Linux 平台目前无官方 Codex 桌面端，请使用「启 CLI」",
    )


def _detect_windows_msix() -> DesktopAppInfo:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    script = (
        "$pkg = Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue | Select-Object -First 1; "
        "if (-not $pkg) { exit 0 }; "
        "$appId = 'App'; $exe = 'app/ChatGPT.exe'; "
        "try { $m = Get-AppxPackageManifest $pkg; "
        "$a = $m.Package.Applications.Application | Select-Object -First 1; "
        "if ($a.Id) { $appId = [string]$a.Id }; if ($a.Executable) { $exe = [string]$a.Executable } } catch {}; "
        "@{ pfn = $pkg.PackageFamilyName; loc = $pkg.InstallLocation; ver = [string]$pkg.Version; "
        "app_id = $appId; exe = $exe } | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return DesktopAppInfo(
            available=False,
            platform_kind="windows_msix",
            summary=f"检测 Windows Codex 桌面端失败：{exc}",
        )

    raw = proc.stdout.strip()
    if proc.returncode != 0 or not raw:
        return DesktopAppInfo(
            available=False,
            platform_kind="windows_msix",
            summary="未检测到 Microsoft Store / MSIX 版 OpenAI.Codex",
        )
    try:
        data = json.loads(raw)
    except ValueError:
        return DesktopAppInfo(
            available=False,
            platform_kind="windows_msix",
            summary="无法解析 OpenAI.Codex 安装包信息",
        )

    pfn = str(data.get("pfn") or "").strip()
    if not pfn:
        return DesktopAppInfo(
            available=False,
            platform_kind="windows_msix",
            summary="OpenAI.Codex 缺少 PackageFamilyName",
        )
    ver = str(data.get("ver") or "").strip()
    return DesktopAppInfo(
        available=True,
        platform_kind="windows_msix",
        summary=f"Windows MSIX OpenAI.Codex {ver}".strip(),
        package_family_name=pfn,
        app_id=str(data.get("app_id") or "App"),
        install_location=str(data.get("loc") or "") or None,
        executable_rel=str(data.get("exe") or "app/ChatGPT.exe"),
    )


def isolated_desktop_data_dir(root_dir: str | Path, account_name: str) -> Path:
    """返回该账号专属的桌面端壳层用户数据目录：<root>/.apps/<账号名>/desktop。"""
    path = Path(root_dir) / ".apps" / account_name / "desktop"
    path.mkdir(parents=True, exist_ok=True)
    return path


def launch_desktop_standard(info: DesktopAppInfo, *, multi_codex_cli: str = "multi-codex", account_name: str = "") -> tuple[bool, str]:
    """标准方式拉起桌面端（Windows 通过 shell:AppsFolder 走当前默认 ~/.codex；macOS 走 multi-codex app）。"""
    if not info.available:
        return False, info.summary

    if info.platform_kind == "windows_msix":
        if not info.package_family_name:
            return False, "缺少 MSIX PackageFamilyName"
        aumid = f"shell:AppsFolder\\{info.package_family_name}!{info.app_id}"
        try:
            subprocess.Popen(["explorer.exe", aumid])
            return True, f"已拉起 Codex 桌面端（{aumid}）"
        except OSError as exc:
            return False, f"拉起 Codex 桌面端失败：{exc}"

    if info.platform_kind == "macos":
        if not account_name:
            return False, "缺少目标账号名"
        try:
            proc = subprocess.run(
                [multi_codex_cli, "app", account_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode == 0:
                return True, f"已通过 multi-codex app 启动 {account_name}"
            return False, (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"启动失败：{exc}"

    return False, info.summary


def launch_windows_isolated_desktop(
    info: DesktopAppInfo,
    *,
    account_name: str,
    account_dir: str | Path,
    root_dir: str | Path,
) -> tuple[bool, str]:
    """实验性：通过 Invoke-CommandInDesktopPackage 为指定账号以独立 CODEX_HOME + 独立 user-data-dir 启动 Windows 桌面端。"""
    if not info.available or info.platform_kind != "windows_msix" or not info.package_family_name:
        return False, "当前环境不支持 Windows MSIX 双目录隔离启动"
    if not info.install_location:
        return False, "未获取到 OpenAI.Codex 安装路径"

    exe_path = Path(info.install_location) / info.executable_rel.replace("/", os.sep)
    if not exe_path.is_file():
        fallback = Path(info.install_location) / "app" / "ChatGPT.exe"
        if fallback.is_file():
            exe_path = fallback
        else:
            return False, f"找不到桌面端主程序：{exe_path}"

    user_data_dir = isolated_desktop_data_dir(root_dir, account_name)
    acc_dir_str = str(Path(account_dir))
    data_dir_str = str(user_data_dir)
    args_str = f'--user-data-dir="{data_dir_str}"'

    ps_script = (
        f"$env:CODEX_HOME = {_ps_quote(acc_dir_str)}; "
        f"$env:CODEX_ELECTRON_USER_DATA_PATH = {_ps_quote(data_dir_str)}; "
        f"Invoke-CommandInDesktopPackage -PackageFamilyName {_ps_quote(info.package_family_name)} "
        f"-AppId {_ps_quote(info.app_id)} "
        f"-Command {_ps_quote(str(exe_path))} "
        f"-Args {_ps_quote(args_str)} -PreventBreakaway"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            return True, f"已以双目录隔离模式启动 {account_name}（userData: {data_dir_str}）"
        detail = (proc.stderr or proc.stdout).strip()
        return False, f"隔离启动失败：{detail or f'exit {proc.returncode}'}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"隔离启动异常：{exc}"
