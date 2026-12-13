"""mcx 交互弹窗集合（导入/编辑 API、任务接力、桌面端启动、新建订阅号、代理、ID对比、配置预览、体检与账号管理）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Collapsible,
    DataTable,
    Input,
    Label,
    RichLog,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
    TextArea,
)

from .backend import AccountInfo, DoctorReport, MultiCodexBackend, ProcessInfo
from .desktop import DesktopAppInfo
from .handoff import (
    HandoffDocument,
    SessionSummary,
    build_handoff_document,
    copy_to_clipboard,
    list_account_sessions,
    save_handoff_file,
)
from .providers import (
    APPROVAL_POLICY_OPTIONS,
    APPROVALS_REVIEWER_OPTIONS,
    AUTH_MODE_OPTIONS,
    NETWORK_ACCESS_OPTIONS,
    REASONING_EFFORTS,
    SANDBOX_MODE_OPTIONS,
    SERVICE_TIER_OPTIONS,
    VERBOSITY_OPTIONS,
    WEB_SEARCH_OPTIONS,
    WINDOWS_SANDBOX_OPTIONS,
    WIRE_API_OPTIONS,
    ApiProviderConfig,
    ProbeResult,
    build_editable_toml_text,
    parse_pasted_config,
    probe_provider,
    read_redacted_files,
    read_stored_api_key,
    render_merged_toml,
    suggest_unique_account_name,
    validate_account_name,
    validate_toml_text,
)
from .updater import (
    DEFAULT_REPO,
    UpdateCheckResult,
    UpdateRunResult,
    check_for_updates,
    perform_update,
)

SENTINEL_NONE = "__none__"


@dataclass
class ApiModalResult:
    config: ApiProviderConfig
    original_name: Optional[str] = None
    switch_after_save: bool = False


@dataclass
class NewAccountResult:
    name: str
    proxy: str
    config_from: Optional[str]
    switch_after_create: bool = False


@dataclass
class ManageActionResult:
    action: str  # "rename" | "migrate" | "remove" | "restore" | "netcheck"
    payload: dict[str, Any]


@dataclass
class DesktopLaunchChoice:
    mode: str  # "standard" | "isolated"
    account_name: str


@dataclass
class HandoffModalResult:
    copied: bool
    message: str
    switch_target: Optional[str] = None
    launch_desktop_mode: Optional[str] = None  # None | "isolated" | "standard"


class ToolboxModal(ModalScreen[Optional[str]]):
    """收纳全部进阶运维功能的两列工具箱面板（按 o 或点击「工具箱」打开）。"""

    BINDINGS = [("escape", "cancel", "关闭")]

    def __init__(self, selected: Optional[AccountInfo]) -> None:
        super().__init__()
        self._selected = selected

    def compose(self) -> ComposeResult:
        sel = self._selected
        title = f"◆ 运维工具箱 · 当前选中: {sel.name}" if sel else "◆ 运维工具箱"
        with Vertical(classes="modal-card compact"):
            yield Label(title, classes="modal-title")
            yield Static("点击任意项立即执行（括号内为键盘直达快捷键）", classes="modal-subtitle")
            with VerticalScroll(classes="modal-scroll"):
                yield Label("当前账号操作", classes="toolbox-section")
                with Vertical(classes="toolbox-grid"):
                    yield Button("编辑配置 / API  (e)", id="tb-edit_api")
                    yield Button("设置网络代理  (p)", id="tb-proxy")
                    yield Button("脱敏查看配置  (v)", id="tb-config")
                    yield Button("启动隔离 CLI  (c)", id="tb-run_cli")
                    yield Button("终端登录账号  (l)", id="tb-login")
                    yield Button("查看额度用量  (u)", id="tb-usage")
                    yield Button("账号管理 (改名/移除)  (m)", id="tb-manage")
                    yield Button("打开当前账号目录", id="tb-open_dir")

                yield Label("防关联与全局运维", classes="toolbox-section")
                with Vertical(classes="toolbox-grid"):
                    yield Button("ID 隔离全表对比  (x)", id="tb-ids")
                    yield Button("环境体检 Doctor  (d)", id="tb-doctor")
                    yield Button("检测 / 关闭进程  (k)", id="tb-kill", variant="error")
                    yield Button("查看完整命令日志  (L)", id="tb-logs")
                    yield Button("检查并更新 MCX", id="tb-update", variant="primary")
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="tb-cancel")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_press(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "tb-cancel":
            self.dismiss(None)
        elif bid.startswith("tb-"):
            self.dismiss(bid[3:])


class LogViewerModal(ModalScreen[None]):
    """查看本次会话的完整命令回显与活动日志。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, entries: Sequence[str]) -> None:
        super().__init__()
        self._entries = list(entries)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card wide"):
            yield Label(f"完整命令回显与活动日志（共 {len(self._entries)} 条）", classes="modal-title")
            yield RichLog(id="full-log-view", highlight=True, markup=True, wrap=True)
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="log-close", variant="primary")

    def on_mount(self) -> None:
        log_widget = self.query_one("#full-log-view", RichLog)
        if not self._entries:
            log_widget.write("[dim]暂无活动日志[/]")
        else:
            for item in self._entries:
                log_widget.write(item)

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#log-close")
    def on_close(self) -> None:
        self.dismiss(None)


class UpdateModal(ModalScreen[Optional[UpdateRunResult]]):
    """UI 内一键检查并更新 MCX（支持 Git 可编辑安装与 uv tool / pipx / pip 安装）。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, cached_check: Optional[UpdateCheckResult] = None) -> None:
        super().__init__()
        self._check = cached_check
        self._last_run: Optional[UpdateRunResult] = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card compact"):
            yield Label(f"检查与更新 MCX（{DEFAULT_REPO}）", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static("正在连接 GitHub 检查最新版本...", id="upd-status")
                with Horizontal(classes="inline-switch-row"):
                    yield Switch(value=False, id="sw-upd-mc")
                    yield Label("同时升级底层 multi-codex")
                yield Static("", id="upd-output", classes="code-preview", markup=False)
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="upd-close")
                yield Button("重新检查", id="upd-recheck")
                yield Button("立即更新", id="upd-run", variant="success")

    def on_mount(self) -> None:
        if self._check is not None:
            self._render_check(self._check)
        else:
            self._run_check_worker()

    @work(thread=True, exclusive=True, group="upd-check")
    def _run_check_worker(self) -> None:
        res = check_for_updates(timeout=6.0)
        self.app.call_from_thread(self._render_check, res)

    def _render_check(self, res: UpdateCheckResult) -> None:
        if not self.is_mounted:
            return
        self._check = res
        box = self.query_one("#upd-status", Static)
        env_desc = res.install_env.description if res.install_env else "自动识别"
        lines = [
            f"当前版本：[bold]v{res.current_version}[/]" + (f" ({res.local_commit})" if res.local_commit else ""),
            f"安装方式：[dim]{env_desc}[/]",
        ]
        if res.ok:
            rem_ver = f"v{res.remote_version}" if res.remote_version else "未知"
            if res.remote_commit:
                rem_ver += f" ({res.remote_commit})"
            lines.append(f"远端最新：[bold #58a6ff]{rem_ver}[/]")
            if res.remote_commit_message:
                lines.append(f"最新提交：[dim]{res.remote_commit_message}[/]")
            color = "#3fb950" if res.has_update else "#8b949e"
            lines.append(f"\n[{color}]{res.reason}[/]")
        else:
            lines.append(f"\n[#f85149]{res.error}[/]")
        box.update("\n".join(lines))

    @work(thread=True, exclusive=True, group="upd-run")
    def _run_update_worker(self, with_mc: bool) -> None:
        res = perform_update(with_multi_codex=with_mc, from_tui=True)
        self.app.call_from_thread(self._render_update_result, res)

    def _render_update_result(self, res: UpdateRunResult) -> None:
        if not self.is_mounted:
            return
        self._last_run = res
        self.query_one("#upd-run", Button).disabled = False
        self.query_one("#upd-recheck", Button).disabled = False
        self.query_one("#upd-output", Static).update(
            f"{'✓' if res.ok else '✗'} {res.message}\n\n{res.output}".strip()
        )
        if res.deferred_exit:
            self.dismiss(res)

    def action_close(self) -> None:
        self.dismiss(self._last_run)

    @on(Button.Pressed)
    def handle_buttons(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "upd-close":
            self.dismiss(self._last_run)
        elif bid == "upd-recheck":
            self.query_one("#upd-status", Static).update("正在重新检查 GitHub 最新版本...")
            self._run_check_worker()
        elif bid == "upd-run":
            with_mc = self.query_one("#sw-upd-mc", Switch).value
            self.query_one("#upd-run", Button).disabled = True
            self.query_one("#upd-recheck", Button).disabled = True
            self.query_one("#upd-output", Static).update("正在拉取并安装最新版本，请稍候...")
            self._run_update_worker(with_mc)


class ConfirmModal(ModalScreen[Optional[str]]):
    """通用确认弹窗，支持 2~3 个自定义选项按钮。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(
        self,
        title: str,
        message: str,
        buttons: Sequence[tuple[str, str, str]],
    ) -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._buttons = list(buttons)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card compact"):
            yield Label(self._title, classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static(self._message)
            with Horizontal(classes="modal-footer"):
                for key, label, variant in self._buttons:
                    yield Button(label, id=f"confirm-{key}", variant=variant)  # type: ignore[arg-type]

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_button(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id.startswith("confirm-"):
            key = btn_id[len("confirm-") :]
            self.dismiss(None if key == "cancel" else key)


class BusySwitchModal(ModalScreen[Optional[str]]):
    """切号前检测到 Codex 进程占用时的引导弹窗。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, target_name: str, processes: Sequence[ProcessInfo]) -> None:
        super().__init__()
        self._target_name = target_name
        self._processes = list(processes)

    def compose(self) -> ComposeResult:
        lines = [
            f"准备切换默认账号到 [bold #58a6ff]{self._target_name}[/]，但检测到以下进程正在运行：",
            "",
        ]
        tag_map = {"desktop": "桌面端", "threadripper": "监听进程", "codex": "Codex"}
        for proc in self._processes:
            tag = tag_map.get(proc.category, "Codex")
            extra = f" · {proc.detail}" if proc.detail else ""
            lines.append(f"  • [{tag}] {proc.name}  (PID {proc.pid}{extra})")
        lines.extend(
            [
                "",
                "运行中直接切号可能导致两个账号的本地文件混写。",
                "推荐先关闭这些进程再切换；切完后重新打开 Codex 桌面端即可生效。",
            ]
        )
        with Vertical(classes="modal-card compact"):
            yield Label("检测到 Codex 进程正在运行", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static("\n".join(lines))
            with Horizontal(classes="modal-footer"):
                yield Button("取消", id="busy-cancel")
                yield Button("强制跳过检查", id="busy-skip", variant="warning")
                yield Button("关闭进程并切换", id="busy-kill-switch", variant="success")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_press(self, event: Button.Pressed) -> None:
        mapping = {
            "busy-cancel": None,
            "busy-skip": "skip",
            "busy-kill-switch": "kill_and_switch",
        }
        self.dismiss(mapping.get(event.button.id or "", None))


class DesktopLaunchModal(ModalScreen[Optional[DesktopLaunchChoice]]):
    """启动 Codex Desktop 弹窗（Windows 支持标准切号启动与 MSIX 双目录隔离启动）。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, account: AccountInfo, desktop_info: DesktopAppInfo) -> None:
        super().__init__()
        self._account = account
        self._info = desktop_info

    def compose(self) -> ComposeResult:
        acc = self._account
        is_win = self._info.platform_kind == "windows_msix"
        with Vertical(classes="modal-card compact"):
            yield Label(f"启动 Codex 桌面端 · {acc.name}", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static(f"检测到桌面端：[bold #58a6ff]{self._info.summary}[/]")
                yield Static("")
                if not self._info.available:
                    yield Static(
                        "当前系统未检测到可用的 Codex 桌面端；你可以直接按 c 用该账号启动隔离 CLI。",
                        classes="field-hint",
                    )
                elif is_win:
                    step_desc = (
                        f"账号 {acc.name} 已是当前默认账号，将直接通过 MSIX 入口拉起桌面端。"
                        if acc.is_default
                        else f"将自动：关闭当前运行的 Codex 进程 → 切换默认 ~/.codex 到 {acc.name} → 拉起桌面端。"
                    )
                    yield Static(
                        "[bold #3fb950]1. 双目录隔离启动（推荐，本机已实测）[/]\n"
                        f"通过 Invoke-CommandInDesktopPackage 传入独立 CODEX_HOME ({acc.dir}) 与独立 "
                        "user-data-dir (~/.cx/.apps/<名>/desktop)，避免共用默认壳层 Cookie 触发「无法加载组织设置」。"
                    )
                    yield Static("")
                    yield Static(f"[bold #58a6ff]2. 标准切号并启动[/]\n{step_desc}")
                    if acc.kind == "api":
                        yield Static(
                            "\n[dim]提示：API 渠道在桌面端支持本地写代码/MCP/工具调用，云端订阅专属功能不可用。[/]"
                        )
                else:
                    yield Static(f"将通过 multi-codex app {acc.name} 启动独立的 macOS 桌面端实例。")

            with Horizontal(classes="modal-footer"):
                yield Button("取消 (Esc)", id="desk-cancel")
                if self._info.available:
                    if is_win:
                        label = "标准启动桌面端" if acc.is_default else f"标准切到 {acc.name} 并启动"
                        yield Button(label, id="desk-standard")
                        yield Button("双目录隔离启动 (推荐)", id="desk-isolated", variant="success")
                    else:
                        yield Button("启动桌面端", id="desk-standard", variant="success")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_press(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "desk-cancel":
            self.dismiss(None)
        elif bid == "desk-standard":
            self.dismiss(DesktopLaunchChoice(mode="standard", account_name=self._account.name))
        elif bid == "desk-isolated":
            self.dismiss(DesktopLaunchChoice(mode="isolated", account_name=self._account.name))


class HandoffModal(ModalScreen[Optional[HandoffModalResult]]):
    """无关联任务接力弹窗：离线清洗旧会话、剔除账号/加密块、拼 Git 现场并一键复制或切号启动。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(
        self,
        source_account: AccountInfo,
        all_accounts: Sequence[AccountInfo],
        desktop_available: bool,
        *,
        is_windows_msix: bool = False,
    ) -> None:
        super().__init__()
        self._source = source_account
        self._all_accounts = list(all_accounts)
        self._desktop_available = desktop_available
        self._is_windows_msix = is_windows_msix
        self._sessions: list[SessionSummary] = []
        self._selected_session: Optional[SessionSummary] = None
        self._current_doc: Optional[HandoffDocument] = None

    def compose(self) -> ComposeResult:
        target_options: list[tuple[str, str]] = [("仅复制接力内容，暂不切号", SENTINEL_NONE)]
        for acc in self._all_accounts:
            if acc.name != self._source.name and not acc.permission_denied:
                tag = "API" if acc.kind == "api" else "订阅号"
                target_options.append((f"复制后切换到 {acc.name} [{tag}]", acc.name))

        with Vertical(classes="modal-card wide"):
            yield Label(f"无关联任务接力（Handoff）· 来源账号: {self._source.name}", classes="modal-title")
            yield Static(
                "离线读取 sessions/rollout-*.jsonl，彻底丢弃 creator_user_id / account_id / session_id / encrypted_content 等全部关联字段，安全接续任务。",
                classes="modal-subtitle",
            )
            with VerticalScroll(classes="modal-scroll"):
                yield Label("1. 选择要接力的本地任务会话（按最近时间排序）", classes="section-header")
                yield DataTable(id="handoff-sessions-table", cursor_type="row", zebra_stripes=True)

                with Horizontal(classes="inline-switch-row"):
                    yield Switch(value=True, id="sw-handoff-git")
                    yield Label("自动附带工作目录 Git 分支 / 未提交文件 / diff 统计")

                yield Static("正在扫描会话...", id="handoff-meta")
                yield Label("2. 清洗后的无关联接力 Prompt 预览（可直接编辑微调）", classes="section-header")
                yield TextArea("", id="handoff-preview")

                with Horizontal(classes="form-row"):
                    with Vertical(classes="form-col"):
                        yield Label("3. 复制后是否直接切换目标账号", classes="field-label")
                        yield Select(target_options, value=SENTINEL_NONE, allow_blank=False, id="sel-handoff-target")
                    if self._desktop_available:
                        with Vertical(classes="form-col"):
                            yield Label("切号后启动桌面端方式", classes="field-label")
                            if self._is_windows_msix:
                                desk_opts = [
                                    ("双目录隔离启动（推荐，独立缓存不串号）", "isolated"),
                                    ("标准模式启动（使用默认壳层）", "standard"),
                                    ("不自动启动桌面端", SENTINEL_NONE),
                                ]
                                default_desk_opt = "isolated"
                            else:
                                desk_opts = [
                                    ("自动启动桌面端", "standard"),
                                    ("不自动启动桌面端", SENTINEL_NONE),
                                ]
                                default_desk_opt = "standard"
                            yield Select(desk_opts, value=default_desk_opt, allow_blank=False, id="sel-handoff-desktop")

                yield Static("", id="form-error")

            with Horizontal(classes="modal-footer"):
                yield Button("取消 (Esc)", id="hf-cancel")
                yield Button("保存到 .codex-handoff.md", id="hf-save-file")
                yield Button("复制接力 Prompt", id="hf-copy", variant="success")

    def on_mount(self) -> None:
        table = self.query_one("#handoff-sessions-table", DataTable)
        table.add_columns("更新时间", "任务标题", "项目目录", "明文轮次", "压缩")
        self._load_sessions_worker()

    @work(thread=True, exclusive=True, group="handoff-sessions")
    def _load_sessions_worker(self) -> None:
        sessions = list_account_sessions(self._source.dir, limit=30)
        self.app.call_from_thread(self._populate_sessions, sessions)

    def _populate_sessions(self, sessions: list[SessionSummary]) -> None:
        if not self.is_mounted:
            return
        self._sessions = sessions
        table = self.query_one("#handoff-sessions-table", DataTable)
        table.clear()
        if not sessions:
            self.query_one("#handoff-meta", Static).update("该账号 sessions/ 目录下暂未找到可解析的本地会话。")
            self.query_one("#hf-copy", Button).disabled = True
            self.query_one("#hf-save-file", Button).disabled = True
            return

        for idx, sess in enumerate(sessions):
            cwd_short = sess.cwd or "-"
            if len(cwd_short) > 32:
                cwd_short = "…" + cwd_short[-31:]
            comp = "有(已丢弃)" if sess.has_compaction else "无"
            table.add_row(sess.updated_label, sess.title, cwd_short, str(sess.message_count), comp, key=str(idx))

        table.move_cursor(row=0)
        self._select_session(sessions[0])

    def _select_session(self, sess: SessionSummary) -> None:
        self._selected_session = sess
        include_git = self.query_one("#sw-handoff-git", Switch).value
        self.query_one("#handoff-meta", Static).update("正在离线清洗会话并采集工作区 Git 现场...")
        self._build_doc_worker(sess, include_git)

    @work(thread=True, exclusive=True, group="handoff-doc")
    def _build_doc_worker(self, sess: SessionSummary, include_git: bool) -> None:
        doc = build_handoff_document(sess.file_path, source_account=self._source.name, include_git=include_git)
        self.app.call_from_thread(self._apply_doc, doc)

    def _apply_doc(self, doc: HandoffDocument) -> None:
        if not self.is_mounted:
            return
        self._current_doc = doc
        git_part = f"Git 分支 {doc.git.branch}" if doc.git.available else doc.git.note
        self.query_one("#handoff-meta", Static).update(
            f"✓ 已剥离 {doc.dropped_encrypted_blocks} 个加密块及全部账号/会话 ID · 保留 {doc.message_count} 条明文 · {git_part}"
        )
        self.query_one("#handoff-preview", TextArea).text = doc.prompt_markdown

    @on(DataTable.RowHighlighted, "#handoff-sessions-table")
    def on_session_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not event.row_key or event.row_key.value is None:
            return
        idx = int(str(event.row_key.value))
        if 0 <= idx < len(self._sessions):
            sess = self._sessions[idx]
            if self._selected_session is None or sess.file_path != self._selected_session.file_path:
                self._select_session(sess)

    @on(Switch.Changed, "#sw-handoff-git")
    def on_git_toggled(self) -> None:
        if self._selected_session is not None:
            self._select_session(self._selected_session)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#hf-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#hf-save-file")
    def on_save_file(self) -> None:
        if not self._current_doc:
            return
        edited = self.query_one("#handoff-preview", TextArea).text
        doc_to_save = HandoffDocument(
            source_account=self._current_doc.source_account,
            title=self._current_doc.title,
            cwd=self._current_doc.cwd,
            message_count=self._current_doc.message_count,
            dropped_encrypted_blocks=self._current_doc.dropped_encrypted_blocks,
            had_compaction=self._current_doc.had_compaction,
            git=self._current_doc.git,
            prompt_markdown=edited,
        )
        ok, msg = save_handoff_file(doc_to_save)
        if ok:
            self.query_one("#handoff-meta", Static).update(f"✓ {msg}")
            self.query_one("#form-error", Static).update("")
        else:
            self.query_one("#form-error", Static).update(msg)

    @on(Button.Pressed, "#hf-copy")
    def on_copy_pressed(self) -> None:
        text = self.query_one("#handoff-preview", TextArea).text.strip()
        if not text:
            self.query_one("#form-error", Static).update("接力内容为空，请先选择一条会话")
            return
        ok, msg = copy_to_clipboard(text + "\n")
        if not ok:
            self.query_one("#form-error", Static).update(msg)
            return

        target_raw = str(self.query_one("#sel-handoff-target", Select).value)
        switch_target = None if target_raw == SENTINEL_NONE else target_raw
        launch_mode: Optional[str] = None
        if switch_target and self._desktop_available:
            desk_val = str(self.query_one("#sel-handoff-desktop", Select).value)
            launch_mode = None if desk_val == SENTINEL_NONE else desk_val

        self.dismiss(
            HandoffModalResult(
                copied=True,
                message=msg,
                switch_target=switch_target,
                launch_desktop_mode=launch_mode,
            )
        )


class ApiProviderModal(ModalScreen[Optional[ApiModalResult]]):
    """Codex 完整配置与 API 渠道编辑器（3-Tab：核心与模型 / 策略与安全 / 高级 TOML 直编）。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(
        self,
        *,
        existing_accounts: Sequence[AccountInfo],
        editing_account: Optional[AccountInfo] = None,
    ) -> None:
        super().__init__()
        self._existing_accounts = list(existing_accounts)
        self._editing = editing_account
        self._probed_models: list[str] = []
        self._last_auto_name: str = ""
        self._parsed_provider_id: str = (editing_account.provider.provider_id or "") if editing_account else ""
        self._parsed_http_headers: dict[str, str] = (
            dict(editing_account.provider.http_headers) if editing_account else {}
        )
        self._initial_toml: str = build_editable_toml_text(editing_account.dir) if editing_account else ""

    @staticmethod
    def _opt_or_none(val: Optional[str], allowed: Sequence[str]) -> str:
        return val if (val and val in allowed) else SENTINEL_NONE

    def compose(self) -> ComposeResult:
        is_edit = self._editing is not None
        is_edit_chatgpt = bool(self._editing and self._editing.kind == "chatgpt")
        title = (
            f"编辑配置 · {self._editing.name}"
            if self._editing
            else "导入 API 渠道（CC-Switch 隔离模式）"
        )
        prov = self._editing.provider if self._editing else None

        init_name = self._editing.name if self._editing else ""
        init_display = (prov.display_name or "") if prov else ""
        init_base_url = (prov.base_url or "") if prov else ""
        init_catalog_url = (prov.model_catalog_url or "") if prov else ""
        init_model = (prov.model or "") if prov else ""
        init_review_model = (prov.review_model or "") if prov else ""
        init_effort = self._opt_or_none(prov.reasoning_effort if prov else None, REASONING_EFFORTS)
        init_verbosity = self._opt_or_none(prov.model_verbosity if prov else None, VERBOSITY_OPTIONS)
        init_tier = self._opt_or_none(prov.service_tier if prov else None, SERVICE_TIER_OPTIONS)
        init_web_search = self._opt_or_none(prov.web_search if prov else None, WEB_SEARCH_OPTIONS)
        init_approval = self._opt_or_none(prov.approval_policy if prov else None, APPROVAL_POLICY_OPTIONS)
        init_reviewer = self._opt_or_none(prov.approvals_reviewer if prov else None, APPROVALS_REVIEWER_OPTIONS)
        init_sandbox = self._opt_or_none(prov.sandbox_mode if prov else None, SANDBOX_MODE_OPTIONS)
        init_win_sandbox = self._opt_or_none(prov.windows_sandbox if prov else None, WINDOWS_SANDBOX_OPTIONS)
        if prov and prov.sandbox_network_access is not None:
            init_net_acc = "true" if prov.sandbox_network_access else "false"
        else:
            init_net_acc = SENTINEL_NONE

        init_wire = (prov.wire_api or "responses") if prov else "responses"
        if init_wire not in WIRE_API_OPTIONS:
            init_wire = "responses"

        if is_edit_chatgpt:
            init_auth_mode = "keep_chatgpt"
        elif prov and prov.auth_mode in ("auth_json", "bearer_token", "env_key"):
            init_auth_mode = prov.auth_mode
        else:
            init_auth_mode = "auth_json"

        init_env_key = (prov.env_key_name or "OPENAI_API_KEY") if prov else "OPENAI_API_KEY"
        init_proxy = self._editing.proxy if self._editing else "inherit"

        key_placeholder = (
            "当前为订阅号 OAuth（如需改用 API Key 请先切换认证方式）"
            if is_edit_chatgpt
            else (
                f"留空保持当前 Key（现有: {prov.masked_api_key}）"
                if (is_edit and prov and prov.masked_api_key)
                else "输入 sk-...（密码隐藏，绝不写入日志）"
            )
        )

        copy_options: list[tuple[str, str]] = [("不复制，使用干净 config.toml", SENTINEL_NONE)]
        for acc in self._existing_accounts:
            if not acc.permission_denied:
                copy_options.append((f"继承 {acc.name} 的通用配置（MCP/项目偏好，自动去串号项）", acc.name))

        effort_labels = {
            "none": "none（关闭推理）",
            "low": "low",
            "medium": "medium",
            "high": "high",
            "xhigh": "xhigh",
            "max": "max",
            "ultra": "ultra（深度推理）",
            "persistent": "persistent（持续执行）",
        }
        effort_options: list[tuple[str, str]] = [("不设置（沿用默认）", SENTINEL_NONE)] + [
            (effort_labels.get(val, val), val) for val in REASONING_EFFORTS if val
        ]
        wire_options = [
            ("responses（Codex 官方原生协议）", "responses"),
            ("chat（仅旧中转兼容，已弃用）", "chat"),
        ]
        auth_options: list[tuple[str, str]] = []
        if is_edit_chatgpt:
            auth_options.append(("保持当前 ChatGPT 订阅登录（不动 auth.json）", "keep_chatgpt"))
        auth_options.extend(
            [
                ("auth.json（桌面端 + VS Code + CLI 三端全通）", "auth_json"),
                ("experimental_bearer_token（直写 config.toml）", "bearer_token"),
                ("env_key（仅 CLI 环境变量模式）", "env_key"),
            ]
        )

        web_search_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("live（实时联网搜索）", "live"),
            ("cached（缓存索引搜索）", "cached"),
            ("disabled（禁用联网搜索）", "disabled"),
        ]
        service_tier_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("default（标准）", "default"),
            ("fast（极速模式）", "fast"),
            ("priority（高优先级）", "priority"),
            ("flex（弹性计费）", "flex"),
        ]
        verbosity_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("low（精简）", "low"),
            ("medium（适中）", "medium"),
            ("high（详尽）", "high"),
        ]
        approval_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("on-request（按需请求审批）", "on-request"),
            ("never（全自动不弹窗审批）", "never"),
        ]
        reviewer_options = [
            ("不设置（默认 user）", SENTINEL_NONE),
            ("user（人工确认）", "user"),
            ("auto_review（自动复核代理）", "auto_review"),
        ]
        sandbox_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("read-only（只读工作区）", "read-only"),
            ("workspace-write（允许写当前工作区）", "workspace-write"),
            ("danger-full-access（完全放开，慎用）", "danger-full-access"),
        ]
        net_acc_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("true（允许工作区沙箱内联网）", "true"),
            ("false（禁止工作区沙箱内联网）", "false"),
        ]
        win_sandbox_options = [
            ("不设置（沿用默认）", SENTINEL_NONE),
            ("unelevated（非提权沙箱，避免新号弹窗）", "unelevated"),
            ("elevated（提权沙箱服务）", "elevated"),
        ]

        with Vertical(classes="modal-card wide"):
            yield Label(title, classes="modal-title")
            with TabbedContent(id="api-tabs"):
                with TabPane("1. 核心与模型", id="tab-basic"):
                    with VerticalScroll(classes="modal-scroll"):
                        with Collapsible(
                            title="快速粘贴导入（支持完整 config.toml / auth.json / ENV 混贴）",
                            collapsed=is_edit,
                        ):
                            yield TextArea("", id="paste-area")
                            with Horizontal(classes="form-row"):
                                yield Button("智能解析并回填全部标签页", id="btn-parse-paste", variant="primary")
                                yield Static("  自动识别全量字段与扩展段，并按域名去重命名", classes="field-hint")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("渠道 / 账号名称 *（随时可改名）", classes="field-label")
                                yield Input(value=init_name, placeholder="例如 relay-a、gateway、deepseek", id="inp-name")
                            with Vertical(classes="form-col"):
                                yield Label("展示名称（model_providers.name）", classes="field-label")
                                yield Input(value=init_display, placeholder="可选，默认同渠道名称", id="inp-display")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("Base URL（留空 = 官方 OpenAI API）", classes="field-label")
                                yield Input(value=init_base_url, placeholder="https://api.example.com/v1", id="inp-base-url")
                            with Vertical(classes="form-col"):
                                yield Label("模型目录地址 model_catalog_url（可选）", classes="field-label")
                                yield Input(value=init_catalog_url, placeholder="https://api.example.com/v1/models", id="inp-catalog-url")

                        yield Label("API Key / Bearer Token（密文输入）", classes="field-label")
                        yield Input(value="", placeholder=key_placeholder, password=True, id="inp-api-key")

                        yield Label("主模型 model 与连通性测速", classes="field-label")
                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Input(value=init_model, placeholder="例如 gpt-6.3-astra / gpt-6.1-sol", id="inp-model")
                            yield Button("测速并拉取模型", id="btn-probe-models", variant="primary")

                        yield Static("点击「测速并拉取模型」可验证延迟并拉取服务端模型列表", id="probe-status")
                        yield Select(
                            [("拉取模型后可在此下拉点选", SENTINEL_NONE)],
                            value=SENTINEL_NONE,
                            allow_blank=False,
                            id="sel-probed-model",
                        )

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("审查模型 review_model（/review 专用，可选）", classes="field-label")
                                yield Input(value=init_review_model, placeholder="留空则沿用主模型", id="inp-review-model")
                            with Vertical(classes="form-col"):
                                yield Label("推理强度 model_reasoning_effort", classes="field-label")
                                yield Select(effort_options, value=init_effort, allow_blank=False, id="sel-effort")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("Key 写入方式", classes="field-label")
                                yield Select(auth_options, value=init_auth_mode, allow_blank=False, id="sel-auth-mode")
                            with Vertical(classes="form-col"):
                                yield Label("env_key 变量名（仅环境变量模式生效）", classes="field-label")
                                yield Input(value=init_env_key, placeholder="OPENAI_API_KEY", id="inp-env-key")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("协议 wire_api", classes="field-label")
                                yield Select(wire_options, value=init_wire, allow_blank=False, id="sel-wire")
                            with Vertical(classes="form-col"):
                                yield Label("代理（inherit / off / 端口 / URL）", classes="field-label")
                                yield Input(value=init_proxy, placeholder="inherit", id="inp-proxy")

                        if not is_edit:
                            yield Label("基础配置继承（可选）", classes="field-label")
                            yield Select(copy_options, value=SENTINEL_NONE, allow_blank=False, id="sel-copy-from")
                            with Horizontal(classes="inline-switch-row"):
                                yield Switch(value=False, id="sw-switch-now")
                                yield Label("保存后立即切换为默认账号（~/.codex 指向该渠道）")

                with TabPane("2. 策略与安全", id="tab-policy"):
                    with VerticalScroll(classes="modal-scroll"):
                        yield Static(
                            "对齐 OpenAI Codex 官方 config.toml 规范；留为「不设置」则沿用 Codex 默认值或保留原配置。",
                            classes="field-hint",
                        )
                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("联网搜索 web_search", classes="field-label")
                                yield Select(web_search_options, value=init_web_search, allow_blank=False, id="sel-web-search")
                            with Vertical(classes="form-col"):
                                yield Label("服务等级 service_tier", classes="field-label")
                                yield Select(service_tier_options, value=init_tier, allow_blank=False, id="sel-service-tier")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("输出详略 model_verbosity", classes="field-label")
                                yield Select(verbosity_options, value=init_verbosity, allow_blank=False, id="sel-verbosity")
                            with Vertical(classes="form-col"):
                                yield Label("审批策略 approval_policy", classes="field-label")
                                yield Select(approval_options, value=init_approval, allow_blank=False, id="sel-approval")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("审批复核 approvals_reviewer", classes="field-label")
                                yield Select(reviewer_options, value=init_reviewer, allow_blank=False, id="sel-reviewer")
                            with Vertical(classes="form-col"):
                                yield Label("沙箱级别 sandbox_mode", classes="field-label")
                                yield Select(sandbox_options, value=init_sandbox, allow_blank=False, id="sel-sandbox")

                        with Horizontal(classes="form-row"):
                            with Vertical(classes="form-col"):
                                yield Label("工作区沙箱联网 network_access", classes="field-label")
                                yield Select(net_acc_options, value=init_net_acc, allow_blank=False, id="sel-net-access")
                            with Vertical(classes="form-col"):
                                yield Label("Windows 沙箱 [windows].sandbox", classes="field-label")
                                yield Select(win_sandbox_options, value=init_win_sandbox, allow_blank=False, id="sel-win-sandbox")

                with TabPane("3. 高级 TOML 直编", id="tab-toml"):
                    with VerticalScroll(classes="modal-scroll"):
                        yield Static(
                            "可直接编辑 [features]、http_headers、[mcp_servers] 等任意 Codex 配置；"
                            "明文 Bearer Token 已自动占位保护，保存时将与前两页表单无损合并并校验语法。",
                            classes="field-hint",
                        )
                        with Horizontal(classes="form-row"):
                            yield Button("从表单合并预览 TOML", id="btn-sync-toml", variant="primary")
                            yield Button("校验 TOML 语法", id="btn-check-toml")
                        yield Static("", id="toml-check-status")
                        yield TextArea(self._initial_toml, id="adv-toml-area")

            yield Static("", id="form-error")
            with Horizontal(classes="modal-footer"):
                yield Button("取消 (Esc)", id="btn-cancel")
                yield Button("保存修改" if is_edit else "导入并保存", id="btn-save", variant="success")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    def _select_val(self, selector: str) -> str:
        raw = str(self.query_one(selector, Select).value)
        return "" if raw == SENTINEL_NONE else raw

    def _collect_form_config(self) -> ApiProviderConfig:
        original_name = self._editing.name if self._editing else None
        name = self.query_one("#inp-name", Input).value.strip()
        display_val = self.query_one("#inp-display", Input).value.strip()
        if self._editing and original_name and name != original_name and display_val == original_name:
            display_val = name

        copy_from: Optional[str] = None
        if not self._editing:
            copy_val = str(self.query_one("#sel-copy-from", Select).value)
            copy_from = None if copy_val == SENTINEL_NONE else copy_val

        adv_text = self.query_one("#adv-toml-area", TextArea).text
        raw_tpl = adv_text if adv_text.strip() else None

        return ApiProviderConfig(
            account_name=name,
            display_name=display_val,
            provider_id=self._parsed_provider_id,
            base_url=self.query_one("#inp-base-url", Input).value.strip(),
            api_key=self.query_one("#inp-api-key", Input).value.strip(),
            model=self.query_one("#inp-model", Input).value.strip(),
            review_model=self.query_one("#inp-review-model", Input).value.strip(),
            reasoning_effort=self._select_val("#sel-effort"),
            model_verbosity=self._select_val("#sel-verbosity"),
            service_tier=self._select_val("#sel-service-tier"),
            web_search=self._select_val("#sel-web-search"),
            approval_policy=self._select_val("#sel-approval"),
            approvals_reviewer=self._select_val("#sel-reviewer"),
            sandbox_mode=self._select_val("#sel-sandbox"),
            sandbox_network_access=self._select_val("#sel-net-access"),
            windows_sandbox=self._select_val("#sel-win-sandbox"),
            wire_api=str(self.query_one("#sel-wire", Select).value),
            auth_mode=str(self.query_one("#sel-auth-mode", Select).value),
            env_key_name=self.query_one("#inp-env-key", Input).value.strip() or "OPENAI_API_KEY",
            proxy=self.query_one("#inp-proxy", Input).value.strip() or "inherit",
            copy_config_from=copy_from,
            raw_toml_template=raw_tpl,
            model_catalog_url=self.query_one("#inp-catalog-url", Input).value.strip(),
            http_headers=dict(self._parsed_http_headers),
        )

    @on(Button.Pressed, "#btn-parse-paste")
    def on_parse_paste(self) -> None:
        raw = self.query_one("#paste-area", TextArea).text
        parsed = parse_pasted_config(raw)
        err_box = self.query_one("#form-error", Static)
        if not parsed:
            err_box.update("未能从粘贴文本中识别出配置字段（支持 TOML / JSON / KEY=VALUE / 裸 URL 与 sk- Key）")
            return

        filled: list[str] = []
        if not self._editing and parsed.get("account_name"):
            name_inp = self.query_one("#inp-name", Input)
            cur = name_inp.value.strip()
            if not cur or cur == self._last_auto_name:
                existing_names = [a.name for a in self._existing_accounts]
                suggested = suggest_unique_account_name(parsed["account_name"], existing_names)
                name_inp.value = suggested
                self._last_auto_name = suggested
                filled.append(f"名称({suggested})")

        text_mappings = [
            ("display_name", "#inp-display", "展示名"),
            ("base_url", "#inp-base-url", "Base URL"),
            ("model_catalog_url", "#inp-catalog-url", "model_catalog_url"),
            ("api_key", "#inp-api-key", "API Key"),
            ("model", "#inp-model", "模型"),
            ("review_model", "#inp-review-model", "review_model"),
            ("env_key_name", "#inp-env-key", "env_key"),
        ]
        for key, selector, label in text_mappings:
            if parsed.get(key):
                self.query_one(selector, Input).value = parsed[key]
                filled.append(label)

        select_mappings = [
            ("reasoning_effort", REASONING_EFFORTS, "#sel-effort", "推理强度"),
            ("model_verbosity", VERBOSITY_OPTIONS, "#sel-verbosity", "详略度"),
            ("service_tier", SERVICE_TIER_OPTIONS, "#sel-service-tier", "service_tier"),
            ("web_search", WEB_SEARCH_OPTIONS, "#sel-web-search", "web_search"),
            ("approval_policy", APPROVAL_POLICY_OPTIONS, "#sel-approval", "approval_policy"),
            ("approvals_reviewer", APPROVALS_REVIEWER_OPTIONS, "#sel-reviewer", "approvals_reviewer"),
            ("sandbox_mode", SANDBOX_MODE_OPTIONS, "#sel-sandbox", "sandbox_mode"),
            ("sandbox_network_access", NETWORK_ACCESS_OPTIONS, "#sel-net-access", "network_access"),
            ("windows_sandbox", WINDOWS_SANDBOX_OPTIONS, "#sel-win-sandbox", "windows.sandbox"),
            ("wire_api", WIRE_API_OPTIONS, "#sel-wire", "wire_api"),
        ]
        for key, allowed, selector, label in select_mappings:
            val = parsed.get(key, "")
            if val and val in allowed:
                self.query_one(selector, Select).value = val
                filled.append(label)

        if parsed.get("auth_mode") in ("auth_json", "bearer_token", "env_key"):
            self.query_one("#sel-auth-mode", Select).value = parsed["auth_mode"]
            filled.append(f"认证({parsed['auth_mode']})")

        if parsed.get("provider_id"):
            self._parsed_provider_id = parsed["provider_id"]
        if parsed.get("http_headers_json"):
            try:
                import json as _json

                self._parsed_http_headers = _json.loads(parsed["http_headers_json"])
                filled.append("http_headers")
            except ValueError:
                pass
        if parsed.get("raw_toml_template"):
            self.query_one("#adv-toml-area", TextArea).text = parsed["raw_toml_template"]
            filled.append("高级TOML(第3页可改)")

        status = self.query_one("#probe-status", Static)
        status.remove_class("err")
        status.add_class("ok")
        status.update(f"✓ 已匹配并回填：{', '.join(filled) if filled else '基础字段'}")
        err_box.update("")

    @on(Button.Pressed, "#btn-check-toml")
    def on_check_toml(self) -> None:
        raw = self.query_one("#adv-toml-area", TextArea).text
        err = validate_toml_text(raw)
        st = self.query_one("#toml-check-status", Static)
        st.remove_class("ok", "err")
        if err:
            st.add_class("err")
            st.update(f"✗ {err}")
        else:
            st.add_class("ok")
            st.update("✓ TOML 语法校验通过")

    @on(Button.Pressed, "#btn-sync-toml")
    def on_sync_toml(self) -> None:
        raw = self.query_one("#adv-toml-area", TextArea).text
        err = validate_toml_text(raw)
        st = self.query_one("#toml-check-status", Static)
        st.remove_class("ok", "err")
        if err:
            st.add_class("err")
            st.update(f"✗ 无法合并：{err}")
            return
        try:
            cfg = self._collect_form_config()
            merged = render_merged_toml(cfg, mask_bearer_for_preview=True)
            self.query_one("#adv-toml-area", TextArea).text = merged
            st.add_class("ok")
            st.update("✓ 已按前两页表单无损更新 TOML 预览（Bearer Token 已占位保护）")
        except Exception as exc:
            st.add_class("err")
            st.update(f"✗ 合并失败：{exc}")

    @on(Button.Pressed, "#btn-probe-models")
    def on_probe_pressed(self) -> None:
        base_url = self.query_one("#inp-base-url", Input).value.strip()
        catalog_url = self.query_one("#inp-catalog-url", Input).value.strip()
        api_key = self.query_one("#inp-api-key", Input).value.strip()
        proxy = self.query_one("#inp-proxy", Input).value.strip() or "inherit"
        if not api_key and self._editing:
            api_key = read_stored_api_key(self._editing.dir) or ""

        status = self.query_one("#probe-status", Static)
        status.remove_class("ok", "err")
        status.update("正在连接 /models 测速并拉取可用模型，请稍候...")
        self.query_one("#btn-probe-models", Button).disabled = True
        self._run_probe_worker(base_url, api_key, proxy, catalog_url)

    @work(thread=True, exclusive=True)
    def _run_probe_worker(self, base_url: str, api_key: str, proxy: str, catalog_url: str) -> None:
        result = probe_provider(
            base_url,
            api_key,
            proxy=proxy,
            catalog_url=catalog_url or None,
            extra_headers=self._parsed_http_headers or None,
        )
        self.app.call_from_thread(self._apply_probe_result, result)

    def _apply_probe_result(self, result: ProbeResult) -> None:
        if not self.is_mounted:
            return
        self.query_one("#btn-probe-models", Button).disabled = False
        status = self.query_one("#probe-status", Static)
        status.remove_class("ok", "err")
        if result.ok:
            status.add_class("ok")
            count = len(result.models)
            status.update(f"✓ 连通正常（{result.latency_ms} ms · HTTP {result.status_code} · 获取到 {count} 个模型）")
            if result.models:
                self._probed_models = result.models
                options = [("请选择拉取到的模型回填...", SENTINEL_NONE)] + [(m, m) for m in result.models]
                sel = self.query_one("#sel-probed-model", Select)
                sel.set_options(options)
                sel.value = SENTINEL_NONE
        else:
            status.add_class("err")
            status.update(f"✗ 测速失败（{result.latency_ms} ms）：{result.error}")

    @on(Select.Changed, "#sel-probed-model")
    def on_probed_model_selected(self, event: Select.Changed) -> None:
        val = str(event.value) if event.value is not None else SENTINEL_NONE
        if val != SENTINEL_NONE:
            self.query_one("#inp-model", Input).value = val

    @on(Button.Pressed, "#btn-save")
    def on_save(self) -> None:
        err_box = self.query_one("#form-error", Static)
        name = self.query_one("#inp-name", Input).value.strip()
        name_err = validate_account_name(name)
        if name_err:
            err_box.update(name_err)
            return

        original_name = self._editing.name if self._editing else None
        if self._editing:
            if name != original_name and name.casefold() == original_name.casefold():
                err_box.update("multi-codex 不支持仅修改名称大小写，请使用不同名称")
                return
            others_lower = {a.name.casefold() for a in self._existing_accounts if a.name != original_name}
            if name.casefold() in others_lower:
                err_box.update(f"已存在名为 {name} 的账号，请换一个名称")
                return
        else:
            existing_lower = {a.name.casefold() for a in self._existing_accounts}
            if name.casefold() in existing_lower:
                err_box.update(f"账号 {name} 已存在，请换一个名称或直接在主界面编辑它")
                return

        base_url = self.query_one("#inp-base-url", Input).value.strip()
        if base_url and not base_url.startswith(("http://", "https://")):
            err_box.update("Base URL 必须以 http:// 或 https:// 开头（使用官方 API 请留空）")
            return

        catalog_url = self.query_one("#inp-catalog-url", Input).value.strip()
        if catalog_url and not catalog_url.startswith(("http://", "https://")):
            err_box.update("model_catalog_url 必须以 http:// 或 https:// 开头")
            return

        adv_text = self.query_one("#adv-toml-area", TextArea).text
        toml_err = validate_toml_text(adv_text)
        if toml_err:
            err_box.update(toml_err)
            return

        api_key = self.query_one("#inp-api-key", Input).value.strip()
        auth_mode = str(self.query_one("#sel-auth-mode", Select).value)
        if not self._editing and auth_mode in ("auth_json", "bearer_token") and not api_key:
            err_box.update("新建 API 渠道时请填写 API Key / Bearer Token")
            return

        switch_now = False
        if not self._editing:
            switch_now = self.query_one("#sw-switch-now", Switch).value

        cfg = self._collect_form_config()
        self.dismiss(ApiModalResult(config=cfg, original_name=original_name, switch_after_save=switch_now))


class NewAccountModal(ModalScreen[Optional[NewAccountResult]]):
    """新建 ChatGPT 订阅账号弹窗。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, existing_accounts: Sequence[AccountInfo]) -> None:
        super().__init__()
        self._existing = list(existing_accounts)

    def compose(self) -> ComposeResult:
        copy_options: list[tuple[str, str]] = [("不复制（全新独立目录，推荐）", SENTINEL_NONE)]
        for acc in self._existing:
            if not acc.permission_denied:
                copy_options.append((f"复制 {acc.name} 的 config.toml", acc.name))

        with Vertical(classes="modal-card compact"):
            yield Label("新建 ChatGPT 订阅账号", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Label("账号名称 *", classes="field-label")
                yield Input(placeholder="例如 u2、work、personal 或邮箱", id="new-name")

                yield Label("代理设置（可选：inherit / off / 端口如 7901 / URL）", classes="field-label")
                yield Input(value="inherit", placeholder="inherit", id="new-proxy")

                yield Label("从已有账号复制 config.toml（可选）", classes="field-label")
                yield Select(copy_options, value=SENTINEL_NONE, allow_blank=False, id="new-copy-from")

                with Horizontal(classes="inline-switch-row"):
                    yield Switch(value=False, id="new-switch-now")
                    yield Label("创建后立即切换为默认账号（便于打开桌面端登录）")

                yield Static("", id="form-error")
            with Horizontal(classes="modal-footer"):
                yield Button("取消", id="new-cancel")
                yield Button("创建账号", id="new-submit", variant="success")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#new-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#new-submit")
    def on_submit(self) -> None:
        name = self.query_one("#new-name", Input).value.strip()
        err = validate_account_name(name)
        if err:
            self.query_one("#form-error", Static).update(err)
            return
        if name.casefold() in {a.name.casefold() for a in self._existing}:
            self.query_one("#form-error", Static).update(f"账号 {name} 已存在")
            return
        copy_val = str(self.query_one("#new-copy-from", Select).value)
        self.dismiss(
            NewAccountResult(
                name=name,
                proxy=self.query_one("#new-proxy", Input).value.strip() or "inherit",
                config_from=None if copy_val == SENTINEL_NONE else copy_val,
                switch_after_create=self.query_one("#new-switch-now", Switch).value,
            )
        )


class ProxyModal(ModalScreen[Optional[str]]):
    """快速设置账号代理弹窗。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, account: AccountInfo) -> None:
        super().__init__()
        self._account = account

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card compact"):
            yield Label(f"设置代理 · {self._account.name}", classes="modal-title")
            yield Static(
                "支持：端口（如 7901 等同 http://127.0.0.1:7901）、完整 HTTP/SOCKS URL、inherit（沿用系统）、off（直连）",
                classes="modal-subtitle",
            )
            yield Input(value=self._account.proxy, placeholder="7901 或 http://127.0.0.1:7901", id="proxy-input")
            with Horizontal(classes="form-row"):
                yield Button("沿用环境 (inherit)", id="preset-inherit")
                yield Button("直连 (off)", id="preset-off")
                yield Button("本地 7897", id="preset-7897")
                yield Button("本地 7890", id="preset-7890")
            with Horizontal(classes="modal-footer"):
                yield Button("取消", id="proxy-cancel")
                yield Button("保存代理", id="proxy-save", variant="success")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_buttons(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        inp = self.query_one("#proxy-input", Input)
        if bid == "proxy-cancel":
            self.dismiss(None)
        elif bid == "preset-inherit":
            inp.value = "inherit"
        elif bid == "preset-off":
            inp.value = "off"
        elif bid == "preset-7897":
            inp.value = "7897"
        elif bid == "preset-7890":
            inp.value = "7890"
        elif bid == "proxy-save":
            val = inp.value.strip()
            if val:
                self.dismiss(val)


class InstallIdModal(ModalScreen[None]):
    """查看并对比所有账号的完整 installation_id 与隔离状态。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, accounts: Sequence[AccountInfo]) -> None:
        super().__init__()
        self._accounts = list(accounts)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card wide"):
            yield Label("installation_id 独立性核对", classes="modal-title")
            yield Static(
                "每个独立 CODEX_HOME 会在首次登录后自动生成独立 UUID；订阅号之间保持不同 ID 且不共享即可实现本地设备标识隔离。",
                classes="modal-subtitle",
            )
            table = DataTable(id="id-compare-table", cursor_type="row")
            yield table
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="id-close", variant="primary")

    def on_mount(self) -> None:
        table = self.query_one("#id-compare-table", DataTable)
        table.add_columns("默认", "账号名", "类型", "完整 installation_id", "隔离判定")
        for acc in self._accounts:
            mark = "●" if acc.is_default else ""
            if acc.installation_id:
                full_id = acc.installation_id
                if acc.installation_id_conflicts:
                    verdict = f"[bold #f85149]⚠ 与 {', '.join(acc.installation_id_conflicts)} 相同[/]"
                else:
                    verdict = "[#3fb950]✓ 唯一独立[/]"
            elif acc.permission_denied or acc.installation_id_error == "permission_denied":
                full_id = "(权限拒绝，无法读取)"
                verdict = "[bold #f85149]✗ 目录无权限[/]"
            else:
                full_id = "(尚未生成，首次登录启动后自动创建)"
                verdict = "[#8b949e]待生成[/]"
            table.add_row(mark, acc.name, acc.kind_label, full_id, verdict)

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#id-close")
    def on_close(self) -> None:
        self.dismiss(None)


class ConfigViewerModal(ModalScreen[None]):
    """脱敏查看选中账号的 config.toml 与 auth.json，并支持打开目录。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, account: AccountInfo) -> None:
        super().__init__()
        self._account = account

    def compose(self) -> ComposeResult:
        cfg_text, auth_text = read_redacted_files(self._account.dir)
        with Vertical(classes="modal-card wide"):
            yield Label(f"配置预览（已自动脱敏）· {self._account.name}", classes="modal-title")
            yield Static(f"目录：{self._account.dir}", classes="modal-subtitle")
            with VerticalScroll(classes="modal-scroll"):
                yield Label("config.toml", classes="section-header")
                yield Static(cfg_text, classes="code-preview", markup=False)
                yield Label("auth.json（密钥与令牌已脱敏）", classes="section-header")
                yield Static(auth_text, classes="code-preview", markup=False)
                yield Static("", id="viewer-msg", classes="field-hint")
            with Horizontal(classes="modal-footer"):
                yield Button("在文件管理器中打开目录", id="viewer-open-dir")
                yield Button("关闭 (Esc)", id="viewer-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#viewer-close")
    def on_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#viewer-open-dir")
    def on_open_dir(self) -> None:
        ok, msg = MultiCodexBackend.open_directory(self._account.dir)
        self.query_one("#viewer-msg", Static).update(msg if ok else f"失败：{msg}")


class DoctorModal(ModalScreen[None]):
    """可视化展示 multi-codex doctor 环境体检报告。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, report: DoctorReport) -> None:
        super().__init__()
        self._report = report

    def compose(self) -> ComposeResult:
        lines: list[str] = []
        if self._report.raw_error:
            lines.append(f"[bold #f85149]体检运行失败：[/]{self._report.raw_error}")
            if "WinError 5" in self._report.raw_error or "拒绝访问" in self._report.raw_error:
                lines.extend(
                    [
                        "",
                        "[bold #f0b72f]检测到 Windows 目录权限拒绝（WinError 5）：[/]",
                        "请在管理员 PowerShell 中恢复 ~/.cx 目录权限：",
                        '  takeown /F C:\\Users\\<用户>\\.cx && icacls C:\\Users\\<用户>\\.cx /inheritance:e /grant "<用户名>:(OI)(CI)F"',
                    ]
                )
        else:
            badge_map = {
                "ok": "[bold #3fb950] OK [/]",
                "warn": "[bold #f0b72f]WARN[/]",
                "fail": "[bold #f85149]FAIL[/]",
            }
            for item in self._report.checks:
                badge = badge_map.get(item.status, item.status.upper())
                lines.append(f"{badge}  [bold]{item.id:<14}[/]  {item.message}")
                if item.hint:
                    lines.append(f"      [dim]修复建议:[/] [#58a6ff]{item.hint}[/]")
                for detail in item.details:
                    lines.append(f"      [dim]• {detail}[/]")

        with Vertical(classes="modal-card wide"):
            yield Label("环境体检报告（multi-codex doctor）", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static("\n".join(lines) if lines else "无检查项")
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="doc-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#doc-close")
    def on_close(self) -> None:
        self.dismiss(None)


class UsageModal(ModalScreen[None]):
    """查看订阅额度用量（支持本地快照与 --live 实时查询）。"""

    BINDINGS = [("escape", "close", "关闭")]

    def __init__(self, backend: MultiCodexBackend, selected_name: Optional[str]) -> None:
        super().__init__()
        self._backend = backend
        self._selected_name = selected_name

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-card wide"):
            yield Label("额度用量查询（multi-codex usage）", classes="modal-title")
            with Horizontal(classes="form-row"):
                yield Button("刷新本地快照", id="usage-local")
                yield Button("实时查询全部 (--live)", id="usage-live-all", variant="primary")
                if self._selected_name:
                    yield Button(f"实时查询 {self._selected_name}", id="usage-live-one", variant="success")
            with VerticalScroll(classes="modal-scroll"):
                yield Static("正在加载本地额度快照...", id="usage-output", classes="code-preview", markup=False)
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="usage-close", variant="primary")

    def on_mount(self) -> None:
        self._fetch_usage(None, live=False)

    @work(thread=True, exclusive=True)
    def _fetch_usage(self, name: Optional[str], *, live: bool) -> None:
        res = self._backend.get_usage_text(name=name, live=live)
        text = (res.stdout or "") + (("\n" + res.stderr) if res.stderr.strip() else "")
        body = f"$ {res.display_command}\n\n{text.strip() or '（无输出）'}"
        self.app.call_from_thread(self._update_output, body)

    def _update_output(self, body: str) -> None:
        if self.is_mounted:
            self.query_one("#usage-output", Static).update(body)

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def on_press(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "usage-close":
            self.dismiss(None)
        elif bid == "usage-local":
            self.query_one("#usage-output", Static).update("正在读取本地快照...")
            self._fetch_usage(None, live=False)
        elif bid == "usage-live-all":
            self.query_one("#usage-output", Static).update("正在调用 multi-codex usage --live（可能需要数秒）...")
            self._fetch_usage(None, live=True)
        elif bid == "usage-live-one" and self._selected_name:
            self.query_one("#usage-output", Static).update(f"正在实时查询 {self._selected_name} 额度...")
            self._fetch_usage(self._selected_name, live=True)


class ManageAccountModal(ModalScreen[Optional[ManageActionResult]]):
    """集中管理低频运维操作：改名、网络检查、迁移默认目录、移除账号与撤销迁移。"""

    BINDINGS = [("escape", "cancel", "取消")]

    def __init__(self, selected: Optional[AccountInfo], default_migrated: bool) -> None:
        super().__init__()
        self._selected = selected
        self._default_migrated = default_migrated

    def compose(self) -> ComposeResult:
        sel_name = self._selected.name if self._selected else ""
        with Vertical(classes="modal-card wide"):
            yield Label(f"账号管理与运维{f' · 当前选中: {sel_name}' if sel_name else ''}", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                if self._selected:
                    yield Label("1. 账号改名（rename，保留目录与登录态）", classes="section-header")
                    with Horizontal(classes="form-row"):
                        with Vertical(classes="form-col"):
                            yield Input(placeholder="输入新名称", id="mg-new-name")
                        yield Button("执行改名", id="mg-btn-rename", variant="primary")

                    yield Label("2. 启动前网络检查（netcheck，仅对 CLI 启动器生效）", classes="section-header")
                    with Horizontal(classes="form-row"):
                        yield Select(
                            [
                                ("仅立即诊断当前设置", "check"),
                                ("关闭 (off)", "off"),
                                ("基础端口检查 (basic)", "basic"),
                                ("严格出口国家检查 (strict)", "strict"),
                            ],
                            value="check",
                            allow_blank=False,
                            id="mg-net-level",
                        )
                        yield Input(value="US", placeholder="国家码如 US", id="mg-net-country")
                        yield Button("应用 / 检查", id="mg-btn-netcheck")

                yield Label("3. 迁移默认 ~/.codex 为受管账号（migrate-default）", classes="section-header")
                yield Static(
                    "若 ~/.codex 还是普通真实目录，需先关闭 Codex 后执行一次迁移，之后即可自由一键切号。",
                    classes="field-hint",
                )
                with Horizontal(classes="form-row"):
                    with Vertical(classes="form-col"):
                        yield Input(placeholder="账号名（留空自动取邮箱，如 main）", id="mg-migrate-name")
                    yield Button("执行迁移", id="mg-btn-migrate", variant="primary")

                if self._selected:
                    with Vertical(classes="danger-zone"):
                        yield Label("4. 注销与还原（谨慎操作）", classes="section-header")
                        yield Static(
                            f"移除账号仅删除配置登记与启动脚本，本地目录 {self._selected.dir} 会完整保留。",
                            classes="field-hint",
                        )
                        with Horizontal(classes="form-row"):
                            yield Button(f"注销移除 {sel_name}", id="mg-btn-remove", variant="error")
                            if self._selected.is_default and self._default_migrated:
                                yield Button(f"撤销迁移 (restore {sel_name})", id="mg-btn-restore", variant="warning")

                yield Static("", id="form-error")
            with Horizontal(classes="modal-footer"):
                yield Button("关闭 (Esc)", id="mg-cancel")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed)
    def handle_buttons(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        err = self.query_one("#form-error", Static)
        if bid == "mg-cancel":
            self.dismiss(None)
        elif bid == "mg-btn-rename" and self._selected:
            new_name = self.query_one("#mg-new-name", Input).value.strip()
            bad = validate_account_name(new_name)
            if bad:
                err.update(bad)
                return
            self.dismiss(ManageActionResult("rename", {"old_name": self._selected.name, "new_name": new_name}))
        elif bid == "mg-btn-netcheck" and self._selected:
            level = str(self.query_one("#mg-net-level", Select).value)
            country = self.query_one("#mg-net-country", Input).value.strip() or "US"
            self.dismiss(
                ManageActionResult(
                    "netcheck",
                    {
                        "name": self._selected.name,
                        "level": None if level == "check" else level,
                        "country": country,
                    },
                )
            )
        elif bid == "mg-btn-migrate":
            mig_name = self.query_one("#mg-migrate-name", Input).value.strip()
            if mig_name:
                bad = validate_account_name(mig_name)
                if bad:
                    err.update(bad)
                    return
            self.dismiss(ManageActionResult("migrate", {"name": mig_name or None}))
        elif bid == "mg-btn-remove" and self._selected:
            self.dismiss(ManageActionResult("remove", {"name": self._selected.name}))
        elif bid == "mg-btn-restore" and self._selected:
            self.dismiss(ManageActionResult("restore", {"name": self._selected.name}))
