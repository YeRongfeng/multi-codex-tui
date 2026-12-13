"""mcx 自检与跨平台自更新模块（支持 Git 可编辑源码更新、uv tool / pipx / pip 及 Windows 防自锁更新）。"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import __version__

DEFAULT_REPO = "YeRongfeng/multi-codex-tui"
DEFAULT_BRANCH = "main"

_VERSION_LINE_RE = re.compile(r'^\s*version\s*=\s*["\']([^"\']+)["\']\s*$', flags=re.MULTILINE)


@dataclass
class InstallEnv:
    """当前 mcx 安装方式探测结果。"""

    mode: str  # "git_editable" | "uv_tool" | "pipx" | "pip"
    repo_dir: Optional[Path] = None
    local_commit: Optional[str] = None
    tool_bin: Optional[str] = None
    description: str = ""


@dataclass
class UpdateCheckResult:
    """远端版本检查结果。"""

    ok: bool
    current_version: str
    remote_version: Optional[str] = None
    local_commit: Optional[str] = None
    remote_commit: Optional[str] = None
    remote_commit_message: Optional[str] = None
    has_update: bool = False
    reason: str = ""
    error: Optional[str] = None
    install_env: Optional[InstallEnv] = None


@dataclass
class UpdateRunResult:
    """执行更新的结果。"""

    ok: bool
    message: str
    output: str = ""
    need_restart: bool = False
    deferred_exit: bool = False


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", version_str or "")
    return tuple(int(p) for p in parts) if parts else (0,)


def is_newer_version(remote: str, current: str) -> bool:
    r = parse_version_tuple(remote)
    c = parse_version_tuple(current)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def detect_install_env(package_file: Optional[Path] = None) -> InstallEnv:
    """自动探测当前 mcx 的安装形态（Git 源码可编辑 vs uv tool / pipx / pip）。"""
    src_file = (package_file or Path(__file__)).resolve()
    # 结构: <repo>/src/multi_codex_tui/updater.py
    if len(src_file.parents) >= 3:
        candidate_repo = src_file.parents[2]
        if (candidate_repo / ".git").exists() and (candidate_repo / "pyproject.toml").is_file():
            local_sha = _git_short_head(candidate_repo)
            return InstallEnv(
                mode="git_editable",
                repo_dir=candidate_repo,
                local_commit=local_sha,
                tool_bin=shutil.which("git"),
                description=f"Git 源码可编辑安装 ({candidate_repo})",
            )

    uv_bin = shutil.which("uv")
    if not uv_bin:
        local_uv = Path.home() / ".local" / "bin" / ("uv.exe" if sys.platform == "win32" else "uv")
        if local_uv.is_file():
            uv_bin = str(local_uv)
    if uv_bin:
        return InstallEnv(
            mode="uv_tool",
            tool_bin=uv_bin,
            description=f"uv tool 安装 ({uv_bin})",
        )

    pipx_bin = shutil.which("pipx")
    if pipx_bin:
        return InstallEnv(
            mode="pipx",
            tool_bin=pipx_bin,
            description=f"pipx 安装 ({pipx_bin})",
        )

    return InstallEnv(
        mode="pip",
        tool_bin=sys.executable,
        description=f"pip 安装 ({sys.executable})",
    )


def _git_short_head(repo_dir: Path) -> Optional[str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=creationflags,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _http_get_text(url: str, *, timeout: float = 5.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json, text/plain;q=0.9",
            "User-Agent": f"multi-codex-tui/{__version__}",
        },
        method="GET",
    )
    ssl_ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
        return resp.read(256 * 1024).decode("utf-8", errors="replace")


def check_for_updates(
    *,
    repo: str = DEFAULT_REPO,
    branch: str = DEFAULT_BRANCH,
    timeout: float = 5.0,
) -> UpdateCheckResult:
    """只读检查 GitHub 远端最新版本号与最新提交，永不抛未捕获异常。"""
    env = detect_install_env()
    raw_url = f"https://raw.githubusercontent.com/{repo}/{branch}/pyproject.toml"
    commits_url = f"https://api.github.com/repos/{repo}/commits/{branch}"

    remote_version: Optional[str] = None
    remote_commit: Optional[str] = None
    remote_msg: Optional[str] = None

    try:
        pyproject_text = _http_get_text(raw_url, timeout=timeout)
        match = _VERSION_LINE_RE.search(pyproject_text)
        if match:
            remote_version = match.group(1).strip()
    except urllib.error.HTTPError as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=__version__,
            local_commit=env.local_commit,
            error=f"无法读取远端版本（HTTP {exc.code}）",
            install_env=env,
        )
    except Exception as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=__version__,
            local_commit=env.local_commit,
            error=f"检查更新失败：{exc}",
            install_env=env,
        )

    # 额外查最新提交 SHA 与摘要（若受 GitHub API 限流则优雅忽略）
    try:
        commit_data = json.loads(_http_get_text(commits_url, timeout=min(timeout, 4.0)))
        if isinstance(commit_data, dict):
            sha = str(commit_data.get("sha") or "").strip()
            if sha:
                remote_commit = sha[:7]
            cobj = commit_data.get("commit")
            if isinstance(cobj, dict) and isinstance(cobj.get("message"), str):
                remote_msg = cobj["message"].splitlines()[0].strip()[:80]
    except Exception:
        pass

    has_update = False
    reason = "当前已是最新版本"
    if remote_version and is_newer_version(remote_version, __version__):
        has_update = True
        reason = f"发现新版本 v{remote_version}（当前 v{__version__}）"
    elif env.local_commit and remote_commit and not remote_commit.startswith(env.local_commit[:7]):
        has_update = True
        reason = f"远端有新提交 {remote_commit}（本地 {env.local_commit}）"

    return UpdateCheckResult(
        ok=True,
        current_version=__version__,
        remote_version=remote_version,
        local_commit=env.local_commit,
        remote_commit=remote_commit,
        remote_commit_message=remote_msg,
        has_update=has_update,
        reason=reason,
        install_env=env,
    )


def build_package_upgrade_commands(
    env: InstallEnv,
    *,
    repo: str = DEFAULT_REPO,
    branch: str = DEFAULT_BRANCH,
    with_multi_codex: bool = False,
) -> list[list[str]]:
    """构造不同安装模式下的包升级命令序列。"""
    git_spec = f"git+https://github.com/{repo}.git@{branch}"
    cmds: list[list[str]] = []

    if env.mode == "uv_tool" and env.tool_bin:
        if with_multi_codex:
            cmds.append([env.tool_bin, "tool", "install", "--upgrade", "multi-codex"])
        cmds.append([env.tool_bin, "tool", "install", "--force", "--reinstall", git_spec])
    elif env.mode == "pipx" and env.tool_bin:
        if with_multi_codex:
            cmds.append([env.tool_bin, "upgrade", "multi-codex"])
        cmds.append([env.tool_bin, "install", "--force", git_spec])
    else:
        py = env.tool_bin or sys.executable
        if with_multi_codex:
            cmds.append([py, "-m", "pip", "install", "--user", "--upgrade", "multi-codex"])
        cmds.append([py, "-m", "pip", "install", "--user", "--upgrade", "--force-reinstall", git_spec])

    return cmds


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _spawn_windows_deferred_upgrade(cmds: list[list[str]]) -> tuple[bool, str]:
    """Windows 下运行中的 mcx.exe 会锁定自身文件，延迟 1.5s 等当前进程退出后在新窗口中完成覆盖升级。"""
    ps_lines = [
        "Start-Sleep -Milliseconds 1500",
        "Write-Host '[mcx-update] 正在从 GitHub 更新 mcx...' -ForegroundColor Cyan",
    ]
    for cmd in cmds:
        exe = _ps_quote(cmd[0])
        args = " ".join(_ps_quote(a) for a in cmd[1:])
        ps_lines.append(f"& {exe} {args}")
        ps_lines.append("if ($LASTEXITCODE -ne 0) { Write-Host '[mcx-update] 更新出错，请检查上方输出。' -ForegroundColor Red; Read-Host '按 Enter 关闭'; exit $LASTEXITCODE }")
    ps_lines.extend(
        [
            "Write-Host ''",
            "Write-Host '[mcx-update] 更新完成！当前版本：' -ForegroundColor Green",
            "& mcx --version",
            "Read-Host '按 Enter 关闭窗口后可重新运行 mcx'",
        ]
    )
    script = "; ".join(ps_lines)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-Command", script],
            creationflags=create_new_console,
        )
        return True, "已启动独立更新窗口，当前 mcx 将自动退出以释放文件锁并在几秒内完成更新"
    except OSError as exc:
        return False, f"无法启动延迟更新窗口：{exc}"


def perform_update(
    *,
    repo: str = DEFAULT_REPO,
    branch: str = DEFAULT_BRANCH,
    with_multi_codex: bool = False,
    from_tui: bool = True,
) -> UpdateRunResult:
    """按当前安装模式执行 mcx 更新（Windows 非可编辑安装自动启用延迟释放更新防自锁）。"""
    env = detect_install_env()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    # 模式 1：Git 源码可编辑安装 -> 直接 git pull --ff-only，零文件锁冲突
    if env.mode == "git_editable" and env.repo_dir:
        try:
            dirty = subprocess.run(
                ["git", "-C", str(env.repo_dir), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=creationflags,
            )
            if dirty.returncode == 0 and dirty.stdout.strip():
                return UpdateRunResult(
                    ok=False,
                    message="本地源码目录存在未提交修改，为保护你的更改已取消自动 pull",
                    output=dirty.stdout.strip(),
                )
            pull = subprocess.run(
                ["git", "-C", str(env.repo_dir), "pull", "--ff-only", "origin", branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=40,
                creationflags=creationflags,
            )
            out = (pull.stdout + "\n" + pull.stderr).strip()
            if pull.returncode != 0:
                return UpdateRunResult(ok=False, message="git pull 失败，请查看输出", output=out)

            if with_multi_codex:
                uv_bin = shutil.which("uv")
                if uv_bin:
                    mc_res = subprocess.run(
                        [uv_bin, "tool", "install", "--upgrade", "multi-codex"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=60,
                        creationflags=creationflags,
                    )
                    out += "\n" + (mc_res.stdout + "\n" + mc_res.stderr).strip()

            return UpdateRunResult(
                ok=True,
                message="源码已更新至最新，请退出后重新运行 mcx 生效",
                output=out,
                need_restart=True,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return UpdateRunResult(ok=False, message=f"更新异常：{exc}")

    # 模式 2：uv tool / pipx / pip 安装
    cmds = build_package_upgrade_commands(env, repo=repo, branch=branch, with_multi_codex=with_multi_codex)

    # Windows 下正在运行 mcx.exe 会锁住目标入口文件，用延迟子窗口安全替换
    if sys.platform == "win32":
        ok, msg = _spawn_windows_deferred_upgrade(cmds)
        return UpdateRunResult(
            ok=ok,
            message=msg,
            output="\n".join(" ".join(c) for c in cmds),
            need_restart=ok,
            deferred_exit=ok and from_tui,
        )

    # Linux / macOS：POSIX 允许运行中直接替换二进制
    outputs: list[str] = []
    for cmd in cmds:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            outputs.append(f"$ {' '.join(cmd)}\n{(proc.stdout + proc.stderr).strip()}")
            if proc.returncode != 0:
                return UpdateRunResult(
                    ok=False,
                    message=f"更新命令失败（exit {proc.returncode}）",
                    output="\n\n".join(outputs),
                )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return UpdateRunResult(ok=False, message=f"更新异常：{exc}", output="\n\n".join(outputs))

    return UpdateRunResult(
        ok=True,
        message="mcx 已更新至最新版本，请退出后重新运行 mcx 生效",
        output="\n\n".join(outputs),
        need_restart=True,
    )
