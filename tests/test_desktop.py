"""desktop.py 单元测试：Windows MSIX 标准与双目录隔离启动命令组装。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from multi_codex_tui.desktop import (
    DesktopAppInfo,
    isolated_desktop_data_dir,
    launch_desktop_standard,
    launch_windows_isolated_desktop,
)


def test_launch_desktop_standard_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    launched: list[list[str]] = []
    monkeypatch.setattr("multi_codex_tui.desktop.subprocess.Popen", lambda cmd: launched.append(list(cmd)))

    info = DesktopAppInfo(
        available=True,
        platform_kind="windows_msix",
        summary="Windows MSIX OpenAI.Codex",
        package_family_name="OpenAI.Codex_2p2nqsd0c76g0",
        app_id="App",
    )
    ok, msg = launch_desktop_standard(info)
    assert ok is True
    assert "OpenAI.Codex_2p2nqsd0c76g0!App" in msg
    assert launched == [["explorer.exe", "shell:AppsFolder\\OpenAI.Codex_2p2nqsd0c76g0!App"]]


def test_launch_windows_isolated_desktop_builds_msix_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_install = tmp_path / "pkg"
    fake_exe = fake_install / "app" / "ChatGPT.exe"
    fake_exe.parent.mkdir(parents=True, exist_ok=True)
    fake_exe.write_bytes(b"")

    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("multi_codex_tui.desktop.subprocess.run", fake_run)

    info = DesktopAppInfo(
        available=True,
        platform_kind="windows_msix",
        summary="Windows MSIX OpenAI.Codex",
        package_family_name="OpenAI.Codex_2p2nqsd0c76g0",
        app_id="App",
        install_location=str(fake_install),
        executable_rel="app/ChatGPT.exe",
    )
    root = tmp_path / ".cx"
    acc_dir = root / "u1"
    acc_dir.mkdir(parents=True)

    ok, msg = launch_windows_isolated_desktop(info, account_name="u1", account_dir=acc_dir, root_dir=root)
    assert ok is True
    assert "双目录隔离模式" in msg
    assert isolated_desktop_data_dir(root, "u1").is_dir()
    assert len(captured) == 1
    script_arg = captured[0][-1]
    assert "Invoke-CommandInDesktopPackage" in script_arg
    assert "CODEX_HOME" in script_arg
    assert "CODEX_ELECTRON_USER_DATA_PATH" in script_arg
    assert "--user-data-dir=" in script_arg
