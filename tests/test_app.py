"""Textual TUI 无头交互测试：模拟真实鼠标点击、键盘快捷键、导入 API、脱敏预览与切号。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

import pytest
from textual.widgets import Button, Input, Static, TextArea

from multi_codex_tui.app import AccountListItem, AccountListView, MultiCodexApp
from multi_codex_tui.backend import CommandResult, DoctorCheckItem, DoctorReport, MultiCodexBackend
from multi_codex_tui.desktop import DesktopAppInfo
from multi_codex_tui.modals import (
    ApiProviderModal,
    ConfigViewerModal,
    DesktopLaunchModal,
    DoctorModal,
    HandoffModal,
    InstallIdModal,
    LogViewerModal,
    ToolboxModal,
    UpdateModal,
)
from multi_codex_tui.updater import UpdateCheckResult


class MockAppBackend(MultiCodexBackend):
    def __init__(self, tmp_root: Path) -> None:
        super().__init__(cli_path="mock-multi-codex", home_dir=tmp_root)
        self.tmp_root = tmp_root
        self.d_main = tmp_root / ".cx" / "main"
        self.d_main.mkdir(parents=True, exist_ok=True)
        (self.d_main / "installation_id").write_text("aaaaaaaa-1111-2222-3333-444444444444", encoding="utf-8")
        # 放一条模拟本地 rollout 供 HandoffModal 测试
        rollout_dir = self.d_main / "sessions" / "2026" / "12"
        rollout_dir.mkdir(parents=True, exist_ok=True)
        (rollout_dir / "rollout-sample.jsonl").write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "payload": {"creator_user_id": "uid-hidden", "session_id": "sid-hidden", "cwd": str(tmp_root)},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "实现登录页"}]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.state = {
            "version": 1,
            "configured": True,
            "root": str(tmp_root / ".cx"),
            "bin_dir": str(tmp_root / ".local" / "bin"),
            "shared_dir": None,
            "default_account": "main",
            "accounts": [
                {
                    "name": "main",
                    "dir": str(self.d_main),
                    "dir_status": "ok",
                    "proxy": "inherit",
                    "shared": False,
                    "shared_exclude": [],
                    "last_used": "2026-12-12T04:00:00Z",
                    "launcher": "ok",
                    "credentials_store": "file",
                    "env_keys": [],
                    "login": {
                        "type": "chatgpt",
                        "email": "main@example.com",
                        "plan": "prolite",
                        "subscription": None,
                    },
                }
            ],
            "duplicates": [],
        }

    def run_cli(
        self,
        args: Sequence[str],
        *,
        timeout: int = 30,
        redact_values: Sequence[str] = (),
    ) -> CommandResult:
        cmd = list(args)
        display = "multi-codex " + " ".join(cmd)
        if cmd[:2] == ["list", "--json"]:
            return CommandResult(cmd, display, 0, json.dumps(self.state), "")
        if cmd[0] == "add":
            name = cmd[1]
            acc_dir = self.tmp_root / ".cx" / name
            acc_dir.mkdir(parents=True, exist_ok=True)
            self.state["accounts"].append(
                {
                    "name": name,
                    "dir": str(acc_dir),
                    "dir_status": "ok",
                    "proxy": "inherit",
                    "shared": False,
                    "shared_exclude": [],
                    "last_used": None,
                    "launcher": "ok",
                    "credentials_store": "file",
                    "env_keys": [],
                    "login": {"type": "logged-out", "email": None, "plan": None, "subscription": None},
                }
            )
            return CommandResult(cmd, display, 0, f"created {name}\n", "")
        if cmd[0] == "path":
            return CommandResult(cmd, display, 0, f"{self.tmp_root / '.cx' / cmd[1]}\n", "")
        if cmd[0] == "use":
            self.state["default_account"] = cmd[1]
            return CommandResult(cmd, display, 0, f"default account is now {cmd[1]}\n", "")
        if cmd[0] == "rename":
            old_n, new_n = cmd[1], cmd[2]
            for item in self.state["accounts"]:
                if item["name"] == old_n:
                    item["name"] = new_n
            if self.state.get("default_account") == old_n:
                self.state["default_account"] = new_n
            return CommandResult(cmd, display, 0, f"renamed {old_n} -> {new_n}\n", "")
        return CommandResult(cmd, display, 0, "ok\n", "")

    def run_doctor(self) -> DoctorReport:
        return DoctorReport(
            ok=True,
            checks=[
                DoctorCheckItem("codex", "ok", "codex 0.174.0"),
                DoctorCheckItem("config", "ok", "loaded 1 account(s)"),
            ],
        )


@pytest.mark.asyncio
async def test_tui_import_api_paste_switch_and_modals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 屏蔽真实系统进程探测，确保测试完全确定性
    monkeypatch.setattr("multi_codex_tui.app.detect_codex_processes", lambda: [])
    monkeypatch.setattr("multi_codex_tui.backend.detect_codex_processes", lambda: [])
    monkeypatch.setattr(
        "multi_codex_tui.app.check_for_updates",
        lambda timeout=4.0: UpdateCheckResult(
            ok=True,
            current_version="0.3.0",
            remote_version="9.9.9",
            has_update=True,
            reason="发现新版本 v9.9.9",
        ),
    )
    monkeypatch.setattr(
        "multi_codex_tui.app.detect_desktop_app",
        lambda: DesktopAppInfo(
            available=True,
            platform_kind="windows_msix",
            summary="Windows MSIX OpenAI.Codex Test",
            package_family_name="OpenAI.Codex_2p2nqsd0c76g0",
        ),
    )

    backend = MockAppBackend(tmp_path)
    app = MultiCodexApp(backend=backend)

    async with app.run_test(size=(130, 38)) as pilot:
        await pilot.pause(0.2)
        acc_list = app.query_one("#accounts-list", AccountListView)
        assert len(acc_list.query(AccountListItem)) == 1
        assert app.selected_account_name == "main"
        # 默认选中 main（当前默认）时：隐藏「设为默认」，C 位「启桌面端」为 primary 主高亮，且展示「启 CLI」
        assert app.query_one("#act-use", Button).has_class("hidden")
        assert not app.query_one("#act-cli", Button).has_class("hidden")
        assert app.query_one("#act-desktop", Button).variant == "primary"

        # 1. 点击「导入 API」按钮，验证弹窗打开并支持智能粘贴解析 + 保存
        await pilot.click("#act-import-api")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ApiProviderModal)

        paste_area = app.screen.query_one("#paste-area", TextArea)
        paste_area.text = (
            'model = "gpt-5.4"\n'
            'review_model = "gpt-6.1-sol"\n'
            'web_search = "live"\n'
            'model_provider = "relay-x"\n'
            '[sandbox_workspace_write]\n'
            'network_access = true\n'
            '[model_providers.relay-x]\n'
            'name = "Relay X"\n'
            'base_url = "https://relay-x.example.com/v1"\n'
            'model_catalog_url = "https://relay-x.example.com/v1/models"\n'
            'wire_api = "responses"\n'
            'requires_openai_auth = true\n'
            '[features]\n'
            'image_generation = true\n'
            '{"OPENAI_API_KEY": "sk-tui-secret-1234567890"}\n'
        )
        await pilot.click("#btn-parse-paste")
        await pilot.pause(0.1)

        assert app.screen.query_one("#inp-name", Input).value == "relay-x"
        assert app.screen.query_one("#inp-base-url", Input).value == "https://relay-x.example.com/v1"
        assert app.screen.query_one("#inp-catalog-url", Input).value == "https://relay-x.example.com/v1/models"
        assert app.screen.query_one("#inp-model", Input).value == "gpt-5.4"
        assert app.screen.query_one("#inp-review-model", Input).value == "gpt-6.1-sol"
        assert app.screen.query_one("#inp-api-key", Input).value == "sk-tui-secret-1234567890"
        assert "image_generation = true" in app.screen.query_one("#adv-toml-area", TextArea).text
        assert "sk-tui-secret-1234567890" not in app.screen.query_one("#adv-toml-area", TextArea).text

        await pilot.click("#btn-save")
        await pilot.pause(0.3)

        # 验证保存后卡片列表新增了 API 渠道 relay-x 且配置文件落盘
        assert len(acc_list.query(AccountListItem)) == 2
        assert app.selected_account_name == "relay-x"
        assert (tmp_path / ".cx" / "relay-x" / "config.toml").exists()
        assert (tmp_path / ".cx" / "relay-x" / "auth.json").exists()
        # 选中非默认号时，主行动栏亮出「设为默认」
        assert not app.query_one("#act-use", Button).has_class("hidden")

        # 1.5 验证左侧类型筛选与即时搜索过滤
        await pilot.click("#filter-api")
        await pilot.pause(0.1)
        assert len(acc_list.query(AccountListItem)) == 1
        assert app.selected_account_name == "relay-x"

        await pilot.click("#filter-sub")
        await pilot.pause(0.1)
        assert len(acc_list.query(AccountListItem)) == 1
        assert app.selected_account_name == "main"

        await pilot.click("#filter-all")
        await pilot.pause(0.1)
        assert len(acc_list.query(AccountListItem)) == 2

        await pilot.press("slash")
        await pilot.pause(0.05)
        search_inp = app.query_one("#search-input", Input)
        assert search_inp.has_class("visible")
        search_inp.value = "relay"
        await pilot.pause(0.1)
        assert len(acc_list.query(AccountListItem)) == 1
        assert app.selected_account_name == "relay-x"
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not search_inp.has_class("visible")
        assert len(acc_list.query(AccountListItem)) == 2

        # 2. 按 v 打开脱敏配置预览，确认绝不显示完整 API Key
        await pilot.press("v")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ConfigViewerModal)
        previews = [str(w.render()) for w in app.screen.query(".code-preview")]
        joined = "\n".join(previews)
        assert "sk-tui-secret-1234567890" not in joined
        assert "sk-t...7890" in joined
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 3. 点击「设为默认」把默认号切到 relay-x
        await pilot.click("#act-use")
        await pilot.pause(0.3)
        assert backend.state["default_account"] == "relay-x"
        assert app.query_one("#act-use", Button).has_class("hidden")

        # 4. 点击顶栏隔离胶囊直达 installation_id 对比弹窗，并按 d 打开体检弹窗
        await pilot.click("#isolation-badge")
        await pilot.pause(0.1)
        assert isinstance(app.screen, InstallIdModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        await pilot.press("d")
        await pilot.pause(0.2)
        assert isinstance(app.screen, DoctorModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 5. 编辑 API 渠道时直接修改名称 relay-x -> relay-renamed（点击上下文按钮 #act-ctx-1）
        assert str(app.query_one("#act-ctx-1", Button).label) == "改配置"
        await pilot.click("#act-ctx-1")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ApiProviderModal)
        name_inp = app.screen.query_one("#inp-name", Input)
        assert name_inp.disabled is False
        name_inp.value = "relay-renamed"
        await pilot.click("#btn-save")
        await pilot.pause(0.3)
        assert app.selected_account_name == "relay-renamed"
        assert backend.state["default_account"] == "relay-renamed"

        # 6. 打开工具箱弹窗 [o]、完整日志弹窗 [L] 与 UI 更新弹窗
        await pilot.click("#act-toolbox")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ToolboxModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        await pilot.click("#log-strip")
        await pilot.pause(0.1)
        assert isinstance(app.screen, LogViewerModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        upd_badge = app.query_one("#update-badge", Button)
        assert upd_badge.has_class("visible")
        await pilot.click("#update-badge")
        await pilot.pause(0.1)
        assert isinstance(app.screen, UpdateModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 7. 打开启动桌面端弹窗 [g]
        await pilot.press("g")
        await pilot.pause(0.1)
        assert isinstance(app.screen, DesktopLaunchModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 8. 切选 main 后按 [h] 打开无关联任务接力弹窗，确认剥离了隐藏 ID
        app.selected_account_name = "main"
        await pilot.press("h")
        await pilot.pause(0.1)
        assert isinstance(app.screen, HandoffModal)
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        await pilot.pause(0.1)
        preview_text = app.screen.query_one("#handoff-preview", TextArea).text
        assert "实现登录页" in preview_text
        assert "uid-hidden" not in preview_text
        assert "sid-hidden" not in preview_text
        await pilot.press("escape")
        await pilot.pause(0.1)


@pytest.mark.asyncio
async def test_narrow_terminal_80x24_no_clipped_buttons_or_footer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("multi_codex_tui.app.detect_codex_processes", lambda: [])
    monkeypatch.setattr("multi_codex_tui.backend.detect_codex_processes", lambda: [])
    monkeypatch.setattr(
        "multi_codex_tui.app.check_for_updates",
        lambda timeout=4.0: UpdateCheckResult(ok=True, current_version="0.3.0", has_update=False),
    )
    monkeypatch.setattr(
        "multi_codex_tui.app.detect_desktop_app",
        lambda: DesktopAppInfo(available=False, platform_kind="unsupported", summary="none"),
    )
    app = MultiCodexApp(backend=MockAppBackend(tmp_path))
    async with app.run_test(size=(84, 24)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause(0.15)
        sidebar = app.query_one("#sidebar")
        for btn in sidebar.query("Button"):
            if not btn.display or btn.has_class("hidden"):
                continue
            assert btn.region.width > 0, f"sidebar button collapsed: {btn.id}"
            assert btn.region.x + btn.region.width <= sidebar.region.x + sidebar.region.width, (
                f"sidebar button clipped: {btn.id} {btn.region} vs {sidebar.region}"
            )
        for btn in app.query("Button"):
            if not btn.display or btn.has_class("hidden"):
                continue
            assert btn.region.width > 0, f"button collapsed: {btn.id}"
            assert btn.region.x + btn.region.width <= 84, f"button overflow right: {btn.id} {btn.region}"
            assert btn.region.y + btn.region.height <= 23, f"button overflow bottom: {btn.id} {btn.region}"
        # 确认底栏显示的绑定项精简到 <= 7 项
        shown_bindings = [b for b in app.BINDINGS if getattr(b, "show", True)]
        assert len(shown_bindings) <= 7


@pytest.mark.asyncio
async def test_linux_unmigrated_onboarding_and_cli_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """复现 Linux 首次安装且 ~/.codex 未迁移场景：验证预警条不吞字、一键迁移与 Linux 自动隐藏启桌面。"""
    monkeypatch.setattr("multi_codex_tui.app.detect_codex_processes", lambda: [])
    monkeypatch.setattr("multi_codex_tui.backend.detect_codex_processes", lambda: [])
    monkeypatch.setattr(
        "multi_codex_tui.app.check_for_updates",
        lambda timeout=4.0: UpdateCheckResult(ok=True, current_version="0.4.0", has_update=False),
    )
    monkeypatch.setattr(
        "multi_codex_tui.app.detect_desktop_app",
        lambda: DesktopAppInfo(available=False, platform_kind="unsupported", summary="Linux CLI only"),
    )

    # 构造一个存在真实 ~/.codex 目录但尚无受管账号的初始环境
    (tmp_path / ".codex").mkdir(parents=True, exist_ok=True)
    backend = MockAppBackend(tmp_path)
    backend.state["accounts"] = []
    backend.state["default_account"] = None

    orig_run_cli = backend.run_cli

    def run_cli_with_migrate(args, *, timeout=30, redact_values=()):
        cmd = list(args)
        if cmd and cmd[0] == "migrate-default":
            name = cmd[1] if len(cmd) > 1 else "main"
            backend.state["accounts"] = [
                {
                    "name": name,
                    "dir": str(backend.d_main),
                    "dir_status": "ok",
                    "proxy": "inherit",
                    "shared": False,
                    "shared_exclude": [],
                    "last_used": None,
                    "launcher": "ok",
                    "credentials_store": "file",
                    "env_keys": [],
                    "login": {"type": "chatgpt", "email": "linux@example.com", "plan": "plus", "subscription": None},
                }
            ]
            backend.state["default_account"] = name
            return CommandResult(cmd, f"multi-codex migrate-default {name}", 0, f"migrated -> {name}\n", "")
        return orig_run_cli(args, timeout=timeout, redact_values=redact_values)

    backend.run_cli = run_cli_with_migrate  # type: ignore[method-assign]

    app = MultiCodexApp(backend=backend)
    async with app.run_test(size=(120, 32)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)

        # 预警条不应吞掉按键字母，且应出现「一键迁移 ~/.codex」主按钮
        banner_text = str(app.query_one("#warning-banner", Static).render())
        assert "按 m 打开" in banner_text
        mig_btn = app.query_one("#act-migrate-now", Button)
        assert not mig_btn.has_class("hidden")

        # 点击一键迁移，迁移后进入正常界面且 Linux 自动隐藏「启桌面」、突出「启CLI」
        await pilot.click("#act-migrate-now")
        await pilot.pause(0.3)
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)

        assert backend.state["default_account"] == "main"
        assert app.selected_account_name == "main"
        assert app.query_one("#act-desktop", Button).has_class("hidden")
        cli_btn = app.query_one("#act-cli", Button)
        assert not cli_btn.has_class("hidden")
        assert cli_btn.variant == "primary"
