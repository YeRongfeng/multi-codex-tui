"""API 渠道与 Codex config.toml 全量配置管理：粘贴解析、无损合并、TOML 校验、测速与脱敏预览。"""

from __future__ import annotations

import json
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

import tomlkit
from tomlkit.toml_document import TOMLDocument

ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]*$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
KEEP_TOKEN_PLACEHOLDER = "__MCX_KEEP_EXISTING_BEARER_TOKEN__"

# 对齐 OpenAI Codex 官方文档与本机 26.1209 支持的配置取值
REASONING_EFFORTS = ("", "none", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
VERBOSITY_OPTIONS = ("", "low", "medium", "high")
SERVICE_TIER_OPTIONS = ("", "default", "fast", "priority", "flex")
WEB_SEARCH_OPTIONS = ("", "cached", "live", "disabled")
APPROVAL_POLICY_OPTIONS = ("", "on-request", "never")
APPROVALS_REVIEWER_OPTIONS = ("", "user", "auto_review")
SANDBOX_MODE_OPTIONS = ("", "read-only", "workspace-write", "danger-full-access")
WINDOWS_SANDBOX_OPTIONS = ("", "unelevated", "elevated")
NETWORK_ACCESS_OPTIONS = ("", "true", "false")
WIRE_API_OPTIONS = ("responses", "chat")
AUTH_MODE_OPTIONS = ("auth_json", "bearer_token", "env_key", "keep_chatgpt")

_GENERIC_PROVIDER_NAMES = {
    "openai",
    "custom",
    "default",
    "codex",
    "api",
    "relay",
    "proxy",
    "provider",
    "gpt",
}


@dataclass
class ApiProviderConfig:
    """新建或更新一个 Codex 账号/API 渠道的完整配置表单数据。"""

    account_name: str
    display_name: str = ""
    provider_id: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    review_model: str = ""
    reasoning_effort: str = ""
    model_verbosity: str = ""
    service_tier: str = ""
    web_search: str = ""
    approval_policy: str = ""
    approvals_reviewer: str = ""
    sandbox_mode: str = ""
    sandbox_network_access: str = ""  # "" | "true" | "false"
    windows_sandbox: str = ""  # "" | "unelevated" | "elevated"
    wire_api: str = "responses"
    auth_mode: str = "auth_json"  # "auth_json" | "bearer_token" | "env_key" | "keep_chatgpt"
    env_key_name: str = "OPENAI_API_KEY"
    proxy: str = "inherit"
    copy_config_from: Optional[str] = None
    raw_toml_template: Optional[str] = None
    model_catalog_url: str = ""
    http_headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ProviderInspection:
    """对某个账号目录的 config.toml 与 auth.json 的脱敏检查结果。"""

    is_api_profile: bool = False
    provider_id: Optional[str] = None
    display_name: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    review_model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    model_verbosity: Optional[str] = None
    service_tier: Optional[str] = None
    web_search: Optional[str] = None
    approval_policy: Optional[str] = None
    approvals_reviewer: Optional[str] = None
    sandbox_mode: Optional[str] = None
    sandbox_network_access: Optional[bool] = None
    windows_sandbox: Optional[str] = None
    wire_api: Optional[str] = None
    auth_mode: str = "none"  # "auth_json" | "bearer_token" | "env_key" | "chatgpt" | "none"
    env_key_name: Optional[str] = None
    masked_api_key: Optional[str] = None
    has_api_key: bool = False
    endpoint_host: Optional[str] = None
    model_catalog_url: Optional[str] = None
    http_headers: dict[str, str] = field(default_factory=dict)
    enabled_features: list[str] = field(default_factory=list)
    permission_denied: bool = False


@dataclass
class ProbeResult:
    """API 渠道连通性测速与 /models 拉取结果。"""

    ok: bool
    status_code: Optional[int]
    latency_ms: int
    models: list[str] = field(default_factory=list)
    error: Optional[str] = None
    url_tested: str = ""


def mask_secret(secret: Optional[str]) -> str:
    """对 API Key 或 token 做严格脱敏展示。"""
    if not secret:
        return ""
    value = secret.strip()
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}...{value[-4:]}"


def validate_account_name(name: str) -> Optional[str]:
    """校验账号/渠道名称是否符合 multi-codex 规则，合法返回 None。"""
    cleaned = name.strip()
    if not cleaned:
        return "账号名称不能为空"
    if not ACCOUNT_NAME_RE.match(cleaned):
        return "名称须以字母或数字开头，仅允许字母、数字及 ._@+-"
    return None


def validate_toml_text(text: str) -> Optional[str]:
    """校验高级编辑器里的 TOML 语法，合法返回 None，否则返回可读错误。"""
    if not text.strip():
        return None
    try:
        tomlkit.parse(text)
        return None
    except Exception as exc:
        return f"高级 TOML 语法错误：{exc}"


def make_provider_id(raw: str) -> str:
    """把渠道名转为合法的 TOML model_providers 键名（避免覆盖内置 openai）。"""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw.strip().lower()).strip("_-")
    if not slug or not slug[0].isalpha():
        slug = f"p_{slug}" if slug else "custom"
    if slug == "openai":
        slug = "openai_custom"
    return slug


def suggest_unique_account_name(base_name: str, existing_names: Sequence[str]) -> str:
    """根据已有账号列表自动生成不冲突的名称（如 gateway -> gateway-2）。"""
    cleaned = base_name.strip() or "api"
    if validate_account_name(cleaned) is not None:
        cleaned = make_provider_id(cleaned)
    existing_lower = {n.casefold() for n in existing_names}
    if cleaned.casefold() not in existing_lower:
        return cleaned
    idx = 2
    while f"{cleaned}-{idx}".casefold() in existing_lower:
        idx += 1
    return f"{cleaned}-{idx}"


def _derive_host_label(base_url: str) -> Optional[str]:
    host = urllib.parse.urlsplit(base_url).hostname or ""
    if not host:
        return None
    skip = {"api", "www", "com", "cn", "net", "org", "ai", "io", "cc", "co", "dev", "app", "top", "xyz", "me", "vip"}
    parts = [p for p in host.split(".") if p and p.lower() not in skip]
    chosen = parts[0] if parts else host.split(".")[0]
    if not chosen:
        return None
    slug = re.sub(r"[^A-Za-z0-9._+-]+", "-", chosen).strip("._+-")
    return slug if slug and slug[0].isalnum() else make_provider_id(chosen)


def normalize_base_url(url: str) -> str:
    """清理 base_url 首尾空格与末尾多余斜杠。"""
    cleaned = url.strip()
    while cleaned.endswith("/"):
        cleaned = cleaned[:-1]
    return cleaned


def short_endpoint(base_url: Optional[str]) -> Optional[str]:
    """把完整 URL 缩短成适合表格显示的 host + 路径片段。"""
    if not base_url:
        return None
    parsed = urllib.parse.urlsplit(base_url)
    host = parsed.netloc or parsed.path
    path = parsed.path if parsed.netloc else ""
    text = f"{host}{path}".rstrip("/")
    return text or base_url


def _atomic_write_text(path: Path, content: str, *, private: bool = False) -> None:
    """原子写入文本文件，避免中途崩溃损坏配置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        if private and os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        if private and os.name != "nt":
            os.chmod(path, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_toml_doc(path: Path) -> TOMLDocument:
    if not path.exists():
        return tomlkit.document()
    text = path.read_text(encoding="utf-8")
    return tomlkit.parse(text)


def _strip_hardcoded_codex_home(doc: TOMLDocument) -> None:
    """从复制来的 config.toml 中移除桌面端硬编码的 CODEX_HOME，防止多号串目录。"""
    mcp_servers = doc.get("mcp_servers")
    if isinstance(mcp_servers, dict):
        node_repl = mcp_servers.get("node_repl")
        if isinstance(node_repl, dict):
            env_table = node_repl.get("env")
            if isinstance(env_table, dict) and "CODEX_HOME" in env_table:
                del env_table["CODEX_HOME"]


def _read_auth_dict(auth_path: Path) -> tuple[Optional[dict[str, Any]], bool]:
    """返回 (解析后的 dict 或 None, 是否遇到权限拒绝)。"""
    try:
        if not auth_path.exists():
            return None, False
        raw = auth_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return (data if isinstance(data, dict) else None), False
    except PermissionError:
        return None, True
    except (OSError, ValueError):
        return None, False


def _read_bearer_tokens_from_doc(doc: TOMLDocument) -> dict[str, str]:
    """内部工具：提取各 model_providers 中已保存的 experimental_bearer_token，仅供安全还原/测速使用。"""
    tokens: dict[str, str] = {}
    providers_table = doc.get("model_providers")
    if isinstance(providers_table, dict):
        for pid, pt in providers_table.items():
            if isinstance(pt, dict):
                tok = pt.get("experimental_bearer_token")
                if isinstance(tok, str) and tok.strip() and tok.strip() != KEEP_TOKEN_PLACEHOLDER:
                    tokens[str(pid)] = tok.strip()
    return tokens


def read_stored_api_key(account_dir: str | Path) -> Optional[str]:
    """内部工具：从 auth.json 或 config.toml 的 experimental_bearer_token 读取已保存 Key，仅供测速使用，禁止回显。"""
    root = Path(account_dir)
    data, _ = _read_auth_dict(root / "auth.json")
    if data:
        key = data.get("OPENAI_API_KEY")
        if isinstance(key, str) and key.strip():
            return key.strip()

    cfg_path = root / "config.toml"
    try:
        if cfg_path.exists():
            doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
            tokens = _read_bearer_tokens_from_doc(doc)
            pid = doc.get("model_provider")
            if isinstance(pid, str) and pid in tokens:
                return tokens[pid]
            if tokens:
                return next(iter(tokens.values()))
    except Exception:
        pass
    return None


def build_editable_toml_text(account_dir: str | Path) -> str:
    """加载已有账号的 config.toml 供高级编辑器使用：把真实 bearer token 换成安全占位符，绝不明文暴露。"""
    cfg_path = Path(account_dir) / "config.toml"
    try:
        if not cfg_path.exists():
            return ""
        doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
        providers_table = doc.get("model_providers")
        if isinstance(providers_table, dict):
            for pt in providers_table.values():
                if isinstance(pt, dict) and isinstance(pt.get("experimental_bearer_token"), str):
                    pt["experimental_bearer_token"] = KEEP_TOKEN_PLACEHOLDER
        return tomlkit.dumps(doc)
    except Exception:
        return ""


def _sanitize_template_tokens(raw_toml: str) -> str:
    """将粘贴或编辑模板中的明文 experimental_bearer_token 替换为安全占位符用于展示。"""
    try:
        doc = tomlkit.parse(raw_toml)
    except Exception:
        return raw_toml
    providers_table = doc.get("model_providers")
    if isinstance(providers_table, dict):
        for pt in providers_table.values():
            if isinstance(pt, dict) and isinstance(pt.get("experimental_bearer_token"), str):
                pt["experimental_bearer_token"] = KEEP_TOKEN_PLACEHOLDER
    return tomlkit.dumps(doc)


def inspect_account_provider(
    account_dir: str | Path,
    env_keys: Sequence[str] = (),
) -> ProviderInspection:
    """只读检查账号目录的 config.toml 与 auth.json，返回完整脱敏配置摘要。"""
    root = Path(account_dir)
    info = ProviderInspection()

    try:
        exists = root.is_dir()
    except PermissionError:
        info.permission_denied = True
        return info
    if not exists:
        return info

    # 1. 解析 config.toml
    cfg_path = root / "config.toml"
    doc: Optional[TOMLDocument] = None
    try:
        if cfg_path.exists():
            doc = tomlkit.parse(cfg_path.read_text(encoding="utf-8"))
    except PermissionError:
        info.permission_denied = True
        return info
    except (OSError, Exception):
        doc = None

    if doc is not None:
        def _str_key(key: str) -> Optional[str]:
            val = doc.get(key)  # type: ignore[union-attr]
            return val.strip() if isinstance(val, str) and val.strip() else None

        info.model = _str_key("model")
        info.review_model = _str_key("review_model")
        info.reasoning_effort = _str_key("model_reasoning_effort")
        info.model_verbosity = _str_key("model_verbosity")
        info.service_tier = _str_key("service_tier")
        info.web_search = _str_key("web_search")
        info.approval_policy = _str_key("approval_policy")
        info.approvals_reviewer = _str_key("approvals_reviewer")
        info.sandbox_mode = _str_key("sandbox_mode")

        sw = doc.get("sandbox_workspace_write")
        if isinstance(sw, dict) and isinstance(sw.get("network_access"), bool):
            info.sandbox_network_access = bool(sw.get("network_access"))

        win_tbl = doc.get("windows")
        if isinstance(win_tbl, dict) and isinstance(win_tbl.get("sandbox"), str) and win_tbl["sandbox"].strip():
            info.windows_sandbox = win_tbl["sandbox"].strip()

        feat_tbl = doc.get("features")
        if isinstance(feat_tbl, dict):
            info.enabled_features = sorted(str(k) for k, v in feat_tbl.items() if v is True)

        provider_key = _str_key("model_provider")
        if provider_key:
            info.provider_id = provider_key
            providers_table = doc.get("model_providers")
            if isinstance(providers_table, dict) and info.provider_id in providers_table:
                pt = providers_table[info.provider_id]
                if isinstance(pt, dict):
                    name_val = pt.get("name")
                    base_val = pt.get("base_url")
                    wire_val = pt.get("wire_api")
                    env_key_val = pt.get("env_key")
                    req_auth = pt.get("requires_openai_auth")
                    bearer_val = pt.get("experimental_bearer_token")
                    catalog_val = pt.get("model_catalog_url")
                    headers_val = pt.get("http_headers")

                    info.display_name = str(name_val).strip() if name_val else info.provider_id
                    info.base_url = normalize_base_url(str(base_val)) if base_val else None
                    info.wire_api = str(wire_val).strip() if wire_val else "responses"
                    if isinstance(catalog_val, str) and catalog_val.strip():
                        info.model_catalog_url = catalog_val.strip()
                    if isinstance(headers_val, dict):
                        info.http_headers = {
                            str(k): str(v) for k, v in headers_val.items() if isinstance(k, str) and v is not None
                        }
                    if isinstance(env_key_val, str) and env_key_val.strip():
                        info.env_key_name = env_key_val.strip()
                    if isinstance(bearer_val, str) and bearer_val.strip():
                        info.auth_mode = "bearer_token"
                        info.has_api_key = True
                        info.masked_api_key = mask_secret(bearer_val)
                    elif req_auth is False or (info.env_key_name and req_auth is not True):
                        info.auth_mode = "env_key"
                    info.is_api_profile = True

    # 2. 检查 auth.json（立即脱敏）
    auth_data, denied = _read_auth_dict(root / "auth.json")
    if denied:
        info.permission_denied = True
        return info

    if auth_data:
        tokens = auth_data.get("tokens")
        api_key = auth_data.get("OPENAI_API_KEY")
        auth_mode_raw = str(auth_data.get("auth_mode") or "").lower()
        if isinstance(api_key, str) and api_key.strip():
            info.has_api_key = True
            info.masked_api_key = mask_secret(api_key)
            if info.auth_mode != "bearer_token":
                info.auth_mode = "auth_json"
            info.is_api_profile = True
        elif auth_mode_raw == "apikey":
            if info.auth_mode != "bearer_token":
                info.auth_mode = "auth_json"
            info.is_api_profile = True
        elif isinstance(tokens, dict) and tokens.get("id_token"):
            if info.auth_mode == "none":
                info.auth_mode = "chatgpt"

    # 3. 检查是否通过 multi-codex env 注入了 API Key
    env_key_set = set(env_keys)
    if info.auth_mode == "env_key" and info.env_key_name and info.env_key_name in env_key_set:
        info.has_api_key = True
        info.masked_api_key = f"env:{info.env_key_name}"
    elif not info.has_api_key and ("CODEX_API_KEY" in env_key_set or "OPENAI_API_KEY" in env_key_set):
        key_name = "CODEX_API_KEY" if "CODEX_API_KEY" in env_key_set else "OPENAI_API_KEY"
        info.auth_mode = "env_key"
        info.env_key_name = key_name
        info.has_api_key = True
        info.masked_api_key = f"env:{key_name}"
        info.is_api_profile = True

    if info.is_api_profile:
        info.endpoint_host = short_endpoint(info.base_url) or "api.openai.com/v1"
    return info


def _set_or_remove_top_str(doc: TOMLDocument, key: str, value: str) -> None:
    cleaned = value.strip()
    if cleaned:
        doc[key] = cleaned
    elif key in doc:
        del doc[key]


def render_merged_toml(
    cfg: ApiProviderConfig,
    *,
    base_doc: Optional[TOMLDocument] = None,
    existing_bearer_tokens: Optional[dict[str, str]] = None,
    mask_bearer_for_preview: bool = False,
) -> str:
    """根据基础 TOML 文档 + 表单字段无损合成最终 config.toml 文本。"""
    if cfg.raw_toml_template is not None and cfg.raw_toml_template.strip():
        doc = tomlkit.parse(cfg.raw_toml_template)
        _strip_hardcoded_codex_home(doc)
    elif base_doc is not None:
        doc = tomlkit.parse(tomlkit.dumps(base_doc))
    else:
        doc = tomlkit.document()

    # 若高级编辑器里带有占位符，先还原原有真实 token（预览时保留占位符）
    saved_tokens = dict(existing_bearer_tokens or {})
    if not mask_bearer_for_preview:
        providers_tbl_pre = doc.get("model_providers")
        if isinstance(providers_tbl_pre, dict):
            for pid, pt in providers_tbl_pre.items():
                if isinstance(pt, dict) and pt.get("experimental_bearer_token") == KEEP_TOKEN_PLACEHOLDER:
                    if str(pid) in saved_tokens:
                        pt["experimental_bearer_token"] = saved_tokens[str(pid)]
                    elif saved_tokens:
                        pt["experimental_bearer_token"] = next(iter(saved_tokens.values()))

    base_url = normalize_base_url(cfg.base_url)
    wire_api = cfg.wire_api.strip() or "responses"
    auth_mode = cfg.auth_mode if cfg.auth_mode in AUTH_MODE_OPTIONS else "auth_json"
    env_key_name = cfg.env_key_name.strip() or "OPENAI_API_KEY"
    if auth_mode == "env_key" and not ENV_KEY_RE.match(env_key_name):
        raise ValueError(f"非法的环境变量名: {env_key_name}")

    # 1. 顶层官方标准字段
    _set_or_remove_top_str(doc, "model", cfg.model)
    _set_or_remove_top_str(doc, "review_model", cfg.review_model)
    _set_or_remove_top_str(doc, "model_reasoning_effort", cfg.reasoning_effort)
    _set_or_remove_top_str(doc, "model_verbosity", cfg.model_verbosity)
    _set_or_remove_top_str(doc, "service_tier", cfg.service_tier)
    _set_or_remove_top_str(doc, "web_search", cfg.web_search)
    # 若原配置用了表形式的 granular approval_policy 且表单未覆盖，保留它；否则按字符串写回
    if cfg.approval_policy.strip():
        doc["approval_policy"] = cfg.approval_policy.strip()
    elif "approval_policy" in doc and isinstance(doc["approval_policy"], str):
        del doc["approval_policy"]
    _set_or_remove_top_str(doc, "approvals_reviewer", cfg.approvals_reviewer)
    _set_or_remove_top_str(doc, "sandbox_mode", cfg.sandbox_mode)

    # 2. [sandbox_workspace_write].network_access
    net_acc = cfg.sandbox_network_access.strip().lower()
    if net_acc in ("true", "false"):
        if "sandbox_workspace_write" not in doc or not isinstance(doc["sandbox_workspace_write"], dict):
            doc["sandbox_workspace_write"] = tomlkit.table()
        doc["sandbox_workspace_write"]["network_access"] = (net_acc == "true")
    elif "sandbox_workspace_write" in doc and isinstance(doc["sandbox_workspace_write"], dict):
        if "network_access" in doc["sandbox_workspace_write"]:
            del doc["sandbox_workspace_write"]["network_access"]
        if len(doc["sandbox_workspace_write"]) == 0:
            del doc["sandbox_workspace_write"]

    # 3. [windows].sandbox
    win_sb = cfg.windows_sandbox.strip()
    if win_sb:
        if "windows" not in doc or not isinstance(doc["windows"], dict):
            doc["windows"] = tomlkit.table()
        doc["windows"]["sandbox"] = win_sb
    elif "windows" in doc and isinstance(doc["windows"], dict):
        if "sandbox" in doc["windows"]:
            del doc["windows"]["sandbox"]
        if len(doc["windows"]) == 0:
            del doc["windows"]

    # 4. 自定义 Endpoint vs 官方 OpenAI API
    if base_url:
        existing_pid = doc.get("model_provider") if isinstance(doc.get("model_provider"), str) else ""
        if cfg.provider_id.strip():
            provider_id = cfg.provider_id.strip()
        elif existing_pid.strip():
            provider_id = existing_pid.strip()
        else:
            provider_id = make_provider_id(cfg.account_name)
        display_name = cfg.display_name.strip() or cfg.account_name.strip()
        doc["model_provider"] = provider_id

        if "model_providers" not in doc or not isinstance(doc["model_providers"], dict):
            doc["model_providers"] = tomlkit.table(is_super_table=True)

        providers_table = doc["model_providers"]
        if provider_id in providers_table and isinstance(providers_table[provider_id], dict):
            entry = providers_table[provider_id]
        else:
            entry = tomlkit.table()
            providers_table[provider_id] = entry

        entry["name"] = display_name
        entry["base_url"] = base_url
        entry["wire_api"] = wire_api
        if cfg.model_catalog_url.strip():
            entry["model_catalog_url"] = cfg.model_catalog_url.strip()
        elif "model_catalog_url" in entry:
            del entry["model_catalog_url"]
        if cfg.http_headers and "http_headers" not in entry:
            hdr_tbl = tomlkit.inline_table()
            for hk, hv in cfg.http_headers.items():
                hdr_tbl[hk] = hv
            entry["http_headers"] = hdr_tbl

        if auth_mode in ("auth_json", "keep_chatgpt"):
            entry["requires_openai_auth"] = True
            if "env_key" in entry:
                del entry["env_key"]
            if "experimental_bearer_token" in entry:
                del entry["experimental_bearer_token"]
        elif auth_mode == "bearer_token":
            entry["requires_openai_auth"] = False
            if "env_key" in entry:
                del entry["env_key"]
            if mask_bearer_for_preview:
                if cfg.api_key.strip() or entry.get("experimental_bearer_token") or saved_tokens:
                    entry["experimental_bearer_token"] = KEEP_TOKEN_PLACEHOLDER
            elif cfg.api_key.strip():
                entry["experimental_bearer_token"] = cfg.api_key.strip()
            elif entry.get("experimental_bearer_token") == KEEP_TOKEN_PLACEHOLDER:
                restored = saved_tokens.get(provider_id) or (next(iter(saved_tokens.values())) if saved_tokens else "")
                if restored:
                    entry["experimental_bearer_token"] = restored
        else:
            entry["requires_openai_auth"] = False
            entry["env_key"] = env_key_name
            if "experimental_bearer_token" in entry:
                del entry["experimental_bearer_token"]
    else:
        if "model_provider" in doc:
            del doc["model_provider"]

    return tomlkit.dumps(doc)


def apply_api_provider(
    account_dir: str | Path,
    cfg: ApiProviderConfig,
    *,
    source_config_path: Optional[str | Path] = None,
) -> tuple[Path, Optional[Path]]:
    """把完整配置无损写入账号目录的 config.toml 与（按需）auth.json。"""
    root = Path(account_dir)
    root.mkdir(parents=True, exist_ok=True)
    cfg_path = root / "config.toml"

    existing_doc = _load_toml_doc(cfg_path) if cfg_path.exists() else None
    existing_tokens = _read_bearer_tokens_from_doc(existing_doc) if existing_doc is not None else {}

    base_doc: Optional[TOMLDocument] = existing_doc
    if base_doc is None and source_config_path:
        src = Path(source_config_path)
        if src.exists():
            base_doc = _load_toml_doc(src)
            _strip_hardcoded_codex_home(base_doc)
            if "model_provider" in base_doc:
                del base_doc["model_provider"]

    rendered = render_merged_toml(
        cfg,
        base_doc=base_doc,
        existing_bearer_tokens=existing_tokens,
        mask_bearer_for_preview=False,
    )
    _atomic_write_text(cfg_path, rendered, private=(cfg.auth_mode == "bearer_token"))

    written_auth: Optional[Path] = None
    if cfg.auth_mode == "auth_json" and cfg.api_key.strip():
        auth_path = root / "auth.json"
        payload = {
            "auth_mode": "apikey",
            "OPENAI_API_KEY": cfg.api_key.strip(),
        }
        _atomic_write_text(auth_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n", private=True)
        written_auth = auth_path

    return cfg_path, written_auth


def parse_pasted_config(raw_text: str) -> dict[str, str]:
    """智能解析中转站/用户粘贴的 TOML、JSON、ENV 或混合配置文本（覆盖 OpenAI Codex 官方全量常用字段）。"""
    result: dict[str, str] = {}
    text = raw_text.strip()
    if not text:
        return result

    # 1. 提取所有 JSON 对象块
    remaining_for_toml = text
    for match in re.finditer(r"\{[^{}]*\}", text, flags=re.DOTALL):
        chunk = match.group(0)
        try:
            obj = json.loads(chunk)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        remaining_for_toml = remaining_for_toml.replace(chunk, "")
        for key_name in ("OPENAI_API_KEY", "api_key", "apiKey", "CODEX_API_KEY", "key"):
            val = obj.get(key_name)
            if isinstance(val, str) and val.strip():
                result.setdefault("api_key", val.strip())
                break
        for url_name in ("base_url", "baseUrl", "OPENAI_BASE_URL", "url", "endpoint"):
            val = obj.get(url_name)
            if isinstance(val, str) and val.strip():
                result.setdefault("base_url", normalize_base_url(val))
                break
        for model_name in ("model", "default_model", "defaultModel"):
            val = obj.get(model_name)
            if isinstance(val, str) and val.strip():
                result.setdefault("model", val.strip())
                break
        for name_key in ("name", "provider", "account_name"):
            val = obj.get(name_key)
            if isinstance(val, str) and val.strip():
                result.setdefault("display_name", val.strip())
                break

    # 2. 尝试用 tomlkit 解析剩余内容中的 TOML 片段
    cleaned_lines: list[str] = []
    for line in remaining_for_toml.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            continue
        if stripped.lower().startswith("export "):
            stripped = stripped[7:].strip()
        elif stripped.startswith("$env:"):
            stripped = stripped[5:].strip()
        cleaned_lines.append(stripped)

    toml_candidate = "\n".join(cleaned_lines)
    try:
        doc = tomlkit.parse(toml_candidate)
    except Exception:
        doc = None

    if doc is not None:
        top_str_map = {
            "model": "model",
            "review_model": "review_model",
            "model_reasoning_effort": "reasoning_effort",
            "model_verbosity": "model_verbosity",
            "service_tier": "service_tier",
            "web_search": "web_search",
            "approval_policy": "approval_policy",
            "approvals_reviewer": "approvals_reviewer",
            "sandbox_mode": "sandbox_mode",
            "model_provider": "provider_id",
        }
        for toml_key, out_key in top_str_map.items():
            val = doc.get(toml_key)
            if isinstance(val, str) and val.strip():
                result[out_key] = val.strip()

        sw = doc.get("sandbox_workspace_write")
        if isinstance(sw, dict) and isinstance(sw.get("network_access"), bool):
            result["sandbox_network_access"] = "true" if sw["network_access"] else "false"

        win_tbl = doc.get("windows")
        if isinstance(win_tbl, dict) and isinstance(win_tbl.get("sandbox"), str) and win_tbl["sandbox"].strip():
            result["windows_sandbox"] = win_tbl["sandbox"].strip()

        providers_table = doc.get("model_providers")
        if isinstance(providers_table, dict) and providers_table:
            pid = result.get("provider_id")
            if pid and pid in providers_table and isinstance(providers_table[pid], dict):
                chosen_id, pt = pid, providers_table[pid]
            else:
                chosen_id, pt = next(iter(providers_table.items()))
            if isinstance(pt, dict):
                result.setdefault("provider_id", str(chosen_id))
                if isinstance(pt.get("name"), str) and pt["name"].strip():
                    result["display_name"] = pt["name"].strip()
                if isinstance(pt.get("base_url"), str) and pt["base_url"].strip():
                    result["base_url"] = normalize_base_url(pt["base_url"])
                if isinstance(pt.get("model_catalog_url"), str) and pt["model_catalog_url"].strip():
                    result["model_catalog_url"] = pt["model_catalog_url"].strip()
                if isinstance(pt.get("http_headers"), dict) and pt["http_headers"]:
                    result["http_headers_json"] = json.dumps(
                        {str(k): str(v) for k, v in pt["http_headers"].items() if v is not None},
                        ensure_ascii=False,
                    )
                if isinstance(pt.get("wire_api"), str) and pt["wire_api"].strip():
                    result["wire_api"] = pt["wire_api"].strip()
                if isinstance(pt.get("env_key"), str) and pt["env_key"].strip():
                    result["env_key_name"] = pt["env_key"].strip()
                bearer_tok = pt.get("experimental_bearer_token")
                if isinstance(bearer_tok, str) and bearer_tok.strip() and bearer_tok.strip() != KEEP_TOKEN_PLACEHOLDER:
                    result["api_key"] = bearer_tok.strip()
                    result["auth_mode"] = "bearer_token"
                else:
                    req_auth = pt.get("requires_openai_auth")
                    if req_auth is False:
                        result["auth_mode"] = "env_key"
                    elif req_auth is True:
                        result["auth_mode"] = "auth_json"

        # 顶层简易键
        if isinstance(doc.get("base_url"), str) and doc["base_url"].strip():
            result.setdefault("base_url", normalize_base_url(doc["base_url"]))
        if isinstance(doc.get("OPENAI_BASE_URL"), str) and doc["OPENAI_BASE_URL"].strip():
            result.setdefault("base_url", normalize_base_url(doc["OPENAI_BASE_URL"]))
        if isinstance(doc.get("OPENAI_API_KEY"), str) and doc["OPENAI_API_KEY"].strip():
            result.setdefault("api_key", doc["OPENAI_API_KEY"].strip())
        if isinstance(doc.get("CODEX_API_KEY"), str) and doc["CODEX_API_KEY"].strip():
            result.setdefault("api_key", doc["CODEX_API_KEY"].strip())

        if toml_candidate.strip() and len(doc) > 0:
            result["raw_toml_template"] = _sanitize_template_tokens(toml_candidate.strip() + "\n")

    # 3. 正则兜底：提取 ENV 风格键值对与裸 URL / sk- Key
    kv_pattern = re.compile(r"""^\s*(?:export\s+|\$env:)?([A-Za-z0-9_.-]+)\s*[:=]\s*["']?([^"'\r\n#]+?)["']?\s*(?:#.*)?$""")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("```"):
            continue
        m = kv_pattern.match(line)
        if m:
            k, v = m.group(1).strip(), m.group(2).strip().rstrip(",")
            kl = k.lower()
            if kl in ("openai_api_key", "codex_api_key", "api_key", "apikey", "key", "experimental_bearer_token"):
                if v != KEEP_TOKEN_PLACEHOLDER:
                    result.setdefault("api_key", v)
                if kl == "experimental_bearer_token":
                    result["auth_mode"] = "bearer_token"
            elif kl in ("openai_base_url", "base_url", "baseurl", "api_base", "endpoint", "url"):
                if v.startswith(("http://", "https://")):
                    result.setdefault("base_url", normalize_base_url(v))
            elif kl == "model_catalog_url" and v.startswith(("http://", "https://")):
                result.setdefault("model_catalog_url", v)
            elif kl in ("model", "default_model"):
                result.setdefault("model", v)
            elif kl == "review_model":
                result.setdefault("review_model", v)
            elif kl == "model_reasoning_effort":
                result.setdefault("reasoning_effort", v)
            elif kl == "model_verbosity":
                result.setdefault("model_verbosity", v)
            elif kl == "service_tier":
                result.setdefault("service_tier", v)
            elif kl == "web_search":
                result.setdefault("web_search", v)
            elif kl == "approval_policy":
                result.setdefault("approval_policy", v)
            elif kl == "approvals_reviewer":
                result.setdefault("approvals_reviewer", v)
            elif kl == "sandbox_mode":
                result.setdefault("sandbox_mode", v)
            elif kl == "model_provider":
                result.setdefault("provider_id", v)
            elif kl == "wire_api" and v in WIRE_API_OPTIONS:
                result.setdefault("wire_api", v)
            elif kl == "env_key" and ENV_KEY_RE.match(v):
                result.setdefault("env_key_name", v)
            elif kl == "name":
                result.setdefault("display_name", v)
            elif kl == "requires_openai_auth":
                if v.lower() == "false":
                    result.setdefault("auth_mode", "env_key")
                elif v.lower() == "true":
                    result.setdefault("auth_mode", "auth_json")
            continue

        if line.startswith(("http://", "https://")) and " " not in line:
            result.setdefault("base_url", normalize_base_url(line))
        elif re.match(r"^sk-[A-Za-z0-9._-]{12,}$", line):
            result.setdefault("api_key", line)

    pid = result.get("provider_id", "").strip()
    host_label = _derive_host_label(result["base_url"]) if result.get("base_url") else None
    if pid and pid.lower() not in _GENERIC_PROVIDER_NAMES:
        result.setdefault("account_name", pid)
    elif host_label:
        result["account_name"] = host_label
    elif pid:
        result.setdefault("account_name", pid)

    return result


def _build_proxy_opener(proxy: str) -> urllib.request.OpenerDirector:
    """按 multi-codex 代理语义构造 urllib opener。"""
    p = (proxy or "inherit").strip()
    ssl_ctx = ssl.create_default_context()
    https_handler = urllib.request.HTTPSHandler(context=ssl_ctx)
    if p == "off":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), https_handler)
    if p == "inherit" or not p:
        return urllib.request.build_opener(https_handler)
    proxy_url = f"http://127.0.0.1:{p}" if p.isdigit() else p
    if proxy_url.lower().startswith(("socks5://", "socks5h://")):
        raise ValueError("测速暂仅支持 HTTP/HTTPS 代理或直连，SOCKS 代理请用 CLI 实测")
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
        https_handler,
    )


def _extract_http_error_detail(exc: urllib.error.HTTPError) -> str:
    """从 HTTPError 响应体提取简短错误原因（如 JSON 的 code/message），避免只显示干巴巴的 HTTP 403。"""
    try:
        raw = exc.read(512).decode("utf-8", errors="replace").strip()
    except Exception:
        return ""
    if not raw:
        return ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                parts = [str(err.get(k)) for k in ("code", "type", "message") if err.get(k)]
                if parts:
                    return " - ".join(parts)[:140]
            parts = [str(data.get(k)) for k in ("code", "message", "detail", "error") if data.get(k)]
            if parts:
                return " - ".join(parts)[:140]
    except ValueError:
        pass
    if "<html" in raw.lower() or "<!doctype" in raw.lower():
        return "站点返回拦截/错误页（可尝试切换代理或直接保存使用）"
    first = " ".join(raw.split())
    return first[:120]


def probe_provider(
    base_url: str,
    api_key: str,
    *,
    proxy: str = "inherit",
    timeout: float = 8.0,
    catalog_url: Optional[str] = None,
    extra_headers: Optional[dict[str, str]] = None,
) -> ProbeResult:
    """向 model_catalog_url 或 <base_url>/models 发起轻量 GET 请求，返回连通状态、延迟与可用模型列表。"""
    clean_base = normalize_base_url(base_url) or DEFAULT_OPENAI_BASE_URL
    if not clean_base.startswith(("http://", "https://")):
        return ProbeResult(ok=False, status_code=None, latency_ms=0, error="Base URL 必须以 http:// 或 https:// 开头")

    candidates: list[str] = []
    if catalog_url and catalog_url.strip().startswith(("http://", "https://")):
        candidates.append(catalog_url.strip())
    default_models_url = f"{clean_base}/models"
    if default_models_url not in candidates:
        candidates.append(default_models_url)
    if not clean_base.rstrip("/").endswith("/v1"):
        v1_url = f"{clean_base}/v1/models"
        if v1_url not in candidates:
            candidates.append(v1_url)

    try:
        opener = _build_proxy_opener(proxy)
    except ValueError as exc:
        return ProbeResult(ok=False, status_code=None, latency_ms=0, error=str(exc), url_tested=candidates[0])

    headers = {
        "Accept": "application/json",
        "User-Agent": "multi-codex-tui/0.3",
    }
    if extra_headers:
        for hk, hv in extra_headers.items():
            if hk and hv is not None:
                headers[str(hk)] = str(hv)
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    last_result: Optional[ProbeResult] = None
    for idx, url in enumerate(candidates):
        req = urllib.request.Request(url, headers=headers, method="GET")
        start = time.monotonic()
        try:
            with opener.open(req, timeout=timeout) as resp:
                elapsed = int((time.monotonic() - start) * 1000)
                status = getattr(resp, "status", 200)
                raw = resp.read(2 * 1024 * 1024)
                models = _extract_model_ids(raw)
                return ProbeResult(
                    ok=True,
                    status_code=status,
                    latency_ms=elapsed,
                    models=models,
                    url_tested=url,
                )
        except urllib.error.HTTPError as exc:
            elapsed = int((time.monotonic() - start) * 1000)
            if exc.code == 404 and idx + 1 < len(candidates):
                last_result = ProbeResult(
                    ok=False,
                    status_code=exc.code,
                    latency_ms=elapsed,
                    error=f"HTTP {exc.code}: {exc.reason}",
                    url_tested=url,
                )
                continue
            detail = _extract_http_error_detail(exc)
            err_text = f"HTTP {exc.code}: {exc.reason}" + (f"（{detail}）" if detail else "")
            return ProbeResult(
                ok=False,
                status_code=exc.code,
                latency_ms=elapsed,
                error=err_text,
                url_tested=url,
            )
        except urllib.error.URLError as exc:
            elapsed = int((time.monotonic() - start) * 1000)
            return ProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"连接失败: {exc.reason}",
                url_tested=url,
            )
        except Exception as exc:
            elapsed = int((time.monotonic() - start) * 1000)
            return ProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"{type(exc).__name__}: {exc}",
                url_tested=url,
            )

    return last_result or ProbeResult(ok=False, status_code=None, latency_ms=0, error="未知错误")


def _extract_model_ids(raw_bytes: bytes) -> list[str]:
    """解析 OpenAI /models 响应中的模型 ID 列表。"""
    try:
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except ValueError:
        return []
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    seen: set[str] = set()
    models: list[str] = []
    for item in items:
        mid = item.get("id") if isinstance(item, dict) else (item if isinstance(item, str) else None)
        if isinstance(mid, str) and mid.strip() and mid not in seen:
            seen.add(mid)
            models.append(mid.strip())
    models.sort()
    return models


def _redact_json(obj: Any) -> Any:
    """递归对 JSON 中所有敏感密钥/令牌字段进行脱敏。"""
    secret_keywords = ("key", "token", "secret", "password", "authorization", "cookie")
    if isinstance(obj, dict):
        redacted: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if isinstance(v, str) and any(word in kl for word in secret_keywords):
                redacted[k] = mask_secret(v)
            else:
                redacted[k] = _redact_json(v)
        return redacted
    if isinstance(obj, list):
        return [_redact_json(item) for item in obj]
    return obj


def _redact_toml_text(text: str) -> str:
    """对 config.toml 中的 bearer_token / api_key / secret 等字段做行级脱敏。"""
    pattern = re.compile(
        r"""^(\s*[A-Za-z0-9_.-]*(?:key|token|secret|password)[A-Za-z0-9_.-]*\s*=\s*)(["'])([^"']+)(\2.*)$""",
        flags=re.IGNORECASE,
    )
    out_lines: list[str] = []
    for line in text.splitlines():
        m = pattern.match(line)
        if m:
            lhs = m.group(1).strip().lower()
            if lhs.startswith("env_key"):
                out_lines.append(line)
            else:
                out_lines.append(f"{m.group(1)}{m.group(2)}{mask_secret(m.group(3))}{m.group(4)}")
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def read_redacted_files(account_dir: str | Path) -> tuple[str, str]:
    """返回 (脱敏后的 config.toml 文本, 脱敏后的 auth.json 文本)。"""
    root = Path(account_dir)
    cfg_path = root / "config.toml"
    auth_path = root / "auth.json"

    try:
        if cfg_path.exists():
            cfg_text = _redact_toml_text(cfg_path.read_text(encoding="utf-8", errors="replace"))
        else:
            cfg_text = "# （该账号尚无 config.toml）"
    except PermissionError:
        cfg_text = "# 权限拒绝：无法读取 config.toml（请先修复目录权限）"
    except OSError as exc:
        cfg_text = f"# 读取失败：{exc}"

    try:
        if auth_path.exists():
            raw = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
            auth_text = json.dumps(_redact_json(raw), indent=2, ensure_ascii=False)
        else:
            auth_text = "// （该账号尚无 auth.json）"
    except PermissionError:
        auth_text = "// 权限拒绝：无法读取 auth.json（请先修复目录权限）"
    except (OSError, ValueError) as exc:
        auth_text = f"// 无法解析 auth.json：{exc}"

    return cfg_text, auth_text
