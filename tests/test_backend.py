"""backend.py 单元测试：进程解析、快照聚合、installation_id 冲突与 API 保存脱敏。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from multi_codex_tui.backend import (
    CommandResult,
    MultiCodexBackend,
    _classify_windows_processes,
    _parse_posix_ps,
    _parse_windows_tasklist,
)
from multi_codex_tui.providers import ApiProviderConfig


class FakeBackend(MultiCodexBackend):
    """隔离测试用伪后端，拦截所有 multi-codex CLI 调用。"""

    def __init__(self, tmp_root: Path, list_payload: dict) -> None:
        super().__init__(cli_path="fake-multi-codex", home_dir=tmp_root)
        self.tmp_root = tmp_root
        self.list_payload = list_payload
        self.recorded: list[tuple[list[str], str]] = []

    def run_cli(
        self,
        args: Sequence[str],
        *,
        timeout: int = 30,
        redact_values: Sequence[str] = (),
    ) -> CommandResult:
        cmd_list = list(args)
        # 复用父类脱敏格式化
        from multi_codex_tui.backend import _format_display_cmd

        display = _format_display_cmd(["multi-codex", *cmd_list], redact_values=redact_values)
        self.recorded.append((cmd_list, display))

        if cmd_list[:2] == ["list", "--json"]:
            return CommandResult(cmd_list, display, 0, json.dumps(self.list_payload), "")
        if cmd_list[0] == "add":
            name = cmd_list[1]
            acc_dir = self.tmp_root / ".cx" / name
            acc_dir.mkdir(parents=True, exist_ok=True)
            self.list_payload["accounts"].append(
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
            return CommandResult(cmd_list, display, 0, f"created {name}\n", "")
        if cmd_list[0] == "path":
            name = cmd_list[1]
            return CommandResult(cmd_list, display, 0, f"{self.tmp_root / '.cx' / name}\n", "")
        if cmd_list[0] == "env":
            return CommandResult(cmd_list, display, 0, "updated env\n", "")
        if cmd_list[0] == "use":
            self.list_payload["default_account"] = cmd_list[1]
            return CommandResult(cmd_list, display, 0, f"default account is now {cmd_list[1]}\n", "")
        if cmd_list[0] == "rename":
            old_n, new_n = cmd_list[1], cmd_list[2]
            for item in self.list_payload["accounts"]:
                if item["name"] == old_n:
                    item["name"] = new_n
            if self.list_payload.get("default_account") == old_n:
                self.list_payload["default_account"] = new_n
            return CommandResult(cmd_list, display, 0, f"renamed {old_n} -> {new_n}\n", "")
        return CommandResult(cmd_list, display, 0, "ok\n", "")


def test_parse_windows_tasklist_filters_safely() -> None:
    csv_sample = "\n".join(
        [
            '"codex.exe","21424","Console","1","120,000 K"',
            '"codex-threadripper.exe","13924","Console","1","20,000 K"',
            '"codex-windows-sandbox-service.exe","9100","Services","0","8,000 K"',
            '"multi-codex.exe","5555","Console","1","5,000 K"',
            '"mcx.exe","9999","Console","1","12,000 K"',
        ]
    )
    procs = _parse_windows_tasklist(csv_sample, self_pid=9999)
    assert [(p.name, p.pid, p.category) for p in procs] == [
        ("codex.exe", 21424, "codex"),
        ("codex-threadripper.exe", 13924, "threadripper"),
    ]
    assert _parse_windows_tasklist("INFO: No tasks are running which match the specified criteria.\n", self_pid=1) == []


def test_classify_windows_processes_groups_codex_desktop_and_ignores_unrelated() -> None:
    codex_dir = r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1209.2770.0_x64__2p2nqsd0c76g0\app"
    entries = [
        # Codex Desktop 主进程树（含渲染子进程、codex.exe、node_repl.exe）
        (8720, 16940, "ChatGPT.exe", f"{codex_dir}\\ChatGPT.exe"),
        (17960, 8720, "ChatGPT.exe", f"{codex_dir}\\ChatGPT.exe"),
        (30032, 17960, "codex.exe", f"{codex_dir}\\resources\\codex.exe"),
        (47944, 30032, "node_repl.exe", f"{codex_dir}\\resources\\cua_node\\bin\\node_repl.exe"),
        # 另一个独立应用 ChatGPT Classic（不在 OpenAI.Codex 目录下，绝不能误杀）
        (9001, 16940, "ChatGPT.exe", r"C:\Program Files\WindowsApps\OpenAI.ChatGPT-Desktop\ChatGPT.exe"),
        # 终端独立运行的 codex CLI 与后台 threadripper
        (5100, 1234, "codex.exe", r"C:\Users\u\AppData\Local\Programs\OpenAI\Codex\bin\codex.exe"),
        (5200, 2200, "codex-threadripper.exe", r"C:\Users\u\bin\codex-threadripper.exe"),
    ]
    procs = _classify_windows_processes(entries, self_pid=99999)
    assert [(p.pid, p.name, p.category) for p in procs] == [
        (8720, "ChatGPT.exe", "desktop"),
        (5100, "codex.exe", "codex"),
        (5200, "codex-threadripper.exe", "threadripper"),
    ]
    assert "含 3 个子进程" in procs[0].detail


def test_parse_posix_ps_filters_self_and_multi_codex() -> None:
    ps_sample = "\n".join(
        [
            "  101 codex /usr/local/bin/codex --model o3",
            "  102 codex-threadripper codex-threadripper watch",
            "  103 python3 python3 -m multi_codex_tui",
            "  104 multi-codex /home/u/.local/bin/multi-codex list",
            "  105 node /usr/lib/node_modules/@openai/codex/bin/codex.js",
        ]
    )
    procs = _parse_posix_ps(ps_sample, self_pid=999)
    pids = [p.pid for p in procs]
    assert 101 in pids
    assert 102 in pids
    assert 105 in pids
    assert 103 not in pids
    assert 104 not in pids


def test_load_snapshot_detects_install_id_conflict_and_api_kind(tmp_path: Path) -> None:
    d_main = tmp_path / ".cx" / "main"
    d_dup = tmp_path / ".cx" / "dup"
    d_api = tmp_path / ".cx" / "relay"
    for d in (d_main, d_dup, d_api):
        d.mkdir(parents=True, exist_ok=True)

    same_uuid = "11111111-2222-3333-4444-555555555555"
    (d_main / "installation_id").write_text(same_uuid, encoding="utf-8")
    (d_dup / "installation_id").write_text(same_uuid, encoding="utf-8")
    (d_api / "config.toml").write_text(
        'model = "gpt-5.4"\nmodel_provider = "relay"\n[model_providers.relay]\nname = "Relay"\nbase_url = "https://r.test/v1"\nwire_api = "responses"\nrequires_openai_auth = true\n',
        encoding="utf-8",
    )
    (d_api / "auth.json").write_text('{"auth_mode": "apikey", "OPENAI_API_KEY": "sk-1234567890"}', encoding="utf-8")

    payload = {
        "version": 1,
        "configured": True,
        "root": str(tmp_path / ".cx"),
        "bin_dir": str(tmp_path / ".local" / "bin"),
        "shared_dir": None,
        "default_account": "main",
        "accounts": [
            {
                "name": "main",
                "dir": str(d_main),
                "dir_status": "ok",
                "proxy": "inherit",
                "shared": False,
                "shared_exclude": [],
                "last_used": "2026-12-12T03:00:00Z",
                "launcher": "ok",
                "credentials_store": "file",
                "env_keys": [],
                "login": {"type": "chatgpt", "email": "a@example.com", "plan": "pro", "subscription": None},
            },
            {
                "name": "dup",
                "dir": str(d_dup),
                "dir_status": "ok",
                "proxy": "7901",
                "shared": False,
                "shared_exclude": [],
                "last_used": None,
                "launcher": "ok",
                "credentials_store": "file",
                "env_keys": [],
                "login": {"type": "chatgpt", "email": "b@example.com", "plan": "plus", "subscription": None},
            },
            {
                "name": "relay",
                "dir": str(d_api),
                "dir_status": "ok",
                "proxy": "off",
                "shared": False,
                "shared_exclude": [],
                "last_used": None,
                "launcher": "ok",
                "credentials_store": "file",
                "env_keys": [],
                "login": {"type": "apikey", "email": None, "plan": None, "subscription": None},
            },
        ],
        "duplicates": [],
    }

    backend = FakeBackend(tmp_path, payload)
    snap = backend.load_snapshot(check_processes=False)

    assert len(snap.accounts) == 3
    assert snap.accounts[0].name == "main"  # 默认账号排第一
    assert snap.get_account("relay").kind == "api"  # type: ignore[union-attr]
    assert snap.get_account("main").kind == "chatgpt"  # type: ignore[union-attr]
    assert len(snap.id_conflicts) == 1
    assert set(snap.id_conflicts[0]) == {"main", "dup"}
    assert any("installation_id" in w for w in snap.warnings)


def test_save_api_provider_redacts_secret_in_env_command_display(tmp_path: Path) -> None:
    payload = {
        "version": 1,
        "configured": True,
        "root": str(tmp_path / ".cx"),
        "bin_dir": str(tmp_path / ".local" / "bin"),
        "shared_dir": None,
        "default_account": None,
        "accounts": [],
        "duplicates": [],
    }
    backend = FakeBackend(tmp_path, payload)
    cfg = ApiProviderConfig(
        account_name="myenv",
        base_url="https://api.env.test/v1",
        api_key="sk-very-secret-value-9999",
        model="gpt-5.4",
        auth_mode="env_key",
        env_key_name="OPENAI_API_KEY",
    )
    ok, cmds, msg = backend.save_api_provider(cfg, is_edit=False)
    assert ok is True
    assert "myenv" in msg
    env_cmds = [c for c in cmds if c.command[0] == "env"]
    assert len(env_cmds) == 1
    assert "sk-very-secret-value-9999" not in env_cmds[0].display_command
    assert "sk-v...9999" in env_cmds[0].display_command

    # 验证编辑时直接改名
    renamed_cfg = ApiProviderConfig(
        account_name="myenv-renamed",
        base_url="https://api.env.test/v1",
        api_key="",
        model="gpt-5.4",
        auth_mode="env_key",
        env_key_name="OPENAI_API_KEY",
    )
    ok2, cmds2, _ = backend.save_api_provider(renamed_cfg, is_edit=True, original_name="myenv")
    assert ok2 is True
    assert any(c.command[:3] == ["rename", "myenv", "myenv-renamed"] for c in cmds2)
