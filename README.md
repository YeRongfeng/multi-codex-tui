# MCX (`multi-codex-tui`)

[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)

Codex 特供版跨平台多账号与 API 渠道切换器（人造 CC-Switch），基于 [`jakoes-wu/multi-codex`](https://github.com/jakoes-wu/multi-codex) 与 [Textual](https://textual.textualize.io/) 构建。

---

## 核心特性

- **现代双栏终端工作台（鼠标 + 键盘全交互）**：左侧升级为**双行账号卡片 + 分类筛选 + `/` 即时搜索**（一眼直看模型/域名或套餐/邮箱）；右侧采用 **Rich 网格真对齐分区卡片 + 彩色微标签芯片** 与**动态单主按钮操作栏**，84×24 窄终端同样无截断，兼容 Windows（PowerShell / Windows Terminal）与 Linux / macOS / SSH。
- **订阅号 + API 渠道彻底隔离**：每个 ChatGPT 订阅号与每个 API 中转渠道都拥有独立 `CODEX_HOME`（`~/.cx/<名称>`），`installation_id`、`auth.json` 和会话数据库完全隔离；顶栏常驻可点击的 **`✓ 隔离正常`** 状态胶囊，冲突即时标红并直达全表对比。
- **3 标签页 Codex 完整配置编辑器**：
  - 支持表单导入与**智能粘贴导入**（TOML / JSON / ENV 混贴自动解析并按域名防重名）。
  - 支持 `auth.json`、`experimental_bearer_token`（TOML 内嵌）、`env_key` 三种认证模式，且编辑订阅号时自动保护 OAuth `auth.json`。
  - 覆盖 OpenAI Codex 官方全量常用字段：`model`、`review_model`、8 档 `model_reasoning_effort`（含 `ultra` / `persistent`）、`web_search`、`service_tier`、`model_verbosity`、`approval_policy`、`approvals_reviewer`、`sandbox_mode`、`[sandbox_workspace_write].network_access`、`[windows].sandbox`。
  - 内置带 `tomlkit` 语法校验的 **高级 TOML 直编页**，完整保留 `[features]`、`http_headers`、`model_catalog_url`、`[mcp_servers]` 等任意扩展段，密钥自动占位保护不暴露明文。
  - 一键 `/models` 测速与模型下拉点选。
- **Windows / macOS 桌面端隔离启动**：Windows 自动探测 MSIX `OpenAI.Codex`，支持「双目录隔离启动」（独立 `CODEX_HOME` + 独立 `user-data-dir`，不串壳层 Cookie）与标准切号启动，切号前自动整树清理桌面端 `ChatGPT.exe` 进程防复活；macOS 调用 `multi-codex app`。
- **无关联任务接力（Handoff）**：离线只读解析 `sessions/**/rollout-*.jsonl`，彻底剥离 `creator_user_id`、`creator_account_id`、`session_id`、`encrypted_content` 等所有身份与加密字段，自动拼合项目 `git status` / `git diff --stat`，一键复制并可联动切号启动目标账号。
- **一键安装与 UI 内自更新**：跨平台一行脚本装齐 `multi-codex` + `mcx`，支持 `mcx update` 与界面内点击一键检查更新。

---

## 一行命令安装（新电脑直接装齐 `multi-codex` + `mcx`）

### Windows（普通权限 PowerShell，推荐）

```powershell
irm https://raw.githubusercontent.com/YeRongfeng/multi-codex-tui/main/install.ps1 | iex
```

> 请在**普通权限终端**运行安装和 `mcx`，避免以管理员权限创建 `~/.cx` 目录导致普通权限 Codex 桌面端访问受限。

### Linux / macOS / WSL

```bash
curl -fsSL https://raw.githubusercontent.com/YeRongfeng/multi-codex-tui/main/install.sh | sh
```

### 克隆源码本地安装

```bash
git clone https://github.com/YeRongfeng/multi-codex-tui.git
cd multi-codex-tui

# Windows PowerShell
.\install.ps1              # 或 .\install.ps1 -Editable

# Linux / macOS
./install.sh               # 或 ./install.sh --editable
```

---

## 启动与更新

```bash
mcx                        # 启动交互式界面
mcx check-update           # 检查 GitHub 是否有新版本
mcx update                 # 一键更新 mcx 到最新版
mcx update --with-multi-codex  # 同时升级底层 multi-codex
```

也可以在 `mcx` 界面内直接更新：
- 发现新版本时，顶栏会自动亮出 **`⬆ vX.Y.Z`** 胶囊按钮，点击即可更新；
- 或随时按 **`o`** 打开「工具箱」→ 点击 **「检查并更新 MCX」**。

---

## 快捷键速查

底栏常驻 7 项核心操作，全部低频功能收纳在 **`o` 工具箱** 中（同样保留单键直达）：

| 快捷键 | 功能 |
| --- | --- |
| `Enter` / 双击 | 将选中账号设为默认（自动检测并关闭运行中的 Codex 桌面端进程树） |
| `g` | 启动 Codex 桌面端（Windows 支持双目录隔离启动与标准切号启动） |
| `h` | 无关联任务接力（清洗 `rollout-*.jsonl` + `git diff` → 一键复制并可选切号） |
| `i` | 导入 API 渠道（支持完整 TOML / JSON / ENV 智能粘贴与测速拉模型） |
| `/` | 打开/关闭左侧实时搜索（按名称、模型、域名、邮箱秒筛，`Esc` 清空收起） |
| `o` | 打开运维工具箱（编辑配置、代理、ID 对比、脱敏预览、额度、体检、登录、CLI、管理、关进程、检查更新） |
| `e` / `t` / `a` | 编辑配置 / API 测速 / 新建订阅号 |
| `p` / `x` / `v` / `u` / `d` / `m` / `k` / `c` / `L` | 代理 / ID 对比 / 脱敏看配置 / 查额度 / 体检 / 账号管理 / 关进程 / 启 CLI / 完整日志 |
| `r` / `q` | 刷新 / 退出 |

---

## 本地开发与测试

```bash
uv run --extra dev pytest -v
```

## 许可证

[MIT](LICENSE)
