"""handoff.py 单元测试：rollout 离线清洗、身份与加密字段剥离、Git 现场与保存文件。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from multi_codex_tui.handoff import (
    build_handoff_document,
    collect_git_snapshot,
    list_account_sessions,
    save_handoff_file,
)


def _write_sample_rollout(path: Path, cwd: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {
            "timestamp": "2026-12-12T20:00:00Z",
            "type": "session_meta",
            "payload": {
                "account_scoped": True,
                "creator_user_id": "user-SECRET-AAA111",
                "creator_account_id": "acct-SECRET-BBB222",
                "session_id": "sess-SECRET-CCC333",
                "cwd": str(cwd),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "compaction",
                "encrypted_content": "ENCRYPTED_COMPACTION_BLOB_XYZ999",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "INTERNAL_DEV_SYSTEM_PROMPT"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "<environment_context>noise</environment_context>"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": "请重构支付模块并修掉测试，临时 key 是 sk-leakshouldberedacted123456",
                    }
                ],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "encrypted_content": "ENCRYPTED_REASONING_BLOB_QWE888",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "已完成 pay.py 重构，下一步需要补齐退款超时单测。"}],
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "task_complete",
                "last_agent_message": "已完成 pay.py 重构，下一步需要补齐退款超时单测。",
            },
        },
    ]
    with path.open("w", encoding="utf-8") as handle:
        for item in lines:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def test_list_and_sanitize_rollout_strips_all_identity_and_encrypted_data(tmp_path: Path) -> None:
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    # 初始化真实临时 git 仓库并制造未提交改动
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True, capture_output=True)
    (repo / "pay.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "pay.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    (repo / "pay.py").write_text("x = 2\n", encoding="utf-8")

    acc_dir = tmp_path / ".cx" / "main"
    rollout = acc_dir / "sessions" / "2026" / "12" / "rollout-demo.jsonl"
    _write_sample_rollout(rollout, repo)

    sessions = list_account_sessions(acc_dir)
    assert len(sessions) == 1
    assert "重构支付模块" in sessions[0].title
    assert sessions[0].has_compaction is True
    assert sessions[0].message_count == 2

    doc = build_handoff_document(rollout, source_account="main", include_git=True)
    md = doc.prompt_markdown

    # 绝不允许出现旧号身份、加密密文、developer 系统指令或明文 sk- Key
    for forbidden in (
        "user-SECRET-AAA111",
        "acct-SECRET-BBB222",
        "sess-SECRET-CCC333",
        "ENCRYPTED_COMPACTION_BLOB_XYZ999",
        "ENCRYPTED_REASONING_BLOB_QWE888",
        "INTERNAL_DEV_SYSTEM_PROMPT",
        "sk-leakshouldberedacted123456",
        "<environment_context>",
    ):
        assert forbidden not in md

    assert "[REDACTED_SECRET]" in md
    assert "已完成 pay.py 重构" in md
    assert doc.dropped_encrypted_blocks == 2
    assert doc.had_compaction is True
    assert doc.git.available is True
    assert "pay.py" in doc.git.status_short
    assert "pay.py" in md

    ok, msg = save_handoff_file(doc)
    assert ok is True
    assert (repo / ".codex-handoff.md").exists()


def test_collect_git_snapshot_handles_non_repo(tmp_path: Path) -> None:
    snap = collect_git_snapshot(str(tmp_path))
    assert snap.available is False
