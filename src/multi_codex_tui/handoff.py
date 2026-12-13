"""无关联任务接力（Handoff）模块：离线解析 rollout-*.jsonl、剥离账号/加密元数据、采集 Git 现场并复制剪贴板。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

# 用于在导出纯文本中兜底清洗误出现的敏感串（如 sk- 密钥或 Bearer Token）
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9._-]{16,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}\b"),
)


@dataclass
class SessionSummary:
    """单个本地 Codex 会话的脱敏列表项（不含 session_id / account_id 等敏感标识）。"""

    file_path: Path
    title: str
    cwd: Optional[str]
    updated_at: float
    updated_label: str
    message_count: int
    has_compaction: bool = False


@dataclass
class HandoffMessage:
    """剥离全部元数据后的纯文本对话轮次。"""

    role: str  # "user" | "assistant"
    text: str


@dataclass
class GitSnapshot:
    """任务所在本地项目目录的 Git 现场摘要。"""

    available: bool
    branch: str = ""
    status_short: str = ""
    diff_stat: str = ""
    recent_commits: str = ""
    note: str = ""


@dataclass
class HandoffDocument:
    """生成的无关联任务接力文档。"""

    source_account: str
    title: str
    cwd: Optional[str]
    message_count: int
    dropped_encrypted_blocks: int
    had_compaction: bool
    git: GitSnapshot
    prompt_markdown: str


def _scrub_secrets(text: str) -> str:
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED_SECRET]", cleaned)
    return cleaned


def _extract_message_text(payload: dict) -> str:
    """从 response_item:message 的 payload 中仅提取纯文本（忽略非文本和元数据）。"""
    content = payload.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        ctype = item.get("type")
        if ctype in ("input_text", "output_text", "text"):
            val = item.get("text")
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
    return "\n".join(parts).strip()


def _is_framework_noise(text: str) -> bool:
    """过滤 Codex 客户端注入的上下文包装块，只保留用户真实诉求。"""
    stripped = text.strip()
    if not stripped:
        return True
    noise_prefixes = (
        "<environment_context>",
        "<INSTRUCTIONS>",
        "<permissions instructions>",
        "<collaboration_mode>",
        "# AGENTS.md instructions",
    )
    return any(stripped.startswith(prefix) for prefix in noise_prefixes)


def _truncate_block(text: str, max_chars: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    head = cleaned[: int(max_chars * 0.72)].rstrip()
    tail = cleaned[-int(max_chars * 0.22) :].lstrip()
    return f"{head}\n…（中间省略 {len(cleaned) - len(head) - len(tail)} 字符）…\n{tail}"


def _format_mtime(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError, OverflowError):
        return "-"


def _scan_single_rollout(path: Path) -> Optional[SessionSummary]:
    """轻量读取单条 rollout-*.jsonl，仅抽取标题、cwd 和消息数（丢弃所有账号/session 元数据）。"""
    cwd: Optional[str] = None
    first_user: Optional[str] = None
    msg_count = 0
    has_compaction = False
    try:
        mtime = path.stat().st_mtime
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw_line in handle:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    obj = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                etype = obj.get("type")
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                if etype == "session_meta" and cwd is None:
                    raw_cwd = payload.get("cwd")
                    if isinstance(raw_cwd, str) and raw_cwd.strip():
                        cwd = raw_cwd.strip()
                elif etype == "response_item":
                    ptype = payload.get("type")
                    if ptype == "compaction":
                        has_compaction = True
                    elif ptype == "message":
                        role = payload.get("role")
                        if role in ("user", "assistant"):
                            text = _extract_message_text(payload)
                            if text and not _is_framework_noise(text):
                                msg_count += 1
                                if role == "user" and first_user is None:
                                    first_user = text
    except (OSError, PermissionError):
        return None

    if msg_count == 0 and first_user is None:
        return None

    title_raw = (first_user or path.stem).splitlines()[0].strip()
    title = (title_raw[:64] + "…") if len(title_raw) > 64 else title_raw
    return SessionSummary(
        file_path=path,
        title=title or "(未命名会话)",
        cwd=cwd,
        updated_at=mtime,
        updated_label=_format_mtime(mtime),
        message_count=msg_count,
        has_compaction=has_compaction,
    )


def list_account_sessions(account_dir: str | Path, *, limit: int = 30) -> list[SessionSummary]:
    """扫描账号目录 sessions/ 下的本地会话，按最近更新时间倒序返回。"""
    sessions_root = Path(account_dir) / "sessions"
    try:
        if not sessions_root.is_dir():
            return []
        candidates = sorted(
            sessions_root.rglob("*.jsonl"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
    except (OSError, PermissionError):
        return []

    results: list[SessionSummary] = []
    for file_path in candidates:
        if len(results) >= limit:
            break
        item = _scan_single_rollout(file_path)
        if item is not None:
            results.append(item)
    return results


def _run_git(cwd: Path, args: list[str], *, timeout: int = 5) -> Optional[str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None


def collect_git_snapshot(cwd: Optional[str]) -> GitSnapshot:
    """只读采集目标工作目录的 Git 分支、变更文件与 diff 统计。"""
    if not cwd:
        return GitSnapshot(available=False, note="该会话未记录工作目录")
    path = Path(cwd)
    if not path.is_dir():
        return GitSnapshot(available=False, note=f"目录不存在：{cwd}")
    if shutil.which("git") is None:
        return GitSnapshot(available=False, note="未找到 git 命令")
    inside = _run_git(path, ["rev-parse", "--is-inside-work-tree"])
    if inside != "true":
        return GitSnapshot(available=False, note="当前目录不是 Git 仓库")

    branch = _run_git(path, ["rev-parse", "--abbrev-ref", "HEAD"]) or ""
    status_short = _run_git(path, ["status", "--short"]) or ""
    diff_stat = _run_git(path, ["diff", "--stat"]) or ""
    staged_stat = _run_git(path, ["diff", "--cached", "--stat"]) or ""
    combined_diff = "\n".join(p for p in (diff_stat, f"[staged]\n{staged_stat}" if staged_stat else "") if p).strip()
    recent = _run_git(path, ["log", "-n", "3", "--oneline"]) or ""
    return GitSnapshot(
        available=True,
        branch=branch,
        status_short=status_short,
        diff_stat=combined_diff,
        recent_commits=recent,
    )


def build_handoff_document(
    session_file: str | Path,
    *,
    source_account: str,
    max_messages: int = 12,
    include_git: bool = True,
    max_msg_chars: int = 1400,
) -> HandoffDocument:
    """从旧账号 rollout-*.jsonl 离线生成 0 身份关联、0 加密块的干净接力 Markdown Prompt。"""
    path = Path(session_file)
    cwd: Optional[str] = None
    messages: list[HandoffMessage] = []
    dropped_encrypted = 0
    had_compaction = False
    last_task_complete_msg: Optional[str] = None

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue

            etype = obj.get("type")
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                continue

            # 仅提取本地工作目录，彻底丢弃 creator_user_id / creator_account_id / session_id
            if etype == "session_meta" and cwd is None:
                raw_cwd = payload.get("cwd")
                if isinstance(raw_cwd, str) and raw_cwd.strip():
                    cwd = raw_cwd.strip()
                continue

            if etype == "response_item":
                ptype = payload.get("type")
                if ptype == "compaction":
                    had_compaction = True
                    dropped_encrypted += 1
                    continue
                if ptype == "reasoning":
                    if payload.get("encrypted_content"):
                        dropped_encrypted += 1
                    continue
                if ptype == "message":
                    role = payload.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    text = _extract_message_text(payload)
                    if not text or _is_framework_noise(text):
                        continue
                    messages.append(HandoffMessage(role=role, text=_scrub_secrets(text)))
            elif etype == "event_msg" and payload.get("type") == "task_complete":
                last_msg = payload.get("last_agent_message")
                if isinstance(last_msg, str) and last_msg.strip():
                    last_task_complete_msg = _scrub_secrets(last_msg.strip())

    # 如果末尾助手总结未出现在 response_item:message 中，补上一条
    if last_task_complete_msg and (
        not messages or messages[-1].role != "assistant" or last_task_complete_msg[:80] not in messages[-1].text
    ):
        messages.append(HandoffMessage(role="assistant", text=last_task_complete_msg))

    # 保留首条用户目标 + 最近 N 条关键对话
    selected: list[HandoffMessage]
    if len(messages) <= max_messages:
        selected = messages
    else:
        first_user_idx = next((i for i, m in enumerate(messages) if m.role == "user"), None)
        tail = messages[-(max_messages - 1) :] if first_user_idx is not None else messages[-max_messages:]
        if first_user_idx is not None and messages[first_user_idx] not in tail:
            selected = [messages[first_user_idx], *tail]
        else:
            selected = messages[-max_messages:]

    first_user_msg = next((m.text for m in messages if m.role == "user"), "")
    title_raw = (first_user_msg or path.stem).splitlines()[0].strip()
    title = (title_raw[:72] + "…") if len(title_raw) > 72 else (title_raw or "未命名任务")

    git = collect_git_snapshot(cwd) if include_git else GitSnapshot(available=False, note="已跳过 Git 现场采集")

    lines: list[str] = [
        "# 任务接力上下文（无关联干净交接）",
        "",
        "请基于以下已整理的任务背景与当前本地代码现场继续推进，无需向我重复背景，先核对工作区最新文件再继续下一步。",
        "",
        "## 1. 工作区与代码现场",
        f"- **工作目录**: `{cwd or '（未记录）'}`",
    ]
    if git.available:
        lines.append(f"- **Git 分支**: `{git.branch}`")
        if git.recent_commits:
            lines.extend(["", "### 最近提交", "```text", git.recent_commits, "```"])
        if git.status_short:
            lines.extend(["", "### 当前未提交变更 (`git status --short`)", "```text", git.status_short, "```"])
        else:
            lines.append("- **工作区状态**: 当前无未提交文件改动")
        if git.diff_stat:
            lines.extend(["", "### 变更统计 (`git diff --stat`)", "```text", git.diff_stat, "```"])
    elif git.note:
        lines.append(f"- **Git 状态**: {git.note}")

    lines.extend(["", "## 2. 近期核心对话脉络"])
    if had_compaction:
        lines.append("> 注：原会话曾触发过上下文压缩，已主动丢弃所有加密压缩块，下方为最新明文轮次，请以本地实际代码为准。")
        lines.append("")

    for idx, msg in enumerate(selected, start=1):
        who = "用户" if msg.role == "user" else "助手结论"
        body = _truncate_block(msg.text, max_msg_chars)
        lines.append(f"### [{idx}] {who}")
        lines.append(body)
        lines.append("")

    lines.extend(
        [
            "## 3. 接下来的要求",
            "请先快速检查上述变更文件与当前代码状态，然后紧接着最后一个未完成的步骤继续推进。",
        ]
    )

    markdown = "\n".join(lines).strip() + "\n"
    return HandoffDocument(
        source_account=source_account,
        title=title,
        cwd=cwd,
        message_count=len(messages),
        dropped_encrypted_blocks=dropped_encrypted,
        had_compaction=had_compaction,
        git=git,
        prompt_markdown=markdown,
    )


def copy_to_clipboard(text: str) -> tuple[bool, str]:
    """跨平台将 UTF-8 文本写入系统剪贴板（支持 Windows / macOS / Linux）。"""
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # 用 PowerShell Set-Clipboard 完整保留中文 UTF-8（clip.exe 在部分控制台代码页下可能乱码）
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                    "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); "
                    "$text = [Console]::In.ReadToEnd(); Set-Clipboard -Value $text",
                ],
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=creationflags,
            )
            if proc.returncode == 0:
                return True, "已复制到 Windows 剪贴板"
        except (OSError, subprocess.TimeoutExpired):
            pass
        # 兜底 clip.exe（UTF-16LE）
        try:
            proc = subprocess.run(
                ["clip.exe"],
                input=text.encode("utf-16-le"),
                capture_output=True,
                timeout=5,
                creationflags=creationflags,
            )
            if proc.returncode == 0:
                return True, "已复制到 Windows 剪贴板"
            return False, f"clip.exe 失败 (exit {proc.returncode})"
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"剪贴板写入失败：{exc}"

    if sys.platform == "darwin":
        candidates = [["pbcopy"]]
    else:
        candidates = [
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ]

    for cmd in candidates:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            proc = subprocess.run(
                cmd,
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=5,
            )
            if proc.returncode == 0:
                return True, f"已通过 {cmd[0]} 复制到剪贴板"
        except (OSError, subprocess.TimeoutExpired):
            continue

    return False, "未找到可用的剪贴板工具（Linux 可安装 wl-clipboard 或 xclip），已提供保存文件选项"


def save_handoff_file(doc: HandoffDocument, target_dir: Optional[str | Path] = None) -> tuple[bool, str]:
    """将无关联接力文档写入指定目录（默认任务 cwd）的 .codex-handoff.md。"""
    base = Path(target_dir) if target_dir else (Path(doc.cwd) if doc.cwd else Path.cwd())
    if not base.is_dir():
        return False, f"目标目录不存在：{base}"
    out = base / ".codex-handoff.md"
    try:
        out.write_text(doc.prompt_markdown, encoding="utf-8", newline="\n")
        return True, f"已保存到 {out}"
    except OSError as exc:
        return False, f"保存失败：{exc}"
