"""multi-codex CLI 封装、本地状态汇总、installation_id 隔离检测与跨平台进程管理。"""

from __future__ import annotations

import csv
import ctypes
from ctypes import wintypes
import io
import json
import os
import platform as py_platform
import shlex
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from .providers import (
    ApiProviderConfig,
    ProviderInspection,
    apply_api_provider,
    inspect_account_provider,
    mask_secret,
)

# 仅关闭会锁定 ~/.codex 导致切号失败的用户态 Codex 进程，不误杀系统服务或本工具自身
WINDOWS_TARGET_EXES = {
    "codex.exe": "codex",
    "codex-computer-use-swift.exe": "codex",
    "codex-code-mode-host.exe": "codex",
    "codex-command-runner.exe": "codex",
    "codex-threadripper.exe": "threadripper",
}

WINDOWS_SNAPSHOT_EXES = set(WINDOWS_TARGET_EXES) | {"chatgpt.exe", "node_repl.exe"}


@dataclass
class CommandResult:
    """单次底层 multi-codex 命令执行结果。"""

    command: list[str]
    display_command: str
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def summary_text(self) -> str:
        text = (self.stderr or self.stdout or "").strip()
        if not text:
            return "执行成功" if self.ok else f"退出码 {self.returncode}"
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if self.ok or len(lines) == 1:
            return lines[0][:220]
        # 失败时保留前 3 行，避免像 busy-check 把后面的占用进程列表吞掉
        return " | ".join(lines[:3])[:320]


@dataclass
class ProcessInfo:
    """检测到的正在运行的 Codex 相关进程。"""

    pid: int
    name: str
    category: str  # "desktop" | "codex" | "threadripper"
    detail: str = ""


@dataclass
class AccountInfo:
    """主界面展示的单个账号/API 渠道完整信息。"""

    name: str
    dir: str
    dir_status: str
    is_default: bool
    proxy: str
    shared: bool
    shared_exclude: list[str]
    last_used: Optional[str]
    launcher: str
    credentials_store: Optional[str]
    env_keys: list[str]
    login_type: str
    email: Optional[str]
    plan: Optional[str]
    subscription_until: Optional[str]
    subscription_checked: Optional[str]
    installation_id: Optional[str] = None
    installation_id_error: Optional[str] = None
    installation_id_conflicts: list[str] = field(default_factory=list)
    provider: ProviderInspection = field(default_factory=ProviderInspection)
    permission_denied: bool = False

    @property
    def kind(self) -> str:
        """返回 'api' 或 'chatgpt'。"""
        if self.provider.is_api_profile or self.login_type == "apikey":
            return "api"
        return "chatgpt"

    @property
    def kind_label(self) -> str:
        return "API" if self.kind == "api" else "订阅号"

    @property
    def short_install_id(self) -> str:
        if self.installation_id:
            return self.installation_id[:8]
        if self.permission_denied or self.installation_id_error == "permission_denied":
            return "权限受限"
        return "未生成"


@dataclass
class DoctorCheckItem:
    id: str
    status: str  # "ok" | "warn" | "fail"
    message: str
    hint: Optional[str] = None
    details: list[str] = field(default_factory=list)


@dataclass
class DoctorReport:
    ok: bool
    checks: list[DoctorCheckItem] = field(default_factory=list)
    raw_error: Optional[str] = None


@dataclass
class DashboardSnapshot:
    """整个主界面的状态快照。"""

    platform_name: str
    configured: bool
    root: str
    bin_dir: str
    shared_dir: Optional[str]
    default_account: Optional[str]
    default_migrated: bool
    accounts: list[AccountInfo] = field(default_factory=list)
    duplicates: list[list[str]] = field(default_factory=list)
    id_conflicts: list[list[str]] = field(default_factory=list)
    processes: list[ProcessInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    raw_error: Optional[str] = None

    def get_account(self, name: str) -> Optional[AccountInfo]:
        for acc in self.accounts:
            if acc.name == name:
                return acc
        return None


def is_windows_admin() -> bool:
    """检测当前进程是否运行在 Windows 管理员提权上下文下。"""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def current_platform_label() -> str:
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    return py_platform.system() or "Linux"


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            return bool(is_junction(str(path)))
        except OSError:
            return False
    try:
        st = os.lstat(str(path))
        return getattr(st, "st_reparse_tag", 0) == 0xA0000003
    except OSError:
        return False


def _format_display_cmd(args: Sequence[str], redact_values: Sequence[str] = ()) -> str:
    rendered: list[str] = []
    secrets = [s for s in redact_values if s]
    for token in args:
        display = token
        for secret in secrets:
            if secret in display:
                display = display.replace(secret, mask_secret(secret))
        if any(ch in display for ch in (" ", "\t", '"', "'")):
            display = shlex.quote(display)
        rendered.append(display)
    return " ".join(rendered)


def _read_installation_id(account_dir: str) -> tuple[Optional[str], Optional[str]]:
    """安全只读读取账号目录的 installation_id。"""
    dir_path = Path(account_dir)
    id_path = dir_path / "installation_id"
    try:
        if not id_path.exists():
            # 区分“父目录/目录无权限”与“文件确实未生成”
            try:
                _ = dir_path.is_dir()
            except PermissionError:
                return None, "permission_denied"
            return None, "missing"
        value = id_path.read_text(encoding="utf-8", errors="replace").strip()
        return (value if value else None), (None if value else "missing")
    except PermissionError:
        return None, "permission_denied"
    except OSError as exc:
        return None, str(exc)


def _check_dir_permission_denied(account_dir: str, dir_status: str) -> bool:
    """只检测账号目录本身是否被拒绝访问（避免父目录权限问题误伤本身可读的账号目录）。"""
    path = Path(account_dir)
    try:
        os.listdir(str(path))
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _is_path_permission_denied(path_str: str) -> bool:
    try:
        os.listdir(path_str)
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def detect_codex_processes() -> list[ProcessInfo]:
    """跨平台检测当前正在运行的 Codex / codex-threadripper 进程。"""
    if sys.platform == "win32":
        return _detect_windows_processes()
    return _detect_posix_processes()


def _classify_windows_processes(
    entries: Sequence[tuple[int, int, str, str]],
    *,
    self_pid: int,
) -> list[ProcessInfo]:
    """根据 (pid, ppid, exe_name, exe_path) 精准识别 Codex 桌面端根进程及独立 Codex/监听进程。

    - 仅匹配路径包含 `openai.codex` 的 ChatGPT.exe，绝不误杀其他应用；
    - 把桌面端主进程下的渲染/子进程折叠到顶层根进程，避免弹窗刷屏且保证 `/T` 杀树彻底防止复活。
    """
    by_pid: dict[int, tuple[int, int, str, str]] = {}
    for row in entries:
        pid = row[0]
        if pid != self_pid:
            by_pid[pid] = row

    desktop_pids: set[int] = {
        pid
        for pid, _, name, path in by_pid.values()
        if name.lower() == "chatgpt.exe" and "openai.codex" in path.lower()
    }
    desktop_roots: set[int] = {
        pid for pid in desktop_pids if by_pid[pid][1] not in desktop_pids
    }

    def _find_desktop_root(pid: int) -> Optional[int]:
        cur = pid
        visited: set[int] = set()
        while cur in by_pid and cur not in visited:
            if cur in desktop_roots:
                return cur
            visited.add(cur)
            cur = by_pid[cur][1]
        return None

    # 统计每个桌面端根进程旗下的受管子进程数
    child_counts: dict[int, int] = {root: 0 for root in desktop_roots}
    standalone: list[ProcessInfo] = []

    for pid, ppid, name, path in by_pid.values():
        nl = name.lower()
        root = _find_desktop_root(pid)
        if root is not None:
            if pid != root:
                child_counts[root] = child_counts.get(root, 0) + 1
            continue

        if nl == "chatgpt.exe":
            # 非 OpenAI.Codex 目录下的 ChatGPT.exe 不触碰
            continue
        if nl == "node_repl.exe":
            if "openai.codex" in path.lower():
                standalone.append(ProcessInfo(pid=pid, name=name, category="codex", detail="Codex node_repl"))
            continue

        category = WINDOWS_TARGET_EXES.get(nl)
        if category:
            standalone.append(ProcessInfo(pid=pid, name=name, category=category))

    results: list[ProcessInfo] = []
    for root in sorted(desktop_roots):
        _, _, name, _ = by_pid[root]
        sub_n = child_counts.get(root, 0)
        detail = f"Codex 桌面端主进程（含 {sub_n} 个子进程）" if sub_n > 0 else "Codex 桌面端主进程"
        results.append(ProcessInfo(pid=root, name=name, category="desktop", detail=detail))

    results.extend(standalone)
    order = {"desktop": 0, "codex": 1, "threadripper": 2}
    results.sort(key=lambda item: (order.get(item.category, 9), item.name.lower(), item.pid))
    return results


def _enumerate_windows_processes() -> Optional[list[tuple[int, int, str, str]]]:
    """用 Win32 Toolhelp32 快照 + QueryFullProcessImageNameW 快速枚举候选进程（约 15ms，零子进程）。"""
    if sys.platform != "win32":
        return None

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            rows: list[tuple[int, int, str, str]] = []
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile
                if name.lower() in WINDOWS_SNAPSHOT_EXES:
                    exe_path = ""
                    h_proc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                    if h_proc:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            sz = wintypes.DWORD(1024)
                            if k32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(sz)):
                                exe_path = buf.value
                        finally:
                            k32.CloseHandle(h_proc)
                    rows.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), name, exe_path))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return rows
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return None


def _detect_windows_processes() -> list[ProcessInfo]:
    rows = _enumerate_windows_processes()
    if rows is not None:
        return _classify_windows_processes(rows, self_pid=os.getpid())

    # 兜底回退到 tasklist
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq codex*"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return _parse_windows_tasklist(proc.stdout, self_pid=os.getpid())


def _parse_windows_tasklist(csv_text: str, *, self_pid: int) -> list[ProcessInfo]:
    results: list[ProcessInfo] = []
    reader = csv.reader(io.StringIO(csv_text))
    for row in reader:
        if len(row) < 2:
            continue
        image_name = row[0].strip()
        pid_raw = row[1].strip()
        if not pid_raw.isdigit():
            continue
        pid = int(pid_raw)
        if pid == self_pid:
            continue
        category = WINDOWS_TARGET_EXES.get(image_name.lower())
        if category:
            results.append(ProcessInfo(pid=pid, name=image_name, category=category))
    results.sort(key=lambda item: (item.category, item.name.lower(), item.pid))
    return results


def _detect_posix_processes() -> list[ProcessInfo]:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid=,comm=,args="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return _parse_posix_ps(proc.stdout, self_pid=os.getpid())


def _parse_posix_ps(ps_text: str, *, self_pid: int) -> list[ProcessInfo]:
    results: list[ProcessInfo] = []
    for line in ps_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid == self_pid:
            continue
        comm = os.path.basename(parts[1]).lower()
        args = parts[2] if len(parts) > 2 else parts[1]
        args_low = args.lower()
        if "multi-codex" in args_low or "multi_codex" in args_low or comm in ("mcx", "multi-codex"):
            continue
        if comm == "codex-threadripper" or "codex-threadripper" in args_low:
            results.append(ProcessInfo(pid=pid, name=comm, category="threadripper", detail=args[:120]))
        elif comm == "codex" or "/@openai/codex/" in args_low or "\\@openai\\codex\\" in args_low:
            results.append(ProcessInfo(pid=pid, name=comm, category="codex", detail=args[:120]))
    results.sort(key=lambda item: (item.category, item.name, item.pid))
    return results


def stop_codex_processes(processes: Sequence[ProcessInfo]) -> tuple[list[int], list[str]]:
    """逐个结束指定 PID 的 Codex 进程（先杀桌面端父进程树防复活，再补扫残留），返回 (已结束 PID, 错误)。"""
    stopped: list[int] = []
    errors: list[str] = []
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        order = {"desktop": 0, "threadripper": 1, "codex": 2}
        ordered = sorted(processes, key=lambda p: order.get(p.category, 9))

        def _kill_batch(batch: Sequence[ProcessInfo]) -> None:
            for proc in batch:
                if proc.pid in stopped:
                    continue
                try:
                    res = subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=6,
                        creationflags=creationflags,
                    )
                    if res.returncode == 0 or res.returncode == 128:
                        # 128 表示目标已被父进程树一并结束
                        stopped.append(proc.pid)
                    else:
                        msg = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
                        errors.append(f"{proc.name} (PID {proc.pid}): {msg}")
                except (OSError, subprocess.TimeoutExpired) as exc:
                    errors.append(f"{proc.name} (PID {proc.pid}): {exc}")

        _kill_batch(ordered)

        # 等待桌面端进程树完全回收；若有漏网子进程再补杀一轮，防止 busy-check 撞上残留
        deadline = time.monotonic() + 2.5
        retried_stragglers = False
        while time.monotonic() < deadline:
            remaining = detect_codex_processes()
            if not remaining:
                break
            if not retried_stragglers:
                retried_stragglers = True
                _kill_batch(remaining)
            time.sleep(0.15)
        return stopped, errors

    # POSIX: 先 SIGTERM，短暂等待后按需 SIGKILL
    pending: list[ProcessInfo] = []
    for proc in processes:
        try:
            os.kill(proc.pid, signal.SIGTERM)
            pending.append(proc)
        except ProcessLookupError:
            stopped.append(proc.pid)
        except OSError as exc:
            errors.append(f"{proc.name} (PID {proc.pid}): {exc}")

    if pending:
        deadline = time.monotonic() + 1.5
        still_alive = list(pending)
        while still_alive and time.monotonic() < deadline:
            next_alive: list[ProcessInfo] = []
            for proc in still_alive:
                try:
                    os.kill(proc.pid, 0)
                    next_alive.append(proc)
                except ProcessLookupError:
                    stopped.append(proc.pid)
                except OSError:
                    next_alive.append(proc)
            still_alive = next_alive
            if still_alive:
                time.sleep(0.1)

        for proc in still_alive:
            try:
                os.kill(proc.pid, signal.SIGKILL)
                stopped.append(proc.pid)
            except ProcessLookupError:
                stopped.append(proc.pid)
            except OSError as exc:
                errors.append(f"{proc.name} (PID {proc.pid}): {exc}")

    return stopped, errors


class MultiCodexBackend:
    """multi-codex CLI 与本地隔离目录的统一后端服务。"""

    def __init__(
        self,
        cli_path: Optional[str] = None,
        *,
        home_dir: Optional[Path] = None,
    ) -> None:
        self._cli_path = cli_path or self._find_cli()
        self._home_dir = home_dir or Path.home()

    @property
    def cli_path(self) -> str:
        return self._cli_path

    @staticmethod
    def _find_cli() -> str:
        found = shutil.which("multi-codex")
        if found:
            return found
        suffix = ".exe" if sys.platform == "win32" else ""
        candidate = Path.home() / ".local" / "bin" / f"multi-codex{suffix}"
        if candidate.is_file():
            return str(candidate)
        return "multi-codex"

    def run_cli(
        self,
        args: Sequence[str],
        *,
        timeout: int = 30,
        redact_values: Sequence[str] = (),
    ) -> CommandResult:
        cmd = [self._cli_path, *args]
        display = _format_display_cmd(["multi-codex", *args], redact_values=redact_values)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=creationflags,
            )
            return CommandResult(
                command=cmd,
                display_command=display,
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
            )
        except FileNotFoundError:
            return CommandResult(
                command=cmd,
                display_command=display,
                returncode=127,
                stdout="",
                stderr="未找到 multi-codex 命令，请确认已安装 multi-codex 并加入 PATH",
            )
        except subprocess.TimeoutExpired:
            return CommandResult(
                command=cmd,
                display_command=display,
                returncode=124,
                stdout="",
                stderr=f"命令执行超时（>{timeout}s）",
            )
        except OSError as exc:
            return CommandResult(
                command=cmd,
                display_command=display,
                returncode=1,
                stdout="",
                stderr=str(exc),
            )

    def load_snapshot(self, *, check_processes: bool = True) -> DashboardSnapshot:
        """读取 multi-codex list --json，并融合 installation_id、API 渠道与进程状态。"""
        codex_default = self._home_dir / ".codex"
        default_migrated = _is_link_or_junction(codex_default)

        if check_processes:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_list = pool.submit(self.run_cli, ["list", "--json"], timeout=15)
                fut_proc = pool.submit(detect_codex_processes)
                res = fut_list.result()
                processes = fut_proc.result()
        else:
            res = self.run_cli(["list", "--json"], timeout=15)
            processes = []
        if not res.ok:
            return DashboardSnapshot(
                platform_name=current_platform_label(),
                configured=False,
                root=str(self._home_dir / ".cx"),
                bin_dir=str(self._home_dir / ".local" / "bin"),
                shared_dir=None,
                default_account=None,
                default_migrated=default_migrated,
                processes=processes,
                raw_error=res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}",
            )

        try:
            data = json.loads(res.stdout)
        except ValueError as exc:
            return DashboardSnapshot(
                platform_name=current_platform_label(),
                configured=False,
                root=str(self._home_dir / ".cx"),
                bin_dir=str(self._home_dir / ".local" / "bin"),
                shared_dir=None,
                default_account=None,
                default_migrated=default_migrated,
                processes=processes,
                raw_error=f"无法解析 multi-codex list --json 输出: {exc}",
            )

        default_name = data.get("default_account")
        raw_accounts = data.get("accounts") or []
        duplicates = data.get("duplicates") or []

        accounts: list[AccountInfo] = []
        id_groups: dict[str, list[str]] = {}
        perm_denied_names: list[str] = []

        for item in raw_accounts:
            name = str(item.get("name", ""))
            acc_dir = str(item.get("dir", ""))
            dir_status = str(item.get("dir_status", "ok"))
            env_keys = [str(k) for k in (item.get("env_keys") or [])]
            login = item.get("login") or {}
            sub = login.get("subscription") or {}

            perm_denied = _check_dir_permission_denied(acc_dir, dir_status)
            install_id, id_err = _read_installation_id(acc_dir)
            if id_err == "permission_denied":
                perm_denied = True
            provider = inspect_account_provider(acc_dir, env_keys=env_keys)
            if provider.permission_denied:
                perm_denied = True

            if install_id:
                id_groups.setdefault(install_id, []).append(name)
            if perm_denied:
                perm_denied_names.append(name)

            accounts.append(
                AccountInfo(
                    name=name,
                    dir=acc_dir,
                    dir_status=dir_status,
                    is_default=(name == default_name),
                    proxy=str(item.get("proxy", "inherit")),
                    shared=bool(item.get("shared", False)),
                    shared_exclude=[str(x) for x in (item.get("shared_exclude") or [])],
                    last_used=item.get("last_used"),
                    launcher=str(item.get("launcher", "ok")),
                    credentials_store=item.get("credentials_store"),
                    env_keys=env_keys,
                    login_type=str(login.get("type", "logged-out")),
                    email=login.get("email"),
                    plan=login.get("plan"),
                    subscription_until=sub.get("active_until"),
                    subscription_checked=sub.get("last_checked"),
                    installation_id=install_id,
                    installation_id_error=id_err,
                    provider=provider,
                    permission_denied=perm_denied,
                )
            )

        # 标记 installation_id 冲突
        id_conflicts: list[list[str]] = [names for names in id_groups.values() if len(names) > 1]
        for group in id_conflicts:
            for acc in accounts:
                if acc.name in group:
                    acc.installation_id_conflicts = [other for other in group if other != acc.name]

        # 默认账号排最前，其次按类型（订阅号在前、API 在后）与名称排序
        accounts.sort(key=lambda a: (0 if a.is_default else 1, 0 if a.kind == "chatgpt" else 1, a.name.lower()))

        warnings: list[str] = []
        if is_windows_admin():
            warnings.append(
                "当前处于管理员终端：新建账号目录可能导致普通权限 Codex 桌面端报「无法加载组织设置」，建议改用普通终端运行 mcx"
            )
        root_dir = str(data.get("root", str(self._home_dir / ".cx")))
        root_denied = _is_path_permission_denied(root_dir)
        if perm_denied_names or root_denied:
            parts: list[str] = []
            if root_denied:
                parts.append(f"根目录 {root_dir}")
            if perm_denied_names:
                parts.append(f"账号 {', '.join(perm_denied_names)}")
            warnings.append(
                f"目录权限受限（{' / '.join(parts)}）：请用管理员终端恢复 ~/.cx 目录权限"
            )
        if id_conflicts:
            groups_text = "; ".join(" & ".join(g) for g in id_conflicts)
            warnings.append(f"检测到相同的 installation_id（{groups_text}），隔离已失效，请检查目录或删除重生成")
        if duplicates:
            dup_text = "; ".join(" & ".join(g) for g in duplicates)
            warnings.append(f"多个账号登录了同一 ChatGPT 账号/工作区（{dup_text}），将共用额度")
        if not default_migrated and codex_default.exists() and not default_name:
            warnings.append("~/.codex 尚未迁移为受管链接，按 [m] 打开「账号管理」执行 migrate-default 后即可一键切默认号")

        return DashboardSnapshot(
            platform_name=current_platform_label(),
            configured=bool(data.get("configured", False)),
            root=str(data.get("root", str(self._home_dir / ".cx"))),
            bin_dir=str(data.get("bin_dir", str(self._home_dir / ".local" / "bin"))),
            shared_dir=data.get("shared_dir"),
            default_account=default_name,
            default_migrated=default_migrated,
            accounts=accounts,
            duplicates=duplicates,
            id_conflicts=id_conflicts,
            processes=processes,
            warnings=warnings,
        )

    def use_account(self, name: str, *, skip_process_check: bool = False) -> CommandResult:
        args = ["use", name]
        if skip_process_check:
            args.append("--skip-process-check")
        return self.run_cli(args)

    def add_account(
        self,
        name: str,
        *,
        proxy: Optional[str] = None,
        config_from: Optional[str] = None,
    ) -> CommandResult:
        args = ["add", name]
        if proxy and proxy.strip() and proxy.strip() != "inherit":
            args.extend(["--proxy", proxy.strip()])
        if config_from and config_from.strip():
            args.extend(["--config-from", config_from.strip()])
        return self.run_cli(args)

    def save_api_provider(
        self,
        cfg: ApiProviderConfig,
        *,
        is_edit: bool,
        original_name: Optional[str] = None,
        existing_dir: Optional[str] = None,
        source_account_dir: Optional[str] = None,
    ) -> tuple[bool, list[CommandResult], str]:
        """创建或编辑一个隔离的 API 渠道（支持编辑时直接改名，结合 multi-codex 账号目录与 config.toml/auth.json）。"""
        history: list[CommandResult] = []
        account_name = cfg.account_name.strip()

        if not is_edit:
            res = self.add_account(account_name, proxy=cfg.proxy or "inherit")
            history.append(res)
            if not res.ok:
                return False, history, f"创建账号失败：{res.summary_text}"
            path_res = self.run_cli(["path", account_name])
            history.append(path_res)
            if not path_res.ok or not path_res.stdout.strip():
                return False, history, f"获取账号目录失败：{path_res.summary_text}"
            target_dir = path_res.stdout.strip().splitlines()[-1].strip()
        else:
            old_name = (original_name or account_name).strip()
            renamed = False
            if old_name != account_name:
                if old_name.casefold() == account_name.casefold():
                    return False, history, "multi-codex 不支持仅修改名称大小写，请使用不同的名称"
                ren_res = self.rename_account(old_name, account_name)
                history.append(ren_res)
                if not ren_res.ok:
                    return False, history, f"渠道改名失败：{ren_res.summary_text}"
                renamed = True

            if existing_dir:
                target_dir = existing_dir
            else:
                path_res = self.run_cli(["path", account_name])
                history.append(path_res)
                if not path_res.ok or not path_res.stdout.strip():
                    return False, history, f"获取账号目录失败：{path_res.summary_text}"
                target_dir = path_res.stdout.strip().splitlines()[-1].strip()

            if cfg.proxy and cfg.proxy.strip():
                proxy_res = self.set_proxy(account_name, cfg.proxy.strip())
                history.append(proxy_res)
                if not proxy_res.ok:
                    return False, history, f"更新代理失败：{proxy_res.summary_text}"

            if renamed and not cfg.display_name.strip():
                cfg.display_name = account_name

        # 若为 env_key 模式且用户输入了新的 API Key，通过 multi-codex env 写入该账号隔离环境
        if cfg.auth_mode == "env_key" and cfg.api_key.strip():
            env_name = cfg.env_key_name.strip() or "OPENAI_API_KEY"
            env_res = self.run_cli(
                ["env", account_name, f"{env_name}={cfg.api_key.strip()}"],
                redact_values=[cfg.api_key.strip()],
            )
            history.append(env_res)
            if not env_res.ok:
                return False, history, f"写入环境变量失败：{env_res.summary_text}"

        src_cfg = Path(source_account_dir) / "config.toml" if (not is_edit and source_account_dir) else None
        try:
            apply_api_provider(target_dir, cfg, source_config_path=src_cfg)
        except PermissionError:
            return False, history, f"目录权限不足，无法写入 {target_dir}（请先修复目录权限）"
        except Exception as exc:
            return False, history, f"写入 API 配置失败：{exc}"

        action_label = "更新" if is_edit else "导入"
        return True, history, f"已{action_label} API 渠道 {account_name}"

    def set_proxy(self, name: str, proxy: str) -> CommandResult:
        return self.run_cli(["proxy", name, proxy.strip()])

    def rename_account(self, old_name: str, new_name: str) -> CommandResult:
        return self.run_cli(["rename", old_name, new_name.strip()])

    def remove_account(self, name: str) -> CommandResult:
        return self.run_cli(["remove", name])

    def migrate_default(self, name: Optional[str] = None) -> CommandResult:
        args = ["migrate-default"]
        if name and name.strip():
            args.append(name.strip())
        return self.run_cli(args)

    def restore_account(self, name: str) -> CommandResult:
        return self.run_cli(["restore", name])

    def run_netcheck(
        self,
        name: str,
        level: Optional[str] = None,
        *,
        country: Optional[str] = None,
        clash: Optional[str] = None,
    ) -> CommandResult:
        args = ["netcheck", name]
        if level:
            args.append(level)
        if country and level == "strict":
            args.extend(["--country", country.strip().upper()])
        if clash in ("on", "off"):
            args.extend(["--clash", clash])
        return self.run_cli(args, timeout=25)

    def get_usage_text(self, name: Optional[str] = None, *, live: bool = False, timeout: int = 35) -> CommandResult:
        args = ["usage"]
        if name:
            args.append(name)
        if live:
            args.append("--live")
        return self.run_cli(args, timeout=timeout)

    def run_doctor(self) -> DoctorReport:
        res = self.run_cli(["doctor", "--json"], timeout=20)
        if not res.stdout.strip():
            return DoctorReport(
                ok=False,
                raw_error=res.stderr.strip() or f"multi-codex doctor 退出码 {res.returncode}",
            )
        try:
            payload = json.loads(res.stdout)
        except ValueError:
            return DoctorReport(
                ok=res.ok,
                raw_error=(res.stderr or res.stdout).strip(),
            )
        checks = [
            DoctorCheckItem(
                id=str(c.get("id", "")),
                status=str(c.get("status", "warn")),
                message=str(c.get("message", "")),
                hint=c.get("hint"),
                details=[str(d) for d in (c.get("details") or [])],
            )
            for c in (payload.get("checks") or [])
        ]
        return DoctorReport(ok=bool(payload.get("ok", False)), checks=checks)

    def interactive_login_command(self, name: str) -> list[str]:
        return [self._cli_path, "login", name]

    def interactive_run_command(self, name: str) -> list[str]:
        return [self._cli_path, "run", name]

    @staticmethod
    def open_directory(path: str) -> tuple[bool, str]:
        target = Path(path)
        if not target.exists():
            return False, f"目录不存在：{path}"
        try:
            if sys.platform == "win32":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return True, f"已打开目录：{path}"
        except OSError as exc:
            return False, f"打开目录失败：{exc}"
