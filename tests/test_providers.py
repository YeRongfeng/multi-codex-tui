"""providers.py 单元测试：粘贴解析、无损 TOML 编辑、脱敏与 /models 测速。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import tomlkit

from multi_codex_tui.providers import (
    KEEP_TOKEN_PLACEHOLDER,
    ApiProviderConfig,
    apply_api_provider,
    build_editable_toml_text,
    inspect_account_provider,
    make_provider_id,
    mask_secret,
    parse_pasted_config,
    probe_provider,
    read_redacted_files,
    read_stored_api_key,
    suggest_unique_account_name,
    validate_account_name,
    validate_toml_text,
)


def test_mask_secret_and_validators() -> None:
    assert mask_secret("") == ""
    assert mask_secret("short") == "****"
    assert mask_secret("sk-1234567890abcdef") == "sk-1...cdef"

    assert validate_account_name("relay-a") is None
    assert validate_account_name("user@example.com") is None
    assert validate_account_name("") is not None
    assert validate_account_name("-bad") is not None
    assert validate_account_name("bad name") is not None

    assert make_provider_id("Relay-A") == "relay-a"
    assert make_provider_id("openai") == "openai_custom"
    assert make_provider_id("123hub") == "p_123hub"


def test_parse_pasted_mixed_toml_and_json() -> None:
    raw = """
    ```toml
    model_provider = "myrelay"
    model = "gpt-5.4"
    model_reasoning_effort = "high"

    [model_providers.myrelay]
    name = "My Relay"
    base_url = "https://relay.example.com/v1/"
    wire_api = "responses"
    requires_openai_auth = true
    ```
    {"auth_mode": "apikey", "OPENAI_API_KEY": "sk-test-super-secret-9999"}
    """
    parsed = parse_pasted_config(raw)
    assert parsed["provider_id"] == "myrelay"
    assert parsed["account_name"] == "myrelay"
    assert parsed["display_name"] == "My Relay"
    assert parsed["base_url"] == "https://relay.example.com/v1"
    assert parsed["model"] == "gpt-5.4"
    assert parsed["reasoning_effort"] == "high"
    assert parsed["wire_api"] == "responses"
    assert parsed["auth_mode"] == "auth_json"
    assert parsed["api_key"] == "sk-test-super-secret-9999"


def test_parse_pasted_generic_openai_provider_prefers_domain_name() -> None:
    raw = """
    model_provider = "OpenAI"
    model = "gpt-6.3-astra"
    [model_providers.OpenAI]
    name = "OpenAI"
    base_url = "https://relayhub.example.com/v1"
    wire_api = "responses"
    requires_openai_auth = true
    {"OPENAI_API_KEY": "sk-dummyrelaykey123456"}
    """
    parsed = parse_pasted_config(raw)
    assert parsed["account_name"] == "relayhub"
    assert suggest_unique_account_name("relayhub", ["main", "relayhub"]) == "relayhub-2"
    assert suggest_unique_account_name("relayhub", ["relayhub", "relayhub-2"]) == "relayhub-3"


def test_parse_and_apply_full_toml_with_bearer_token_and_extra_sections(tmp_path: Path) -> None:
    raw = """
model_provider = "OpenAI"
model = "gpt-6.1-sol"
review_model = "gpt-6.1-sol"
web_search = "live"

[sandbox_workspace_write]
network_access = true

[model_providers.OpenAI]
name = "OpenAI"
base_url = "https://www.gateway.example.net/v1"
model_catalog_url = "https://www.gateway.example.net/v1/models"
wire_api = "responses"
requires_openai_auth = false
experimental_bearer_token = "sk-d2sampletoken9876543210"
http_headers = { "x-openai-actor-authorization" = "local-image-extension" }

[features]
api_key_model_discovery = true
image_generation = true
goals = true
"""
    parsed = parse_pasted_config(raw)
    assert parsed["account_name"] == "gateway"
    assert parsed["model"] == "gpt-6.1-sol"
    assert parsed["review_model"] == "gpt-6.1-sol"
    assert parsed["web_search"] == "live"
    assert parsed["sandbox_network_access"] == "true"
    assert parsed["base_url"] == "https://www.gateway.example.net/v1"
    assert parsed["auth_mode"] == "bearer_token"
    assert parsed["api_key"] == "sk-d2sampletoken9876543210"
    assert parsed["model_catalog_url"] == "https://www.gateway.example.net/v1/models"
    assert "raw_toml_template" in parsed
    # 模板给高级编辑器展示时已将明文 token 替换为安全占位符
    assert "sk-d2sampletoken9876543210" not in parsed["raw_toml_template"]
    assert KEEP_TOKEN_PLACEHOLDER in parsed["raw_toml_template"]

    # 验证补齐的 ultra / persistent / none 推理档位均可正常解析并写回
    for effort_val in ("none", "ultra", "persistent"):
        p_eff = parse_pasted_config(f'model_reasoning_effort = "{effort_val}"\nmodel = "gpt-6.3-astra"\n')
        assert p_eff["reasoning_effort"] == effort_val

    acc_dir = tmp_path / "gateway"
    cfg = ApiProviderConfig(
        account_name="gateway",
        display_name=parsed["display_name"],
        provider_id=parsed["provider_id"],
        base_url=parsed["base_url"],
        api_key=parsed["api_key"],
        model=parsed["model"],
        review_model=parsed["review_model"],
        web_search=parsed["web_search"],
        service_tier="fast",
        model_verbosity="medium",
        approval_policy="on-request",
        approvals_reviewer="auto_review",
        sandbox_mode="workspace-write",
        sandbox_network_access=parsed["sandbox_network_access"],
        windows_sandbox="unelevated",
        wire_api=parsed["wire_api"],
        auth_mode=parsed["auth_mode"],
        raw_toml_template=parsed["raw_toml_template"],
        model_catalog_url=parsed["model_catalog_url"],
        http_headers=json.loads(parsed["http_headers_json"]),
    )
    cfg_path, auth_path = apply_api_provider(acc_dir, cfg)
    assert auth_path is None
    doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    assert doc["review_model"] == "gpt-6.1-sol"
    assert doc["web_search"] == "live"
    assert doc["service_tier"] == "fast"
    assert doc["model_verbosity"] == "medium"
    assert doc["approval_policy"] == "on-request"
    assert doc["approvals_reviewer"] == "auto_review"
    assert doc["sandbox_mode"] == "workspace-write"
    assert doc["sandbox_workspace_write"]["network_access"] is True
    assert doc["windows"]["sandbox"] == "unelevated"
    assert doc["features"]["api_key_model_discovery"] is True
    assert doc["features"]["image_generation"] is True
    assert doc["features"]["goals"] is True
    pt = doc["model_providers"]["OpenAI"]
    assert pt["requires_openai_auth"] is False
    assert pt["experimental_bearer_token"] == "sk-d2sampletoken9876543210"
    assert pt["model_catalog_url"] == "https://www.gateway.example.net/v1/models"
    assert pt["http_headers"]["x-openai-actor-authorization"] == "local-image-extension"

    insp = inspect_account_provider(acc_dir)
    assert insp.is_api_profile is True
    assert insp.review_model == "gpt-6.1-sol"
    assert insp.web_search == "live"
    assert insp.service_tier == "fast"
    assert insp.model_verbosity == "medium"
    assert insp.approval_policy == "on-request"
    assert insp.approvals_reviewer == "auto_review"
    assert insp.sandbox_mode == "workspace-write"
    assert insp.sandbox_network_access is True
    assert insp.windows_sandbox == "unelevated"
    assert insp.enabled_features == ["api_key_model_discovery", "goals", "image_generation"]
    assert insp.auth_mode == "bearer_token"
    assert insp.has_api_key is True
    assert insp.masked_api_key == "sk-d...3210"
    assert insp.model_catalog_url == "https://www.gateway.example.net/v1/models"
    assert insp.http_headers == {"x-openai-actor-authorization": "local-image-extension"}
    assert read_stored_api_key(acc_dir) == "sk-d2sampletoken9876543210"

    # 验证高级编辑器安全占位符：改 [features] 且留空 api_key 保存时，真实 bearer token 无损还原
    editable = build_editable_toml_text(acc_dir)
    assert "sk-d2sampletoken9876543210" not in editable
    assert KEEP_TOKEN_PLACEHOLDER in editable
    edited_toml = editable.replace("goals = true", "goals = false\nmulti_agent = true")
    assert validate_toml_text(edited_toml) is None
    assert validate_toml_text("bad = [unclosed") is not None

    cfg2 = ApiProviderConfig(
        account_name="gateway",
        display_name="OpenAI",
        provider_id="OpenAI",
        base_url="https://www.gateway.example.net/v1",
        api_key="",  # 留空保持原 Key
        model="gpt-6.3-astra",
        review_model="gpt-6.3-astra",
        web_search="live",
        wire_api="responses",
        auth_mode="bearer_token",
        raw_toml_template=edited_toml,
        model_catalog_url="https://www.gateway.example.net/v1/models",
    )
    apply_api_provider(acc_dir, cfg2)
    doc2 = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    assert doc2["model"] == "gpt-6.3-astra"
    assert doc2["review_model"] == "gpt-6.3-astra"
    assert doc2["features"]["goals"] is False
    assert doc2["features"]["multi_agent"] is True
    assert doc2["model_providers"]["OpenAI"]["experimental_bearer_token"] == "sk-d2sampletoken9876543210"

    redacted_cfg, _ = read_redacted_files(acc_dir)
    assert "sk-d2sampletoken9876543210" not in redacted_cfg
    assert "sk-d...3210" in redacted_cfg


def test_keep_chatgpt_mode_never_overwrites_oauth_auth_json(tmp_path: Path) -> None:
    acc_dir = tmp_path / "main"
    acc_dir.mkdir()
    oauth_payload = '{"tokens": {"id_token": "jwt.payload.sig"}}'
    (acc_dir / "auth.json").write_text(oauth_payload, encoding="utf-8")

    cfg = ApiProviderConfig(
        account_name="main",
        model="gpt-6.3-astra",
        review_model="gpt-6.1-sol",
        web_search="live",
        auth_mode="keep_chatgpt",
    )
    cfg_path, written_auth = apply_api_provider(acc_dir, cfg)
    assert written_auth is None
    assert (acc_dir / "auth.json").read_text(encoding="utf-8") == oauth_payload
    doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    assert doc["review_model"] == "gpt-6.1-sol"
    assert doc["web_search"] == "live"


def test_parse_pasted_env_and_bare_lines() -> None:
    raw = """
    export OPENAI_BASE_URL="https://api.custom.dev/v1"
    $env:OPENAI_API_KEY="sk-envsecretkey123456"
    MODEL=o3-pro
    """
    parsed = parse_pasted_config(raw)
    assert parsed["base_url"] == "https://api.custom.dev/v1"
    assert parsed["api_key"] == "sk-envsecretkey123456"
    assert parsed["model"] == "o3-pro"
    assert parsed["account_name"] == "custom"


def test_apply_api_provider_preserves_existing_toml_and_strips_codex_home(tmp_path: Path) -> None:
    src_cfg = tmp_path / "src_config.toml"
    src_cfg.write_text(
        """# 顶部自定义注释
model = "old-model"
model_provider = "old_provider"

[projects.'C:\\work\\demo']
trust_level = "trusted"

[mcp_servers.node_repl.env]
CODEX_HOME = 'C:\\Users\\demo\\.codex'
KEEP_ME = "1"
""",
        encoding="utf-8",
    )

    acc_dir = tmp_path / "relay-a"
    cfg = ApiProviderConfig(
        account_name="relay-a",
        display_name="Relay A",
        base_url="https://api.relay-a.test/v1/",
        api_key="sk-secret-key-abcd1234",
        model="gpt-5.4",
        reasoning_effort="high",
        wire_api="responses",
        auth_mode="auth_json",
    )
    cfg_path, auth_path = apply_api_provider(acc_dir, cfg, source_config_path=src_cfg)
    assert cfg_path.exists()
    assert auth_path is not None and auth_path.exists()

    written_text = cfg_path.read_text(encoding="utf-8")
    assert "# 顶部自定义注释" in written_text
    doc = tomlkit.parse(written_text)
    assert doc["model"] == "gpt-5.4"
    assert doc["model_reasoning_effort"] == "high"
    assert doc["model_provider"] == "relay-a"
    assert doc["model_providers"]["relay-a"]["base_url"] == "https://api.relay-a.test/v1"
    assert doc["model_providers"]["relay-a"]["wire_api"] == "responses"
    assert doc["model_providers"]["relay-a"]["requires_openai_auth"] is True
    # 保留了 projects 与 mcp_servers，但剥离了硬编码 CODEX_HOME
    assert doc["projects"]["C:\\work\\demo"]["trust_level"] == "trusted"
    assert "CODEX_HOME" not in doc["mcp_servers"]["node_repl"]["env"]
    assert doc["mcp_servers"]["node_repl"]["env"]["KEEP_ME"] == "1"

    auth_data = json.loads(auth_path.read_text(encoding="utf-8"))
    assert auth_data == {"auth_mode": "apikey", "OPENAI_API_KEY": "sk-secret-key-abcd1234"}

    # 检查脱敏巡检与预览不泄露完整密钥
    insp = inspect_account_provider(acc_dir)
    assert insp.is_api_profile is True
    assert insp.endpoint_host == "api.relay-a.test/v1"
    assert insp.model == "gpt-5.4"
    assert insp.has_api_key is True
    assert insp.masked_api_key == "sk-s...1234"

    redacted_cfg, redacted_auth = read_redacted_files(acc_dir)
    assert "sk-secret-key-abcd1234" not in redacted_auth
    assert "sk-s...1234" in redacted_auth
    assert "relay-a" in redacted_cfg


def test_apply_api_provider_env_key_mode_and_official_reset(tmp_path: Path) -> None:
    acc_dir = tmp_path / "env-relay"
    cfg = ApiProviderConfig(
        account_name="env-relay",
        base_url="https://env.example.com/v1",
        api_key="",
        model="gpt-5",
        auth_mode="env_key",
        env_key_name="MY_RELAY_KEY",
    )
    cfg_path, auth_path = apply_api_provider(acc_dir, cfg)
    assert auth_path is None
    doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    assert doc["model_providers"]["env-relay"]["requires_openai_auth"] is False
    assert doc["model_providers"]["env-relay"]["env_key"] == "MY_RELAY_KEY"

    insp = inspect_account_provider(acc_dir, env_keys=["MY_RELAY_KEY"])
    assert insp.is_api_profile is True
    assert insp.auth_mode == "env_key"
    assert insp.has_api_key is True
    assert insp.masked_api_key == "env:MY_RELAY_KEY"

    # 切回官方直连（base_url 留空）时移除 model_provider
    official_cfg = ApiProviderConfig(
        account_name="env-relay",
        base_url="",
        api_key="sk-official-key-987654",
        model="o3",
        auth_mode="auth_json",
    )
    apply_api_provider(acc_dir, official_cfg)
    doc2 = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    assert "model_provider" not in doc2
    assert doc2["model"] == "o3"


def test_probe_provider_local_http_server_and_v1_fallback() -> None:
    received_auth: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            received_auth.append(self.headers.get("Authorization", ""))
            if self.path == "/v1/models":
                body = json.dumps({"data": [{"id": "gpt-5.4"}, {"id": "o3-mini"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 不带 /v1，验证先请求 /models 404 后自动回退 /v1/models 成功
        res = probe_provider(f"http://127.0.0.1:{port}", "sk-probe-123456", proxy="off", timeout=3.0)
        assert res.ok is True
        assert res.status_code == 200
        assert res.models == ["gpt-5.4", "o3-mini"]
        assert res.url_tested.endswith("/v1/models")
        assert "Bearer sk-probe-123456" in received_auth
    finally:
        server.shutdown()
        server.server_close()


def test_probe_provider_extracts_http_403_json_reason() -> None:
    class Handler403(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"code": "MODEL_LIST_DISABLED", "message": "Key not allowed for /models"}).encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler403)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        res = probe_provider(f"http://127.0.0.1:{port}/v1", "sk-test-123456", proxy="off", timeout=3.0)
        assert res.ok is False
        assert res.status_code == 403
        assert res.error is not None
        assert "MODEL_LIST_DISABLED" in res.error
        assert "Key not allowed for /models" in res.error
    finally:
        server.shutdown()
        server.server_close()
