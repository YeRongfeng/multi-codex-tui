"""updater.py 单元测试：版本比较、安装形态探测、远端检查与升级命令组装。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from multi_codex_tui import __version__
from multi_codex_tui.updater import (
    InstallEnv,
    build_package_upgrade_commands,
    check_for_updates,
    detect_install_env,
    is_newer_version,
)


def test_is_newer_version() -> None:
    assert is_newer_version("0.4.0", "0.3.0") is True
    assert is_newer_version("0.3.1", "0.3.0") is True
    assert is_newer_version("1.0.0", "0.9.9") is True
    assert is_newer_version("0.3.0", "0.3.0") is False
    assert is_newer_version("0.2.9", "0.3.0") is False


def test_detect_install_env_git_editable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('version = "0.3.0"\n', encoding="utf-8")
    fake_file = repo / "src" / "multi_codex_tui" / "updater.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")

    monkeypatch.setattr("multi_codex_tui.updater._git_short_head", lambda p: "abc1234")
    env = detect_install_env(fake_file)
    assert env.mode == "git_editable"
    assert env.repo_dir == repo
    assert env.local_commit == "abc1234"


def test_check_for_updates_detects_newer_version_and_new_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "multi_codex_tui.updater.detect_install_env",
        lambda: InstallEnv(mode="git_editable", local_commit="1111111", description="git"),
    )

    def fake_get_new_ver(url: str, *, timeout: float = 5.0) -> str:
        if url.endswith("pyproject.toml"):
            return '[project]\nname = "multi-codex-tui"\nversion = "9.9.9"\n'
        return json.dumps({"sha": "2222222abcdef", "commit": {"message": "feat: add new feature\n\ndetails"}})

    monkeypatch.setattr("multi_codex_tui.updater._http_get_text", fake_get_new_ver)
    res = check_for_updates()
    assert res.ok is True
    assert res.has_update is True
    assert res.remote_version == "9.9.9"
    assert res.remote_commit == "2222222"
    assert res.remote_commit_message == "feat: add new feature"

    # 同版本号但 commit 不同时也能识别有新提交
    def fake_get_same_ver_new_sha(url: str, *, timeout: float = 5.0) -> str:
        if url.endswith("pyproject.toml"):
            return f'[project]\nversion = "{__version__}"\n'
        return json.dumps({"sha": "3333333abcdef", "commit": {"message": "fix: quick patch"}})

    monkeypatch.setattr("multi_codex_tui.updater._http_get_text", fake_get_same_ver_new_sha)
    res2 = check_for_updates()
    assert res2.ok is True
    assert res2.has_update is True
    assert "3333333" in res2.reason


def test_build_package_upgrade_commands() -> None:
    uv_env = InstallEnv(mode="uv_tool", tool_bin="/usr/bin/uv")
    cmds = build_package_upgrade_commands(uv_env, with_multi_codex=True)
    assert cmds[0] == ["/usr/bin/uv", "tool", "install", "--upgrade", "multi-codex"]
    assert cmds[1][:4] == ["/usr/bin/uv", "tool", "install", "--force"]
    assert "YeRongfeng/multi-codex-tui.git@main" in cmds[1][-1]

    pipx_env = InstallEnv(mode="pipx", tool_bin="/usr/bin/pipx")
    cmds_pipx = build_package_upgrade_commands(pipx_env, with_multi_codex=False)
    assert len(cmds_pipx) == 1
    assert cmds_pipx[0][:3] == ["/usr/bin/pipx", "install", "--force"]


def test_install_scripts_encoding_safe_for_ps51_and_posix() -> None:
    """防止回归：install.ps1 必须无 UTF-8 BOM 且纯 ASCII（确保 PS 5.1 irm|iex 与本地执行均零报错），install.sh 无 BOM 且 LF。"""
    repo_root = Path(__file__).resolve().parents[1]
    ps1_bytes = (repo_root / "install.ps1").read_bytes()
    assert not ps1_bytes.startswith(b"\xef\xbb\xbf"), "install.ps1 must not have UTF-8 BOM (breaks PS 5.1 irm | iex)"
    assert all(b < 128 for b in ps1_bytes), "install.ps1 must be pure ASCII (safe on GBK/CP936 PS 5.1)"

    sh_bytes = (repo_root / "install.sh").read_bytes()
    assert not sh_bytes.startswith(b"\xef\xbb\xbf"), "install.sh must not have UTF-8 BOM"
    assert b"\r\n" not in sh_bytes, "install.sh must use LF line endings"
