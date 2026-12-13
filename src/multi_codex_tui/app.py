"""mcx v0.3 主界面：主从双栏现代工作台（支持鼠标点击、滚轮与精简 7 键底栏，80x24 窄屏无截断）。"""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Optional

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Footer, Label, Static

from . import __version__
from .backend import (
    AccountInfo,
    CommandResult,
    DashboardSnapshot,
    MultiCodexBackend,
    detect_codex_processes,
    stop_codex_processes,
)
from .desktop import (
    DesktopAppInfo,
    detect_desktop_app,
    launch_desktop_standard,
    launch_windows_isolated_desktop,
)
from .modals import (
    ApiModalResult,
    ApiProviderModal,
    BusySwitchModal,
    ConfigViewerModal,
    ConfirmModal,
    DesktopLaunchChoice,
    DesktopLaunchModal,
    DoctorModal,
    HandoffModal,
    HandoffModalResult,
    InstallIdModal,
    LogViewerModal,
    ManageAccountModal,
    ManageActionResult,
    NewAccountModal,
    NewAccountResult,
    ProxyModal,
    ToolboxModal,
    UpdateModal,
    UsageModal,
)
from .providers import ProbeResult, probe_provider, read_stored_api_key
from .updater import UpdateCheckResult, UpdateRunResult, check_for_updates

_MARKUP_RE = re.compile(r"\[[^\]]+\]")


def _strip_markup(text: str) -> str:
    return _MARKUP_RE.sub("", text).strip()


def _format_relative_time(iso_utc: Optional[str]) -> str:
    if not iso_utc:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        delta = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
        if delta < 60:
            return f"{delta}s前"
        if delta < 3600:
            return f"{delta // 60}m前"
        if delta < 86400:
            return f"{delta // 3600}h前"
        return f"{delta // 86400}d前"
    except ValueError:
        return iso_utc[:10]


def _shorten_path(path: str) -> str:
    home = str(MultiCodexBackend()._home_dir)
    if path.startswith(home):
        return "~" + path[len(home) :]
    return path


class MultiCodexApp(App[None]):
    """Codex 特供版 CC-Switch 终端工作台（mcx）。"""

    CSS_PATH = "styles.tcss"
    TITLE = "MCX · Codex Switcher"

    # 底栏只展示 7 个核心高频快捷键，确保 80 列窄终端也 100% 完整展示；其余单键直达全部后台保留
    BINDINGS = [
        Binding("enter", "switch_default", "切号", show=True),
        Binding("g", "launch_desktop", "桌面端", show=True),
        Binding("h", "open_handoff", "接力", show=True),
        Binding("i", "import_api", "导API", show=True),
        Binding("o", "open_toolbox", "工具箱", show=True),
        Binding("r", "refresh", "刷新", show=True),
        Binding("q", "quit", "退出", show=True),
        # 进阶直达快捷键（隐藏于底栏，均可在工具箱 [o] 鼠标点选）
        Binding("e", "edit_api", "编辑API", show=False),
        Binding("t", "probe_selected", "测速", show=False),
        Binding("a", "new_account", "新建订阅号", show=False),
        Binding("l", "login_selected", "登录", show=False),
        Binding("p", "proxy_selected", "代理", show=False),
        Binding("x", "show_ids", "ID对比", show=False),
        Binding("v", "view_config", "看配置", show=False),
        Binding("u", "show_usage", "额度", show=False),
        Binding("m", "manage_account", "管理", show=False),
        Binding("d", "show_doctor", "体检", show=False),
        Binding("k", "stop_processes", "关进程", show=False),
        Binding("c", "run_cli", "启CLI", show=False),
        Binding("L", "show_logs", "完整日志", show=False),
    ]

    def __init__(self, backend: Optional[MultiCodexBackend] = None) -> None:
        super().__init__()
        self.backend = backend or MultiCodexBackend()
        self.snapshot: Optional[DashboardSnapshot] = None
        self.desktop_info: Optional[DesktopAppInfo] = None
        self.update_info: Optional[UpdateCheckResult] = None
        self.selected_account_name: Optional[str] = None
        self._probe_cache: dict[str, ProbeResult] = {}
        self._log_entries: list[str] = []
        self._last_click_name: Optional[str] = None
        self._last_click_ts: float = 0.0

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Label(f"MCX v{__version__}", id="brand-title")
            yield Static("· 加载中...", id="default-summary")
            yield Button("⬆ 更新", id="update-badge")
            yield Static("...", id="platform-badge")
            yield Button("● 检测中", id="process-badge")

        yield Static("", id="warning-banner")

        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                yield Static("账号与渠道", id="sidebar-header")
                yield DataTable(id="accounts-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(id="sidebar-actions"):
                    yield Button("+ 导入 API", id="act-import-api", variant="primary")
                    yield Button("+ 订阅号", id="act-add")

            with Vertical(id="detail-pane"):
                yield Static("请选择左侧账号或 API 渠道", id="detail-header")
                with VerticalScroll(id="detail-scroll"):
                    yield Static("", id="detail-body")
                with Vertical(id="detail-actions"):
                    with Horizontal(classes="detail-btn-row"):
                        yield Button("设为默认", id="act-use", variant="success")
                        yield Button("启桌面端", id="act-desktop", variant="primary")
                        yield Button("任务接力", id="act-handoff", variant="primary")
                    with Horizontal(classes="detail-btn-row"):
                        yield Button("编辑配置", id="act-ctx-1")
                        yield Button("测速/模型", id="act-ctx-2")
                        yield Button("工具箱 ▾", id="act-toolbox")
                yield Button("▸ 就绪 · 点此查看完整日志", id="log-strip")

        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#accounts-table", DataTable)
        table.add_columns("名称", "类型", "状态")
        self._log("[#58a6ff]MCX 就绪[/]：所有操作底层调用 multi-codex，密码与 Token 自动脱敏。")
        self.action_refresh()
        self._detect_desktop_worker()
        self._check_update_bg_worker()

    @work(thread=True)
    def _detect_desktop_worker(self) -> None:
        info = detect_desktop_app()
        self.call_from_thread(self._apply_desktop_info, info)

    def _apply_desktop_info(self, info: DesktopAppInfo) -> None:
        self.desktop_info = info
        if info.available:
            self._log(f"[dim]检测到桌面端：[/]{info.summary}")

    @work(thread=True)
    def _check_update_bg_worker(self) -> None:
        info = check_for_updates(timeout=4.0)
        self.call_from_thread(self._apply_update_info, info)

    def _apply_update_info(self, info: UpdateCheckResult) -> None:
        self.update_info = info
        if not self.is_mounted:
            return
        badge = self.query_one("#update-badge", Button)
        badge.remove_class("visible")
        if info.ok and info.has_update:
            label = f"⬆ v{info.remote_version}" if info.remote_version else "⬆ 新版本"
            badge.label = label
            badge.add_class("visible")
            self._log(f"[bold #3fb950]⬆ {info.reason}[/]（点顶栏或工具箱即可一键更新）")

    # -------------------- 日志与工具 --------------------

    def _log(self, message: str) -> None:
        self._log_entries.append(message)
        if len(self._log_entries) > 200:
            self._log_entries = self._log_entries[-200:]
        if self.is_mounted:
            plain = _strip_markup(message)
            if len(plain) > 64:
                plain = plain[:63] + "…"
            self.query_one("#log-strip", Button).label = f"▸ {plain}  (日志)"

    def _log_cmd(self, res: CommandResult) -> None:
        icon = "[bold #3fb950]✓[/]" if res.ok else "[bold #f85149]✗[/]"
        self._log(f"[dim]$[/] [#79c0ff]{res.display_command}[/]  {icon} {res.summary_text}")

    def _selected_account(self) -> Optional[AccountInfo]:
        if not self.snapshot or not self.selected_account_name:
            return None
        return self.snapshot.get_account(self.selected_account_name)

    def _require_selected(self) -> Optional[AccountInfo]:
        acc = self._selected_account()
        if acc is None:
            self.notify("请先在左侧列表选择一个账号或 API 渠道", severity="warning")
        return acc

    # -------------------- 刷新与渲染 --------------------

    def action_refresh(self) -> None:
        self._load_snapshot_worker()

    @work(thread=True, exclusive=True)
    def _load_snapshot_worker(self) -> None:
        snap = self.backend.load_snapshot(check_processes=True)
        self.call_from_thread(self._apply_snapshot, snap)

    def _apply_snapshot(self, snap: DashboardSnapshot) -> None:
        if not self.is_mounted:
            return
        self.snapshot = snap

        # 顶栏平台与进程状态胶囊
        self.query_one("#platform-badge", Static).update(snap.platform_name)
        proc_btn = self.query_one("#process-badge", Button)
        proc_btn.remove_class("idle", "busy")
        if snap.processes:
            proc_btn.add_class("busy")
            proc_btn.label = f"● Codex({len(snap.processes)}) ×"
        else:
            proc_btn.add_class("idle")
            proc_btn.label = "● 空闲"

        # 顶栏极简默认账号摘要（控制长度避免折行）
        summary = self.query_one("#default-summary", Static)
        if snap.raw_error:
            summary.update(f"· [bold #f85149]加载失败[/] {snap.raw_error[:40]}")
        elif snap.default_account:
            acc = snap.get_account(snap.default_account)
            if acc:
                tag = "[#58a6ff]API[/]" if acc.kind == "api" else "[#3fb950]订阅号[/]"
                id_tag = f"ID:{acc.short_install_id}" if acc.installation_id else "ID:未生成"
                summary.update(f"· 默认 [bold #ffffff]{acc.name}[/] · {tag} · [dim]{id_tag}[/]")
            else:
                summary.update(f"· 默认 [bold]{snap.default_account}[/]")
        else:
            summary.update("· [bold #f0b72f]未迁移 (~/.codex)[/]")

        # 预警条
        banner = self.query_one("#warning-banner", Static)
        banner.remove_class("visible", "severe")
        if snap.warnings:
            banner.add_class("visible")
            if snap.id_conflicts or any(a.permission_denied for a in snap.accounts):
                banner.add_class("severe")
            banner.update("⚠ " + "  |  ".join(snap.warnings))
        else:
            banner.update("")

        # 左栏极简 3 列表格
        self.query_one("#sidebar-header", Static).update(f"账号与渠道 ({len(snap.accounts)})  [dim]双击切号[/]")
        table = self.query_one("#accounts-table", DataTable)
        prev_name = self.selected_account_name
        table.clear()

        for acc in snap.accounts:
            prefix = "[bold #3fb950]●[/] " if acc.is_default else "  "
            name_cell = f"{prefix}{acc.name}"
            type_cell = "[bold #58a6ff]API[/]" if acc.kind == "api" else "[#3fb950]订阅号[/]"
            status_cell = self._format_compact_status(acc)
            table.add_row(name_cell, type_cell, status_cell, key=acc.name)

        if snap.accounts:
            target_idx = 0
            if prev_name:
                for i, acc in enumerate(snap.accounts):
                    if acc.name == prev_name:
                        target_idx = i
                        break
            table.move_cursor(row=target_idx)
            self.selected_account_name = snap.accounts[target_idx].name
            self._render_detail_pane()
        else:
            self.selected_account_name = None
            self.query_one("#detail-header", Static).update("[bold]暂无账号[/]")
            self.query_one("#detail-body", Static).update("点击左下角「+ 导入 API」或「+ 订阅号」开始使用。")

    def _format_compact_status(self, acc: AccountInfo) -> str:
        if acc.permission_denied:
            return "[bold #f85149]无权限[/]"
        if acc.dir_status != "ok":
            return f"[#f0b72f]{acc.dir_status}[/]"
        probe = self._probe_cache.get(acc.name)
        if probe is not None:
            return f"[#3fb950]{probe.latency_ms}ms[/]" if probe.ok else "[#f85149]不通[/]"
        if acc.kind == "api":
            return "[#3fb950]已就绪[/]" if acc.provider.has_api_key else "[#f0b72f]缺Key[/]"
        if acc.login_type == "chatgpt":
            rel = _format_relative_time(acc.last_used)
            return f"[#3fb950]ok[/] [dim]{rel}[/]"
        if acc.login_type == "logged-out":
            return "[#f0b72f]未登录[/]"
        return acc.login_type

    def _render_detail_pane(self) -> None:
        acc = self._selected_account()
        if not acc:
            return

        # 1. 右栏标题头
        type_badge = "[bold #58a6ff]API 渠道[/]" if acc.kind == "api" else "[bold #3fb950]ChatGPT 订阅号[/]"
        def_badge = "  [bold #3fb950]● 当前默认[/]" if acc.is_default else "  [dim]○ 非默认[/]"
        self.query_one("#detail-header", Static).update(
            f"[bold #ffffff]{acc.name}[/]   {type_badge}{def_badge}"
        )

        # 2. 对齐键值详情列表
        rows: list[tuple[str, str]] = []
        p = acc.provider
        if acc.kind == "api":
            rows.append(("Endpoint", p.base_url or "https://api.openai.com/v1（官方）"))
            model_text = p.model or "（沿用默认）"
            if p.reasoning_effort:
                model_text += f"  [dim]· 推理: {p.reasoning_effort}[/]"
            if p.review_model:
                model_text += f"  [dim]· 审查: {p.review_model}[/]"
            rows.append(("模型", model_text))
            if p.auth_mode == "auth_json":
                auth_desc = "auth.json（三端通用）"
            elif p.auth_mode == "bearer_token":
                auth_desc = "bearer_token（config.toml）"
            else:
                auth_desc = f"env_key ({p.env_key_name})"
            key_desc = p.masked_api_key or "[#f0b72f]未设置[/]"
            rows.append(("认证 / Key", f"{auth_desc}  ·  {key_desc}"))
            proto_parts = [p.wire_api or "responses"]
            if p.http_headers:
                proto_parts.append(f"{len(p.http_headers)} 个自定义头")
            if p.model_catalog_url:
                proto_parts.append("自定义目录")
            rows.append(("协议 / 扩展", "  ·  ".join(proto_parts)))
            probe = self._probe_cache.get(acc.name)
            if probe is not None:
                if probe.ok:
                    rows.append(("最近测速", f"[#3fb950]✓ {probe.latency_ms} ms（{len(probe.models)} 个模型）[/]"))
                else:
                    rows.append(("最近测速", f"[#f85149]✗ {probe.error}[/]"))
        else:
            email_val = acc.email or ("[dim]（钥匙串存储）[/]" if acc.login_type == "keyring" else "[#f0b72f]未登录[/]")
            rows.append(("登录邮箱", email_val))
            rows.append(("订阅套餐", acc.plan or "-"))
            if p.model or p.review_model:
                m_parts = [x for x in (p.model, f"推理:{p.reasoning_effort}" if p.reasoning_effort else "", f"审查:{p.review_model}" if p.review_model else "") if x]
                rows.append(("模型配置", "  ·  ".join(m_parts)))
            rows.append(("最近使用", _format_relative_time(acc.last_used)))

        # 汇总已配置的策略/安全/特性（仅当实际设置过时展示，保持清爽）
        policy_parts: list[str] = []
        if p.web_search:
            policy_parts.append(f"web_search={p.web_search}")
        if p.service_tier:
            policy_parts.append(f"tier={p.service_tier}")
        if p.sandbox_mode:
            policy_parts.append(f"sandbox={p.sandbox_mode}")
        if p.approval_policy:
            policy_parts.append(f"approval={p.approval_policy}")
        if p.sandbox_network_access is not None:
            policy_parts.append(f"net={'on' if p.sandbox_network_access else 'off'}")
        if p.windows_sandbox:
            policy_parts.append(f"win_sb={p.windows_sandbox}")
        if policy_parts:
            rows.append(("策略 / 沙箱", "  ·  ".join(policy_parts)))

        if p.enabled_features:
            feat_preview = ", ".join(p.enabled_features[:4])
            if len(p.enabled_features) > 4:
                feat_preview += f" +{len(p.enabled_features) - 4}"
            rows.append(("Features", f"[#58a6ff]{feat_preview}[/]"))

        proxy_val = "inherit（沿用系统）" if acc.proxy == "inherit" else ("off（直连）" if acc.proxy == "off" else acc.proxy)
        rows.append(("代理", proxy_val))

        if acc.installation_id:
            if acc.installation_id_conflicts:
                id_val = f"[bold #f85149]{acc.installation_id[:13]}… ⚠ 与 {', '.join(acc.installation_id_conflicts)} 相同[/]"
            else:
                id_val = f"[#3fb950]{acc.installation_id[:18]}… ✓ 唯一独立[/]"
        elif acc.permission_denied or acc.installation_id_error == "permission_denied":
            id_val = "[bold #f85149]权限拒绝（请先修复 ~/.cx 目录权限）[/]"
        else:
            id_val = "[dim]未生成（首次登录后自动生成独立 UUID）[/]"
        rows.append(("Install ID", id_val))
        rows.append(("目录", f"[dim]{_shorten_path(acc.dir)}[/]"))

        body_lines = [f"[dim]{label:<10}[/]  {val}" for label, val in rows]
        self.query_one("#detail-body", Static).update("\n".join(body_lines))

        # 3. 更新上下文操作按钮文案
        use_btn = self.query_one("#act-use", Button)
        use_btn.label = "已是默认 ✓" if acc.is_default else "设为默认"
        use_btn.disabled = acc.is_default

        ctx1 = self.query_one("#act-ctx-1", Button)
        ctx2 = self.query_one("#act-ctx-2", Button)
        if acc.kind == "api":
            ctx1.label = "编辑配置"
            ctx2.label = "测速/模型"
        else:
            ctx1.label = "登录账号"
            ctx2.label = "查看额度"

    # -------------------- 表格与按钮事件 --------------------

    @on(DataTable.RowHighlighted, "#accounts-table")
    def on_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value is not None:
            self.selected_account_name = str(event.row_key.value)
            self._render_detail_pane()

    @on(DataTable.RowSelected, "#accounts-table")
    def on_row_selected(self, event: DataTable.RowSelected) -> None:
        if not event.row_key or event.row_key.value is None:
            return
        clicked_name = str(event.row_key.value)
        self.selected_account_name = clicked_name
        self._render_detail_pane()

        now = time.monotonic()
        if self._last_click_name == clicked_name and (now - self._last_click_ts) <= 0.6:
            self._last_click_name = None
            self.action_switch_default()
        else:
            self._last_click_name = clicked_name
            self._last_click_ts = now

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "act-ctx-1":
            acc = self._selected_account()
            if acc and acc.kind == "api":
                self.action_edit_api()
            else:
                self.action_login_selected()
            return
        if bid == "act-ctx-2":
            acc = self._selected_account()
            if acc and acc.kind == "api":
                self.action_probe_selected()
            else:
                self.action_show_usage()
            return

        mapping = {
            "process-badge": self.action_stop_processes,
            "update-badge": self.action_open_update,
            "act-use": self.action_switch_default,
            "act-desktop": self.action_launch_desktop,
            "act-handoff": self.action_open_handoff,
            "act-import-api": self.action_import_api,
            "act-add": self.action_new_account,
            "act-toolbox": self.action_open_toolbox,
            "log-strip": self.action_show_logs,
        }
        handler = mapping.get(bid)
        if handler:
            handler()

    # -------------------- 工具箱与日志 --------------------

    def action_open_toolbox(self) -> None:
        selected = self._selected_account()

        def _after_toolbox(action_key: Optional[str]) -> None:
            if not action_key:
                return
            dispatch = {
                "edit_api": self.action_edit_api,
                "proxy": self.action_proxy_selected,
                "ids": self.action_show_ids,
                "config": self.action_view_config,
                "usage": self.action_show_usage,
                "doctor": self.action_show_doctor,
                "login": self.action_login_selected,
                "run_cli": self.action_run_cli,
                "manage": self.action_manage_account,
                "kill": self.action_stop_processes,
                "logs": self.action_show_logs,
                "open_dir": self._open_selected_dir,
                "update": self.action_open_update,
            }
            fn = dispatch.get(action_key)
            if fn:
                fn()

        self.push_screen(ToolboxModal(selected), _after_toolbox)

    def _open_selected_dir(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        ok, msg = MultiCodexBackend.open_directory(acc.dir)
        self.notify(msg, severity="information" if ok else "error")

    def action_show_logs(self) -> None:
        self.push_screen(LogViewerModal(self._log_entries))

    def action_open_update(self) -> None:
        def _after_update(res: Optional[UpdateRunResult]) -> None:
            if res is None:
                return
            if res.ok:
                self._log(f"[bold #3fb950]✓ 更新：{res.message}[/]")
                self.notify(res.message, severity="information")
                if res.deferred_exit:
                    # Windows 非可编辑模式：主动退出释放 mcx.exe 锁，让延迟窗口完成覆盖安装
                    self.exit()
            else:
                self._log(f"[bold #f85149]✗ 更新失败：{res.message}[/]")
                self.notify(res.message, severity="error")

        self.push_screen(UpdateModal(self.update_info), _after_update)

    # -------------------- 核心业务动作 --------------------

    def action_switch_default(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.is_default:
            self.notify(f"{acc.name} 已经是当前默认账号", severity="information")
            return
        if acc.permission_denied:
            self.notify(f"{acc.name} 目录权限受限，请先按顶部提示修复权限后再切换", severity="error")
            return
        self._prepare_switch_worker(acc.name, launch_desktop_mode=None)

    def action_launch_desktop(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.permission_denied:
            self.notify(f"{acc.name} 目录权限受限，无法启动桌面端", severity="error")
            return
        info = self.desktop_info or detect_desktop_app()
        self.desktop_info = info

        def _after_choice(choice: Optional[DesktopLaunchChoice]) -> None:
            if choice is None:
                return
            if choice.mode == "isolated":
                self._launch_isolated_desktop_worker(acc)
            else:
                if info.platform_kind == "macos" or acc.is_default:
                    self._launch_standard_desktop_worker(acc.name)
                else:
                    self._prepare_switch_worker(acc.name, launch_desktop_mode="standard")

        self.push_screen(DesktopLaunchModal(acc, info), _after_choice)

    @work(thread=True)
    def _launch_standard_desktop_worker(self, account_name: str) -> None:
        info = self.desktop_info or detect_desktop_app()
        ok, msg = launch_desktop_standard(info, multi_codex_cli=self.backend.cli_path, account_name=account_name)
        self.call_from_thread(self._finish_desktop_launch, ok, msg)

    @work(thread=True)
    def _launch_isolated_desktop_worker(self, acc: AccountInfo) -> None:
        info = self.desktop_info or detect_desktop_app()
        root = self.snapshot.root if self.snapshot else str(self.backend._home_dir / ".cx")
        ok, msg = launch_windows_isolated_desktop(
            info,
            account_name=acc.name,
            account_dir=acc.dir,
            root_dir=root,
        )
        self.call_from_thread(self._finish_desktop_launch, ok, msg)

    def _finish_desktop_launch(self, ok: bool, msg: str) -> None:
        if ok:
            self._log(f"[bold #3fb950]✓ {msg}[/]")
            self.notify(msg, severity="information")
        else:
            self._log(f"[bold #f85149]✗ {msg}[/]")
            self.notify(msg, severity="error")
        self.action_refresh()

    def action_open_handoff(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.permission_denied:
            self.notify(f"{acc.name} 目录权限受限，无法读取 sessions/", severity="error")
            return
        all_accs = self.snapshot.accounts if self.snapshot else [acc]
        desk_ok = bool(self.desktop_info and self.desktop_info.available)
        is_win_msix = bool(self.desktop_info and self.desktop_info.platform_kind == "windows_msix")

        def _after_handoff(res: Optional[HandoffModalResult]) -> None:
            if res is None:
                return
            self._log(f"[bold #3fb950]✓ 任务接力：{res.message}[/]")
            if res.switch_target:
                self.notify(f"{res.message}，正在切换到 {res.switch_target}...", severity="information")
                self._prepare_switch_worker(res.switch_target, launch_desktop_mode=res.launch_desktop_mode)
            else:
                self.notify(f"{res.message}（切号后开新对话直接 Ctrl+V 粘贴）", severity="information")

        self.push_screen(HandoffModal(acc, all_accs, desk_ok, is_windows_msix=is_win_msix), _after_handoff)

    @work(thread=True)
    def _prepare_switch_worker(self, target_name: str, *, launch_desktop_mode: Optional[str] = None) -> None:
        procs = detect_codex_processes()
        self.call_from_thread(self._continue_switch, target_name, procs, launch_desktop_mode)

    def _continue_switch(self, target_name: str, procs: list, launch_desktop_mode: Optional[str]) -> None:
        if procs:
            def _after_busy_choice(choice: Optional[str]) -> None:
                if choice == "kill_and_switch":
                    self._kill_and_switch_worker(target_name, procs, launch_desktop_mode=launch_desktop_mode)
                elif choice == "skip":
                    self._execute_switch_worker(
                        target_name,
                        skip_process_check=True,
                        launch_desktop_mode=launch_desktop_mode,
                    )

            self.push_screen(BusySwitchModal(target_name, procs), _after_busy_choice)
        else:
            self._execute_switch_worker(
                target_name,
                skip_process_check=False,
                launch_desktop_mode=launch_desktop_mode,
            )

    @work(thread=True)
    def _kill_and_switch_worker(
        self,
        target_name: str,
        procs: list,
        *,
        launch_desktop_mode: Optional[str],
    ) -> None:
        stopped, errs = stop_codex_processes(procs)
        if stopped:
            self.call_from_thread(self._log, f"[#f0b72f]已关闭进程 PID: {', '.join(map(str, stopped))}[/]")
        if errs:
            self.call_from_thread(self._log, f"[#f85149]部分进程关闭失败: {'; '.join(errs)}[/]")
        res = self.backend.use_account(target_name, skip_process_check=False)
        self.call_from_thread(self._finish_switch, target_name, res, launch_desktop_mode)

    @work(thread=True)
    def _execute_switch_worker(
        self,
        target_name: str,
        *,
        skip_process_check: bool,
        launch_desktop_mode: Optional[str],
    ) -> None:
        res = self.backend.use_account(target_name, skip_process_check=skip_process_check)
        self.call_from_thread(self._finish_switch, target_name, res, launch_desktop_mode)

    def _finish_switch(
        self,
        target_name: str,
        res: CommandResult,
        launch_desktop_mode: Optional[str] = None,
    ) -> None:
        self._log_cmd(res)
        if res.ok:
            self.selected_account_name = target_name
            if launch_desktop_mode == "isolated" and self.snapshot:
                target_acc = self.snapshot.get_account(target_name)
                if target_acc:
                    self.notify(f"已切换到 {target_name}，正在以双目录隔离模式启动桌面端...", severity="information")
                    self._launch_isolated_desktop_worker(target_acc)
                    return
            if launch_desktop_mode in ("standard", "isolated"):
                self.notify(f"已切换到 {target_name}，正在拉起 Codex 桌面端...", severity="information")
                self._launch_standard_desktop_worker(target_name)
                return
            self.notify(f"已切换默认账号为 {target_name}，按 [g] 可直接启动桌面端", severity="information")
        else:
            self.notify(f"切号失败：{res.summary_text}", severity="error")
        self.action_refresh()

    def action_import_api(self) -> None:
        existing = self.snapshot.accounts if self.snapshot else []

        def _after_modal(result: Optional[ApiModalResult]) -> None:
            if result is None:
                return
            self._save_api_worker(result, is_edit=False, existing_dir=None)

        self.push_screen(ApiProviderModal(existing_accounts=existing, editing_account=None), _after_modal)

    def action_edit_api(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.permission_denied:
            self.notify(f"{acc.name} 目录无读写权限，请先修复权限", severity="error")
            return
        existing = self.snapshot.accounts if self.snapshot else []

        def _after_modal(result: Optional[ApiModalResult]) -> None:
            if result is None:
                return
            self._save_api_worker(result, is_edit=True, existing_dir=acc.dir)

        self.push_screen(ApiProviderModal(existing_accounts=existing, editing_account=acc), _after_modal)

    @work(thread=True)
    def _save_api_worker(
        self,
        result: ApiModalResult,
        *,
        is_edit: bool,
        existing_dir: Optional[str],
    ) -> None:
        source_dir = None
        if not is_edit and result.config.copy_config_from and self.snapshot:
            src_acc = self.snapshot.get_account(result.config.copy_config_from)
            if src_acc:
                source_dir = src_acc.dir

        ok, cmds, message = self.backend.save_api_provider(
            result.config,
            is_edit=is_edit,
            original_name=result.original_name,
            existing_dir=existing_dir,
            source_account_dir=source_dir,
        )
        self.call_from_thread(self._finish_save_api, ok, cmds, message, result)

    def _finish_save_api(
        self,
        ok: bool,
        cmds: list[CommandResult],
        message: str,
        result: ApiModalResult,
    ) -> None:
        for res in cmds:
            self._log_cmd(res)
        if ok:
            if result.original_name and result.original_name != result.config.account_name:
                self._probe_cache.pop(result.original_name, None)
            self.selected_account_name = result.config.account_name
            self._probe_cache.pop(result.config.account_name, None)
            self._log(f"[bold #3fb950]✓ {message}[/]")
            self.notify(message, severity="information")
            self.action_refresh()
            if result.switch_after_save:
                self._prepare_switch_worker(result.config.account_name, launch_desktop_mode=None)
        else:
            self._log(f"[bold #f85149]✗ {message}[/]")
            self.notify(message, severity="error")

    def action_probe_selected(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.kind != "api":
            self.notify(f"{acc.name} 是订阅号，测速仅针对 API 渠道；订阅号请按 [u] 查额度", severity="warning")
            return
        if acc.permission_denied:
            self.notify(f"{acc.name} 目录权限受限，无法读取配置", severity="error")
            return
        self._log(f"[dim]正在测速 API 渠道 {acc.name} ({acc.provider.endpoint_host or 'api.openai.com/v1'})...[/]")
        self._probe_account_worker(acc)

    @work(thread=True)
    def _probe_account_worker(self, acc: AccountInfo) -> None:
        api_key = read_stored_api_key(acc.dir) or ""
        res = probe_provider(
            acc.provider.base_url or "",
            api_key,
            proxy=acc.proxy,
            catalog_url=acc.provider.model_catalog_url,
            extra_headers=acc.provider.http_headers or None,
        )
        self.call_from_thread(self._finish_probe_account, acc.name, res)

    def _finish_probe_account(self, name: str, result: ProbeResult) -> None:
        self._probe_cache[name] = result
        if result.ok:
            preview = ", ".join(result.models[:5]) + ("..." if len(result.models) > 5 else "")
            self._log(
                f"[bold #3fb950]✓ 测速成功[/] {name}: {result.latency_ms} ms (HTTP {result.status_code}), "
                f"模型 {len(result.models)} 个{f' [{preview}]' if preview else ''}"
            )
            self.notify(f"{name} 连通正常：{result.latency_ms} ms（{len(result.models)} 个模型）", severity="information")
        else:
            self._log(f"[bold #f85149]✗ 测速失败[/] {name}: {result.error} ({result.latency_ms} ms)")
            self.notify(f"{name} 测速失败：{result.error}", severity="error")
        if self.snapshot:
            self._apply_snapshot(self.snapshot)

    def action_new_account(self) -> None:
        existing = self.snapshot.accounts if self.snapshot else []

        def _after_new(res: Optional[NewAccountResult]) -> None:
            if res is None:
                return
            self._create_account_worker(res)

        self.push_screen(NewAccountModal(existing), _after_new)

    @work(thread=True)
    def _create_account_worker(self, req: NewAccountResult) -> None:
        res = self.backend.add_account(req.name, proxy=req.proxy, config_from=req.config_from)
        self.call_from_thread(self._finish_create_account, req, res)

    def _finish_create_account(self, req: NewAccountResult, res: CommandResult) -> None:
        self._log_cmd(res)
        if res.ok:
            self.selected_account_name = req.name
            self.notify(f"已创建订阅账号 {req.name}", severity="information")
            self.action_refresh()
            if req.switch_after_create:
                self._prepare_switch_worker(req.name, launch_desktop_mode=None)
        else:
            self.notify(f"创建失败：{res.summary_text}", severity="error")

    def action_proxy_selected(self) -> None:
        acc = self._require_selected()
        if not acc:
            return

        def _after_proxy(new_proxy: Optional[str]) -> None:
            if not new_proxy:
                return
            self._set_proxy_worker(acc.name, new_proxy)

        self.push_screen(ProxyModal(acc), _after_proxy)

    @work(thread=True)
    def _set_proxy_worker(self, name: str, proxy: str) -> None:
        res = self.backend.set_proxy(name, proxy)
        self.call_from_thread(self._finish_generic_cmd, res, f"已更新 {name} 代理为 {proxy}")

    def _finish_generic_cmd(self, res: CommandResult, ok_msg: str) -> None:
        self._log_cmd(res)
        if res.ok:
            self.notify(ok_msg, severity="information")
        else:
            self.notify(f"操作失败：{res.summary_text}", severity="error")
        self.action_refresh()

    def action_show_ids(self) -> None:
        if not self.snapshot:
            return
        self.push_screen(InstallIdModal(self.snapshot.accounts))

    def action_view_config(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        self.push_screen(ConfigViewerModal(acc))

    def action_show_usage(self) -> None:
        self.push_screen(UsageModal(self.backend, self.selected_account_name))

    def action_show_doctor(self) -> None:
        self._log("[dim]正在运行 multi-codex doctor --json...[/]")
        self._doctor_worker()

    @work(thread=True)
    def _doctor_worker(self) -> None:
        report = self.backend.run_doctor()
        self.call_from_thread(self.push_screen, DoctorModal(report))

    def action_stop_processes(self) -> None:
        self._stop_proc_check_worker()

    @work(thread=True)
    def _stop_proc_check_worker(self) -> None:
        procs = detect_codex_processes()
        self.call_from_thread(self._confirm_stop_processes, procs)

    def _confirm_stop_processes(self, procs: list) -> None:
        if not procs:
            self.notify("当前没有检测到运行中的 Codex 或 codex-threadripper 进程", severity="information")
            self.action_refresh()
            return
        tag_map = {"desktop": "桌面端", "threadripper": "监听进程", "codex": "Codex"}
        detail = "\n".join(
            f"  • [{tag_map.get(p.category, 'Codex')}] {p.name} (PID {p.pid}{f' · {p.detail}' if p.detail else ''})"
            for p in procs
        )

        def _after_confirm(choice: Optional[str]) -> None:
            if choice == "stop":
                self._do_stop_processes_worker(procs)

        self.push_screen(
            ConfirmModal(
                "确认关闭占用进程",
                f"即将关闭以下进程（不会影响本界面）：\n\n{detail}",
                [("cancel", "取消", "default"), ("stop", "确认关闭", "error")],
            ),
            _after_confirm,
        )

    @work(thread=True)
    def _do_stop_processes_worker(self, procs: list) -> None:
        stopped, errs = stop_codex_processes(procs)
        self.call_from_thread(self._finish_stop_processes, stopped, errs)

    def _finish_stop_processes(self, stopped: list[int], errs: list[str]) -> None:
        if stopped:
            self._log(f"[#3fb950]✓ 已关闭进程 PID：{', '.join(map(str, stopped))}[/]")
            self.notify(f"已关闭 {len(stopped)} 个 Codex 相关进程", severity="information")
        if errs:
            self._log(f"[#f85149]✗ 部分进程关闭失败：{'; '.join(errs)}[/]")
            self.notify("部分进程关闭失败，请点击右下角查看完整日志", severity="warning")
        self.action_refresh()

    def action_manage_account(self) -> None:
        selected = self._selected_account()
        migrated = self.snapshot.default_migrated if self.snapshot else False

        def _after_manage(res: Optional[ManageActionResult]) -> None:
            if res is None:
                return
            if res.action == "rename":
                self._manage_cmd_worker(
                    lambda: self.backend.rename_account(res.payload["old_name"], res.payload["new_name"]),
                    f"已将 {res.payload['old_name']} 改名为 {res.payload['new_name']}",
                    new_selection=res.payload["new_name"],
                )
            elif res.action == "migrate":
                self._manage_cmd_worker(
                    lambda: self.backend.migrate_default(res.payload.get("name")),
                    "已完成 ~/.codex 迁移",
                )
            elif res.action == "netcheck":
                self._manage_cmd_worker(
                    lambda: self.backend.run_netcheck(
                        res.payload["name"],
                        res.payload.get("level"),
                        country=res.payload.get("country"),
                    ),
                    f"网络检查已执行：{res.payload['name']}",
                )
            elif res.action == "remove":
                name = res.payload["name"]
                self.push_screen(
                    ConfirmModal(
                        f"确认移除账号 {name}？",
                        f"将从 multi-codex 注销 {name} 并删除对应启动命令。\n\n本地账号目录及里面的数据会被完整保留，不会删除文件。",
                        [("cancel", "取消", "default"), ("confirm", "确认移除", "error")],
                    ),
                    lambda ch: self._manage_cmd_worker(
                        lambda: self.backend.remove_account(name),
                        f"已注销账号 {name}（目录已保留）",
                    )
                    if ch == "confirm"
                    else None,
                )
            elif res.action == "restore":
                name = res.payload["name"]
                self.push_screen(
                    ConfirmModal(
                        f"确认撤销迁移并还原 {name} 到 ~/.codex？",
                        f"将删除 ~/.codex 联接并把 {name} 目录移回 ~/.codex，同时注销该受管账号。",
                        [("cancel", "取消", "default"), ("confirm", "确认还原", "warning")],
                    ),
                    lambda ch: self._manage_cmd_worker(
                        lambda: self.backend.restore_account(name),
                        f"已还原 {name} 到 ~/.codex",
                    )
                    if ch == "confirm"
                    else None,
                )

        self.push_screen(ManageAccountModal(selected, migrated), _after_manage)

    @work(thread=True)
    def _manage_cmd_worker(self, fn, ok_msg: str, *, new_selection: Optional[str] = None) -> None:
        res = fn()
        self.call_from_thread(self._finish_manage_cmd, res, ok_msg, new_selection)

    def _finish_manage_cmd(self, res: CommandResult, ok_msg: str, new_selection: Optional[str]) -> None:
        if res.ok and new_selection:
            self.selected_account_name = new_selection
        self._finish_generic_cmd(res, ok_msg)

    def action_login_selected(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        cmd = self.backend.interactive_login_command(acc.name)
        self._run_in_suspended_terminal(cmd, f"multi-codex login {acc.name}")

    def action_run_cli(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        cmd = self.backend.interactive_run_command(acc.name)
        self._run_in_suspended_terminal(cmd, f"multi-codex run {acc.name}")

    def _run_in_suspended_terminal(self, cmd: list[str], display: str) -> None:
        self._log(f"[dim]挂起界面执行：[/][#79c0ff]{display}[/]")
        try:
            with self.suspend():
                print(f"\n[mcx] 正在执行: {display}\n" + "-" * 50)
                proc = subprocess.run(cmd)
                print("-" * 50 + f"\n[mcx] 命令已结束（退出码 {proc.returncode}），按 Enter 返回界面...")
                try:
                    input()
                except EOFError:
                    pass
        except Exception as exc:
            self.notify(f"无法挂起终端运行命令：{exc}", severity="error")
        self.action_refresh()
