"""mcx v0.4 主界面：现代双栏账号工作台（双行账号卡片、筛选搜索、Rich 网格分区详情与动态主操作栏）。"""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Optional

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Footer, Input, Label, ListItem, ListView, Static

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


def _build_account_card_renderable(acc: AccountInfo, probe: Optional[ProbeResult]) -> RenderableType:
    """构建左侧双行账号卡片：第 1 行名称+状态/类型，第 2 行模型/域名或套餐/邮箱。"""
    top = Table.grid(expand=True, padding=(0, 1))
    top.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    top.add_column(justify="right", no_wrap=True)

    title = Text(no_wrap=True, overflow="ellipsis")
    if acc.is_default:
        title.append("● ", style="bold #34d399")
        title.append(acc.name, style="bold #f3f6fc")
    else:
        title.append("○ ", style="#4e5a70")
        title.append(acc.name, style="#d6deeb")

    right = Text(no_wrap=True)
    if acc.permission_denied:
        right.append("无权限", style="bold #f87171")
    elif acc.dir_status != "ok":
        right.append(acc.dir_status, style="#fbbf24")
    elif probe is not None:
        if probe.ok:
            right.append(f"{probe.latency_ms}ms", style="#34d399")
        else:
            right.append("不通", style="#f87171")
    elif acc.kind == "api":
        if acc.provider.has_api_key:
            right.append("就绪", style="#34d399")
        else:
            right.append("缺Key", style="#fbbf24")
    elif acc.login_type == "chatgpt":
        right.append(_format_relative_time(acc.last_used), style="#34d399")
    elif acc.login_type == "logged-out":
        right.append("未登录", style="#fbbf24")
    else:
        right.append(acc.login_type, style="#8b96ab")

    right.append(" · ", style="#3a4559")
    if acc.kind == "api":
        right.append("API", style="bold #7cc0ff")
    else:
        right.append("订阅", style="#34d399")

    top.add_row(title, right)

    sub = Text("  ", no_wrap=True, overflow="ellipsis")
    if acc.kind == "api":
        model_part = acc.provider.model or "默认模型"
        host_part = acc.provider.endpoint_host or "api.openai.com"
        sub.append(f"{model_part} · {host_part}", style="#7c889e")
    else:
        if acc.email:
            prefix = f"{acc.plan} · " if acc.plan else ""
            sub.append(f"{prefix}{acc.email}", style="#7c889e")
        elif acc.login_type == "keyring":
            sub.append("钥匙串已登录", style="#7c889e")
        else:
            sub.append("未登录 · 选中后可一键登录", style="#6b7588")

    return Group(top, sub)


class AccountListItem(ListItem):
    """左侧双行账号/渠道卡片项。"""

    def __init__(self, acc: AccountInfo, probe: Optional[ProbeResult]) -> None:
        super().__init__(Static(_build_account_card_renderable(acc, probe), classes="account-card-body"))
        self.account_name = acc.name
        if acc.is_default:
            self.add_class("is-default")


class AccountListView(ListView):
    """支持 Enter 立即切号、鼠标单击选中/双击切号的账号卡片列表。"""

    BINDINGS = [
        Binding("enter", "select_cursor", "切号", show=True),
        Binding("up", "cursor_up", "上一个", show=False),
        Binding("down", "cursor_down", "下一个", show=False),
    ]

    class ActivateRequested(Message):
        def __init__(self, list_view: "AccountListView", account_name: str) -> None:
            super().__init__()
            self.list_view = list_view
            self.account_name = account_name

        @property
        def control(self) -> "AccountListView":
            return self.list_view

    def action_select_cursor(self) -> None:
        child = self.highlighted_child
        if isinstance(child, AccountListItem):
            self.post_message(self.ActivateRequested(self, child.account_name))


class MultiCodexApp(App[None]):
    """Codex 特供版 CC-Switch 终端工作台（mcx）。"""

    CSS_PATH = "styles.tcss"
    TITLE = "MCX · Codex Switcher"

    # 底栏只展示 7 个核心高频快捷键，确保 84 列窄终端也 100% 完整展示；其余单键直达全部后台保留
    BINDINGS = [
        Binding("enter", "switch_default", "切号", show=True),
        Binding("g", "launch_desktop", "启桌面", show=True),
        Binding("h", "open_handoff", "接力", show=True),
        Binding("i", "import_api", "导API", show=True),
        Binding("slash", "toggle_search", "搜索", show=True),
        Binding("o", "open_toolbox", "工具箱", show=True),
        Binding("q", "quit", "退出", show=True),
        # 进阶直达快捷键（隐藏于底栏，均可在界面或工具箱 [o] 鼠标点选）
        Binding("escape", "close_search", "关闭搜索", show=False),
        Binding("r", "refresh", "刷新", show=False),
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
        self._filter_kind: str = "all"  # "all" | "subscription" | "api"
        self._search_query: str = ""
        self._probe_cache: dict[str, ProbeResult] = {}
        self._log_entries: list[str] = []
        self._last_click_name: Optional[str] = None
        self._last_click_ts: float = 0.0

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Label(f"◆ MCX {__version__}", id="brand-title")
            yield Static("加载中...", id="default-summary")
            yield Button("↑ 更新", id="update-badge")
            yield Button("✓ 隔离", id="isolation-badge")
            yield Button("● 空闲", id="process-badge")

        yield Static("", id="warning-banner", markup=False)

        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                with Horizontal(id="sidebar-filter-row"):
                    yield Button("全部", id="filter-all", classes="filter-pill active")
                    yield Button("订阅", id="filter-sub", classes="filter-pill")
                    yield Button("API", id="filter-api", classes="filter-pill")
                    yield Static("", id="filter-spacer")
                    yield Button("/", id="btn-toggle-search")
                yield Input(placeholder="按名称 / 模型 / 域名 / 邮箱筛选 (Esc 关闭)", id="search-input")
                yield AccountListView(id="accounts-list")
                yield Static("没有匹配的账号或渠道", id="empty-list-hint")
                with Horizontal(id="sidebar-actions"):
                    yield Button("+ 导入 API", id="act-import-api", variant="primary")
                    yield Button("+ 订阅号", id="act-add")

            with Vertical(id="detail-pane"):
                yield Static("请选择左侧账号或 API 渠道", id="detail-header")
                with VerticalScroll(id="detail-scroll"):
                    yield Static("", id="detail-body")
                with Vertical(id="detail-actions"):
                    with Horizontal(id="primary-actions"):
                        yield Button("⚡ 迁移 ~/.codex", id="act-migrate-now", variant="success", classes="hidden")
                        yield Button("⚡ 设为默认", id="act-use", variant="success")
                        yield Button("↗ 启桌面", id="act-desktop", variant="primary")
                        yield Button("⇄ 接力", id="act-handoff")
                        yield Button("▸ 启CLI", id="act-cli", classes="hidden")
                    with Horizontal(id="secondary-actions"):
                        yield Button("改配置", id="act-ctx-1")
                        yield Button("测速", id="act-ctx-2")
                        yield Button("代理", id="act-proxy")
                        yield Button("工具箱", id="act-toolbox")
                yield Button("▸ 就绪 · 点此查看完整日志", id="log-strip")

        yield Footer()

    def on_mount(self) -> None:
        self._log("[#7cc0ff]MCX 就绪[/]：底层全部调用 multi-codex，所有密码与 Token 自动脱敏。")
        self.query_one("#accounts-list", AccountListView).focus()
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
        if self.is_mounted:
            if self._selected_account():
                self._render_detail_pane()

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
            label = f"↑ v{info.remote_version}" if info.remote_version else "↑ 新版本"
            badge.label = label
            badge.add_class("visible")
            self._log(f"[bold #34d399]↑ {info.reason}[/]（点顶栏或工具箱即可一键更新）")

    # -------------------- 日志与工具 --------------------

    def _log(self, message: str) -> None:
        self._log_entries.append(message)
        if len(self._log_entries) > 200:
            self._log_entries = self._log_entries[-200:]
        if self.is_mounted:
            plain = _strip_markup(message)
            if len(plain) > 58:
                plain = plain[:57] + "…"
            self.query_one("#log-strip", Button).label = f"▸ {plain}  · 日志"

    def _log_cmd(self, res: CommandResult) -> None:
        icon = "[bold #34d399]✓[/]" if res.ok else "[bold #f87171]✗[/]"
        self._log(f"[dim]$[/] [#7cc0ff]{res.display_command}[/]  {icon} {res.summary_text}")

    def _selected_account(self) -> Optional[AccountInfo]:
        if not self.snapshot or not self.selected_account_name:
            return None
        return self.snapshot.get_account(self.selected_account_name)

    def _require_selected(self) -> Optional[AccountInfo]:
        acc = self._selected_account()
        if acc is None:
            self.notify("请先在左侧列表选择一个账号或 API 渠道", severity="warning")
        return acc

    def _filtered_accounts(self) -> list[AccountInfo]:
        if not self.snapshot:
            return []
        q = self._search_query.strip().lower()
        items: list[AccountInfo] = []
        for acc in self.snapshot.accounts:
            if self._filter_kind == "api" and acc.kind != "api":
                continue
            if self._filter_kind == "subscription" and acc.kind == "api":
                continue
            if q:
                haystack = " ".join(
                    filter(
                        None,
                        [
                            acc.name,
                            acc.email or "",
                            acc.plan or "",
                            acc.provider.base_url or "",
                            acc.provider.model or "",
                            acc.provider.review_model or "",
                        ],
                    )
                ).lower()
                if q not in haystack:
                    continue
            items.append(acc)
        return items

    # -------------------- 筛选与搜索 --------------------

    def _set_filter_kind(self, kind: str) -> None:
        self._filter_kind = kind
        for bid, target in (("filter-all", "all"), ("filter-sub", "subscription"), ("filter-api", "api")):
            btn = self.query_one(f"#{bid}", Button)
            if kind == target:
                btn.add_class("active")
            else:
                btn.remove_class("active")
        self._rebuild_account_list()

    def action_toggle_search(self) -> None:
        inp = self.query_one("#search-input", Input)
        btn = self.query_one("#btn-toggle-search", Button)
        if inp.has_class("visible"):
            self.action_close_search()
        else:
            inp.add_class("visible")
            btn.add_class("active")
            inp.focus()

    def action_close_search(self) -> None:
        inp = self.query_one("#search-input", Input)
        btn = self.query_one("#btn-toggle-search", Button)
        if inp.has_class("visible") or self._search_query:
            self._search_query = ""
            inp.value = ""
            inp.remove_class("visible")
            btn.remove_class("active")
            self._rebuild_account_list()
            self.query_one("#accounts-list", AccountListView).focus()

    @on(Input.Changed, "#search-input")
    def on_search_changed(self, event: Input.Changed) -> None:
        self._search_query = event.value
        self._rebuild_account_list()

    @on(Input.Submitted, "#search-input")
    def on_search_submitted(self) -> None:
        self.query_one("#accounts-list", AccountListView).focus()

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

        # 顶栏隔离状态胶囊
        iso_btn = self.query_one("#isolation-badge", Button)
        iso_btn.remove_class("ok", "conflict")
        if snap.id_conflicts:
            iso_btn.add_class("conflict")
            iso_btn.label = "! ID冲突"
        else:
            iso_btn.add_class("ok")
            iso_btn.label = "✓ 隔离正常"

        # 顶栏进程状态胶囊
        proc_btn = self.query_one("#process-badge", Button)
        proc_btn.remove_class("idle", "busy")
        if snap.processes:
            proc_btn.add_class("busy")
            proc_btn.label = f"● 占用({len(snap.processes)}) ×"
        else:
            proc_btn.add_class("idle")
            proc_btn.label = "● 空闲"

        # 顶栏极简默认账号摘要
        summary = self.query_one("#default-summary", Static)
        if snap.raw_error:
            summary.update(f"[bold #f87171]加载失败[/] {snap.raw_error[:40]}")
        elif snap.default_account:
            acc = snap.get_account(snap.default_account)
            if acc:
                tag = "[#7cc0ff]API[/]" if acc.kind == "api" else "[#34d399]订阅[/]"
                extra = acc.provider.model if acc.kind == "api" else acc.plan
                extra_txt = f" · [dim]{extra}[/]" if extra else ""
                summary.update(f"[bold #34d399]●[/] [bold #f3f6fc]{acc.name}[/] · {tag}{extra_txt}")
            else:
                summary.update(f"[bold #34d399]●[/] [bold]{snap.default_account}[/]")
        else:
            summary.update("[bold #fbbf24]未迁移 (~/.codex)[/]")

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

        # 筛选计数标签（保持极简紧凑，确保 84 列窄屏不挤出搜索按钮）
        total_cnt = len(snap.accounts)
        api_cnt = sum(1 for a in snap.accounts if a.kind == "api")
        sub_cnt = total_cnt - api_cnt
        self.query_one("#filter-all", Button).label = f"全部 {total_cnt}"
        self.query_one("#filter-sub", Button).label = f"订阅 {sub_cnt}" if sub_cnt else "订阅"
        self.query_one("#filter-api", Button).label = f"API {api_cnt}" if api_cnt else "API"

        self._rebuild_account_list()

    def _rebuild_account_list(self) -> None:
        self._rebuild_account_list_worker()

    @work(exclusive=True, group="rebuild-list")
    async def _rebuild_account_list_worker(self) -> None:
        if not self.is_mounted:
            return
        list_view = self.query_one("#accounts-list", AccountListView)
        empty_hint = self.query_one("#empty-list-hint", Static)
        visible_accs = self._filtered_accounts()
        prev_name = self.selected_account_name

        with list_view.prevent(ListView.Highlighted):
            await list_view.clear()
            if not visible_accs:
                list_view.display = False
                empty_hint.add_class("visible")
                if self.snapshot and self.snapshot.accounts:
                    empty_hint.update("没有匹配的账号或渠道\n按 Esc 清空筛选条件")
                    self.selected_account_name = None
                    self.query_one("#detail-header", Static).update("[bold #f3f6fc]未匹配到账号[/]")
                    self.query_one("#detail-body", Static).update(
                        "[#7e8aa0]当前筛选或搜索条件下没有匹配项，按 Esc 清空筛选即可恢复全部列表。[/]"
                    )
                else:
                    empty_hint.update("暂无受管账号\n可先迁移 ~/.codex 或新增账号")
                    self.selected_account_name = None
                    self._render_onboarding_pane()
                return

            empty_hint.remove_class("visible")
            list_view.display = True

            target_idx = 0
            items: list[AccountListItem] = []
            for i, acc in enumerate(visible_accs):
                items.append(AccountListItem(acc, self._probe_cache.get(acc.name)))
                if prev_name and acc.name == prev_name:
                    target_idx = i

            await list_view.extend(items)
            list_view.index = target_idx

        self.selected_account_name = visible_accs[target_idx].name
        self._render_detail_pane()

    def _render_onboarding_pane(self) -> None:
        """首次安装且尚无受管账号时的引导面板（支持一键迁移现有 ~/.codex）。"""
        snap = self.snapshot
        can_migrate = bool(
            snap
            and not snap.default_migrated
            and not snap.default_account
            and (self.backend._home_dir / ".codex").exists()
        )
        self.query_one("#detail-header", Static).update(
            "[bold #f3f6fc]欢迎使用 MCX[/]  [bold #7cc0ff on #16243a] 初始化引导 [/]"
        )

        lines: list[RenderableType] = []
        if can_migrate:
            lines.append(Text("检测到本机已有 ~/.codex 目录", style="bold #fbbf24"))
            lines.append(
                Text(
                    "点击下方「⚡ 迁移 ~/.codex」，会把现有目录安全移入 ~/.cx/main 并建好受管链接，"
                    "完整保留已有登录态与配置；若检测到 Codex 正在运行，会先提示关闭后再迁移。",
                    style="#cdd6e5",
                )
            )
            lines.append(Text(""))
        lines.append(Text("快速开始", style="bold #7cc0ff"))
        lines.append(Text("• 点击左下角「+ 导入 API」直接粘贴 TOML / JSON 导入中转渠道", style="#9ba8bf"))
        lines.append(Text("• 点击左下角「+ 订阅号」创建隔离的 ChatGPT 订阅账号", style="#9ba8bf"))
        lines.append(Text("• 按 m 打开账号管理，按 o 打开全部运维与更新工具", style="#7c889e"))
        self.query_one("#detail-body", Static).update(Group(*lines))

        mig_btn = self.query_one("#act-migrate-now", Button)
        use_btn = self.query_one("#act-use", Button)
        desk_btn = self.query_one("#act-desktop", Button)
        handoff_btn = self.query_one("#act-handoff", Button)
        cli_btn = self.query_one("#act-cli", Button)
        use_btn.add_class("hidden")
        desk_btn.add_class("hidden")
        handoff_btn.add_class("hidden")
        cli_btn.add_class("hidden")
        if can_migrate:
            mig_btn.remove_class("hidden")
        else:
            mig_btn.add_class("hidden")

    def _render_detail_pane(self) -> None:
        acc = self._selected_account()
        if not acc:
            return
        p = acc.provider

        # 1. 标题头（左：名称+类型/激活胶囊，右：实时状态摘要）
        hdr = Table.grid(expand=True)
        hdr.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        hdr.add_column(justify="right", no_wrap=True)

        left_hdr = Text(no_wrap=True, overflow="ellipsis")
        left_hdr.append(acc.name, style="bold #f3f6fc")
        left_hdr.append("  ")
        if acc.kind == "api":
            left_hdr.append(" API ", style="bold #7cc0ff on #16243a")
        else:
            left_hdr.append(" 订阅号 ", style="bold #34d399 on #0d2920")
        left_hdr.append(" ")
        if acc.is_default:
            left_hdr.append(" ● 默认 ", style="bold #34d399 on #0d2920")
        else:
            left_hdr.append("○ 未激活", style="#6e7b91")

        right_hdr = Text(no_wrap=True)
        probe = self._probe_cache.get(acc.name)
        if acc.kind == "api" and probe is not None:
            if probe.ok:
                right_hdr.append(f"✓ {probe.latency_ms}ms · {len(probe.models)} 模型", style="#34d399")
            else:
                right_hdr.append("✗ 测速失败", style="#f87171")
        elif acc.kind == "api":
            if p.has_api_key:
                right_hdr.append("● 已就绪", style="#34d399")
            else:
                right_hdr.append("! 缺少 API Key", style="#fbbf24")
        elif acc.last_used:
            right_hdr.append(f"最近使用 {_format_relative_time(acc.last_used)}", style="#7c889e")

        hdr.add_row(left_hdr, right_hdr)
        self.query_one("#detail-header", Static).update(hdr)

        # 2. 分区网格主体（Rich Table.grid 按真实终端显示宽度严格对齐中英文）
        sections: list[RenderableType] = []

        # --- 分区一：连接与模型 / 账号与套餐 ---
        sec1_title = "连接与模型" if acc.kind == "api" else "账号与套餐"
        sections.append(Text(sec1_title, style="bold #7cc0ff"))
        grid1 = Table.grid(padding=(0, 2), expand=True)
        grid1.add_column(style="#6e7b91", width=10, no_wrap=True)
        grid1.add_column(ratio=1, overflow="fold")

        if acc.kind == "api":
            grid1.add_row("Endpoint", Text(p.base_url or "https://api.openai.com/v1（官方）", style="#e2e8f4"))
            model_line = Text()
            model_line.append(p.model or "（沿用默认）", style="bold #f3f6fc")
            if p.reasoning_effort:
                model_line.append("  ")
                model_line.append(f" {p.reasoning_effort} ", style="bold #7dd3fc on #16243a")
            if p.model_verbosity:
                model_line.append(" ")
                model_line.append(f" verb:{p.model_verbosity} ", style="#a5b4fc on #1a1e33")
            grid1.add_row("主模型", model_line)

            if p.review_model:
                grid1.add_row("审查模型", Text(p.review_model, style="#cdd6e5"))

            if p.auth_mode == "auth_json":
                auth_desc = "auth.json（三端通用）"
            elif p.auth_mode == "bearer_token":
                auth_desc = "bearer_token（config.toml）"
            else:
                auth_desc = f"env_key ({p.env_key_name})"
            auth_line = Text()
            auth_line.append(auth_desc, style="#cdd6e5")
            auth_line.append("  ·  ", style="#4a5568")
            if p.masked_api_key:
                auth_line.append(p.masked_api_key, style="#93c5fd")
            else:
                auth_line.append("未设置", style="#fbbf24")
            grid1.add_row("认证方式", auth_line)

            proto_parts = [p.wire_api or "responses"]
            if p.http_headers:
                proto_parts.append(f"{len(p.http_headers)} 个自定义头")
            if p.model_catalog_url:
                proto_parts.append("自定义模型目录")
            grid1.add_row("协议扩展", Text("  ·  ".join(proto_parts), style="#b7c2d6"))

            if probe is not None and not probe.ok:
                grid1.add_row("测速详情", Text(f"✗ {probe.error}", style="#f87171"))
        else:
            email_text = (
                Text(acc.email, style="#f3f6fc")
                if acc.email
                else (
                    Text("（系统钥匙串存储）", style="#7c889e")
                    if acc.login_type == "keyring"
                    else Text("未登录 · 点击下方「登录账号」", style="#fbbf24")
                )
            )
            grid1.add_row("登录邮箱", email_text)
            grid1.add_row("订阅套餐", Text(acc.plan or "-", style="#34d399" if acc.plan else "#7c889e"))
            if p.model or p.review_model:
                m_line = Text()
                m_line.append(p.model or "默认模型", style="bold #f3f6fc")
                if p.reasoning_effort:
                    m_line.append("  ")
                    m_line.append(f" {p.reasoning_effort} ", style="bold #7dd3fc on #16243a")
                if p.review_model:
                    m_line.append(f"  · 审查: {p.review_model}", style="#8b96ab")
                grid1.add_row("模型覆盖", m_line)
            grid1.add_row("最近使用", Text(_format_relative_time(acc.last_used), style="#b7c2d6"))

        sections.append(grid1)

        # --- 分区二：策略与能力微标签芯片（按需显示） ---
        chips: list[tuple[str, str]] = []
        if p.web_search:
            chips.append((f" web:{p.web_search} ", "#7dd3fc on #152236"))
        if p.service_tier:
            chips.append((f" tier:{p.service_tier} ", "#7dd3fc on #152236"))
        if p.sandbox_mode:
            chips.append((f" sandbox:{p.sandbox_mode} ", "#6ee7b7 on #102921"))
        if p.approval_policy:
            chips.append((f" approval:{p.approval_policy} ", "#fcd34d on #29200e"))
        if p.approvals_reviewer:
            chips.append((f" reviewer:{p.approvals_reviewer} ", "#fcd34d on #29200e"))
        if p.sandbox_network_access is not None:
            chips.append(
                (
                    f" net:{'on' if p.sandbox_network_access else 'off'} ",
                    "#6ee7b7 on #102921" if p.sandbox_network_access else "#fca5a5 on #2c1317",
                )
            )
        if p.windows_sandbox:
            chips.append((f" win:{p.windows_sandbox} ", "#93c5fd on #152236"))
        for feat in p.enabled_features[:6]:
            chips.append((f" {feat} ", "#c4b5fd on #1e1933"))
        if len(p.enabled_features) > 6:
            chips.append((f" +{len(p.enabled_features) - 6} ", "#9ba8bf on #1a2030"))

        if chips:
            sections.append(Text(""))
            sections.append(Text("策略与能力", style="bold #7cc0ff"))
            chip_line = Text()
            for idx, (label, style) in enumerate(chips):
                if idx > 0:
                    chip_line.append(" ")
                chip_line.append(label, style=style)
            sections.append(chip_line)

        # --- 分区三：防关联隔离与环境 ---
        sections.append(Text(""))
        sections.append(Text("防关联隔离与环境", style="bold #7cc0ff"))
        grid3 = Table.grid(padding=(0, 2), expand=True)
        grid3.add_column(style="#6e7b91", width=10, no_wrap=True)
        grid3.add_column(ratio=1, overflow="fold")

        proxy_val = (
            "inherit（沿用系统）"
            if acc.proxy == "inherit"
            else ("off（直连）" if acc.proxy == "off" else acc.proxy)
        )
        grid3.add_row("网络代理", Text(proxy_val, style="#cdd6e5"))

        if acc.installation_id:
            if acc.installation_id_conflicts:
                id_text = Text(
                    f"! {acc.installation_id[:13]}… 与 {', '.join(acc.installation_id_conflicts)} 冲突",
                    style="bold #f87171",
                )
            else:
                id_text = Text(f"✓ {acc.installation_id[:18]}… 唯一独立", style="#34d399")
        elif acc.permission_denied or acc.installation_id_error == "permission_denied":
            id_text = Text("! 权限拒绝（请先修复 ~/.cx 目录权限）", style="bold #f87171")
        else:
            id_text = Text("未生成（首次登录后自动分配独立 UUID）", style="#7c889e")
        grid3.add_row("Install ID", id_text)
        grid3.add_row("配置目录", Text(_shorten_path(acc.dir), style="#7c889e"))
        sections.append(grid3)

        self.query_one("#detail-body", Static).update(Group(*sections))

        # 3. 动态主操作栏：自动适配 Windows/macOS 桌面端与 Linux 纯 CLI，右侧始终只突出 1 个主色按钮
        mig_btn = self.query_one("#act-migrate-now", Button)
        use_btn = self.query_one("#act-use", Button)
        desk_btn = self.query_one("#act-desktop", Button)
        handoff_btn = self.query_one("#act-handoff", Button)
        cli_btn = self.query_one("#act-cli", Button)

        mig_btn.add_class("hidden")
        handoff_btn.remove_class("hidden")
        has_desktop = self.desktop_info is None or self.desktop_info.available

        if has_desktop:
            desk_btn.remove_class("hidden")
            if acc.is_default:
                use_btn.add_class("hidden")
                cli_btn.remove_class("hidden")
                desk_btn.variant = "primary"
                cli_btn.variant = "default"
            else:
                use_btn.remove_class("hidden")
                cli_btn.add_class("hidden")
                desk_btn.variant = "default"
        else:
            # Linux 等无桌面端环境：自动隐藏「启桌面」，将「启CLI」升为主入口
            desk_btn.add_class("hidden")
            cli_btn.remove_class("hidden")
            if acc.is_default:
                use_btn.add_class("hidden")
                cli_btn.variant = "primary"
            else:
                use_btn.remove_class("hidden")
                cli_btn.variant = "default"

        ctx1 = self.query_one("#act-ctx-1", Button)
        ctx2 = self.query_one("#act-ctx-2", Button)
        if acc.kind == "api":
            ctx1.label = "改配置"
            ctx2.label = "测速"
        else:
            ctx1.label = "登录"
            ctx2.label = "查额度"

    # -------------------- 列表与按钮事件 --------------------

    @on(ListView.Highlighted, "#accounts-list")
    def on_list_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, AccountListItem):
            self.selected_account_name = event.item.account_name
            self._render_detail_pane()

    @on(ListView.Selected, "#accounts-list")
    def on_list_clicked(self, event: ListView.Selected) -> None:
        if not isinstance(event.item, AccountListItem):
            return
        clicked_name = event.item.account_name
        self.selected_account_name = clicked_name
        self._render_detail_pane()

        now = time.monotonic()
        if self._last_click_name == clicked_name and (now - self._last_click_ts) <= 0.6:
            self._last_click_name = None
            self.action_switch_default()
        else:
            self._last_click_name = clicked_name
            self._last_click_ts = now

    @on(AccountListView.ActivateRequested, "#accounts-list")
    def on_list_enter(self, event: AccountListView.ActivateRequested) -> None:
        self.selected_account_name = event.account_name
        self._render_detail_pane()
        self.action_switch_default()

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "filter-all":
            self._set_filter_kind("all")
            return
        if bid == "filter-sub":
            self._set_filter_kind("subscription")
            return
        if bid == "filter-api":
            self._set_filter_kind("api")
            return
        if bid == "btn-toggle-search":
            self.action_toggle_search()
            return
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
            "isolation-badge": self.action_show_ids,
            "process-badge": self.action_stop_processes,
            "update-badge": self.action_open_update,
            "act-migrate-now": self.action_quick_migrate,
            "act-use": self.action_switch_default,
            "act-desktop": self.action_launch_desktop,
            "act-handoff": self.action_open_handoff,
            "act-cli": self.action_run_cli,
            "act-proxy": self.action_proxy_selected,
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
                self._log(f"[bold #34d399]✓ 更新：{res.message}[/]")
                self.notify(res.message, severity="information")
                if res.deferred_exit:
                    # Windows 非可编辑模式：主动退出释放 mcx.exe 锁，让延迟窗口完成覆盖安装
                    self.exit()
            else:
                self._log(f"[bold #f87171]✗ 更新失败：{res.message}[/]")
                self.notify(res.message, severity="error")

        self.push_screen(UpdateModal(self.update_info), _after_update)

    # -------------------- 核心业务动作 --------------------

    def action_quick_migrate(self) -> None:
        """一键迁移现有 ~/.codex 为受管主号 main（先检测占用进程，避免报 busy/in-use）。"""
        self._prepare_migrate_worker()

    @work(thread=True)
    def _prepare_migrate_worker(self) -> None:
        procs = detect_codex_processes()
        self.call_from_thread(self._continue_quick_migrate, procs)

    def _continue_quick_migrate(self, procs: list) -> None:
        if procs:
            tag_map = {"desktop": "桌面端", "threadripper": "监听进程", "codex": "Codex"}
            detail = "\n".join(
                f"  • [{tag_map.get(p.category, 'Codex')}] {p.name} (PID {p.pid}{f' · {p.detail}' if p.detail else ''})"
                for p in procs
            )

            def _after_confirm(choice: Optional[str]) -> None:
                if choice == "stop_and_migrate":
                    self._stop_and_migrate_worker(procs)
                elif choice == "try_direct":
                    self._manage_cmd_worker(
                        lambda: self.backend.migrate_default("main"),
                        "已将 ~/.codex 迁移为受管主号 main",
                        new_selection="main",
                    )

            self.push_screen(
                ConfirmModal(
                    "检测到运行中的 Codex 进程",
                    f"迁移 ~/.codex 前建议先关闭占用进程：\n\n{detail}",
                    [
                        ("cancel", "取消", "default"),
                        ("try_direct", "直接尝试迁移", "warning"),
                        ("stop_and_migrate", "关闭进程并迁移为 main", "success"),
                    ],
                ),
                _after_confirm,
            )
        else:
            self._manage_cmd_worker(
                lambda: self.backend.migrate_default("main"),
                "已将 ~/.codex 迁移为受管主号 main",
                new_selection="main",
            )

    @work(thread=True)
    def _stop_and_migrate_worker(self, procs: list) -> None:
        stopped, errs = stop_codex_processes(procs)
        if stopped:
            self.call_from_thread(self._log, f"[#fbbf24]已关闭进程 PID: {', '.join(map(str, stopped))}[/]")
        if errs:
            self.call_from_thread(self._log, f"[#f87171]部分进程关闭失败: {'; '.join(errs)}[/]")
        res = self.backend.migrate_default("main")
        self.call_from_thread(self._finish_manage_cmd, res, "已将 ~/.codex 迁移为受管主号 main", "main")

    def action_switch_default(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.is_default:
            hint = "按 g 可直接启动桌面端" if (self.desktop_info is None or self.desktop_info.available) else "按 c 可直接启动隔离 CLI"
            self.notify(f"{acc.name} 已经是当前默认账号，{hint}", severity="information")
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
            self._log(f"[bold #34d399]✓ {msg}[/]")
            self.notify(msg, severity="information")
        else:
            self._log(f"[bold #f87171]✗ {msg}[/]")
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
            self._log(f"[bold #34d399]✓ 任务接力：{res.message}[/]")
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
            self.call_from_thread(self._log, f"[#fbbf24]已关闭进程 PID: {', '.join(map(str, stopped))}[/]")
        if errs:
            self.call_from_thread(self._log, f"[#f87171]部分进程关闭失败: {'; '.join(errs)}[/]")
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
            hint = "按 g 可直接启动桌面端" if (self.desktop_info is None or self.desktop_info.available) else "按 c 可直接启动隔离 CLI"
            self.notify(f"已切换默认账号为 {target_name}，{hint}", severity="information")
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
            self._log(f"[bold #34d399]✓ {message}[/]")
            self.notify(message, severity="information")
            self.action_refresh()
            if result.switch_after_save:
                self._prepare_switch_worker(result.config.account_name, launch_desktop_mode=None)
        else:
            self._log(f"[bold #f87171]✗ {message}[/]")
            self.notify(message, severity="error")

    def action_probe_selected(self) -> None:
        acc = self._require_selected()
        if not acc:
            return
        if acc.kind != "api":
            self.notify(f"{acc.name} 是订阅号，测速仅针对 API 渠道；订阅号请按 u 查额度", severity="warning")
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
                f"[bold #34d399]✓ 测速成功[/] {name}: {result.latency_ms} ms (HTTP {result.status_code}), "
                f"模型 {len(result.models)} 个{f' [{preview}]' if preview else ''}"
            )
            self.notify(f"{name} 连通正常：{result.latency_ms} ms（{len(result.models)} 个模型）", severity="information")
        else:
            self._log(f"[bold #f87171]✗ 测速失败[/] {name}: {result.error} ({result.latency_ms} ms)")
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
            self._log(f"[#34d399]✓ 已关闭进程 PID：{', '.join(map(str, stopped))}[/]")
            self.notify(f"已关闭 {len(stopped)} 个 Codex 相关进程", severity="information")
        if errs:
            self._log(f"[#f87171]✗ 部分进程关闭失败：{'; '.join(errs)}[/]")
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
        self._log(f"[dim]挂起界面执行：[/][#7cc0ff]{display}[/]")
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
