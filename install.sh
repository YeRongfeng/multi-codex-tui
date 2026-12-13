#!/usr/bin/env sh
# Linux / macOS / WSL 一键安装与更新脚本：同时装齐 multi-codex 与 mcx (multi-codex-tui)
#
# 远程一行安装或更新：
#   curl -fsSL https://raw.githubusercontent.com/YeRongfeng/multi-codex-tui/main/install.sh | sh
#
# 本地克隆后安装或更新：
#   ./install.sh
#   ./install.sh --editable
#   ./install.sh --update

set -eu

REPO="YeRongfeng/multi-codex-tui"
BRANCH="main"
EDITABLE=0
DO_UPDATE=0
SKIP_MULTI_CODEX=0

while [ $# -gt 0 ]; do
  case "$1" in
    --repo)
      REPO="$2"
      shift 2
      ;;
    --branch)
      BRANCH="$2"
      shift 2
      ;;
    --editable|-e)
      EDITABLE=1
      shift
      ;;
    --update|-u)
      DO_UPDATE=1
      shift
      ;;
    --skip-multi-codex)
      SKIP_MULTI_CODEX=1
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: install.sh [OPTIONS]
  --repo OWNER/REPO     GitHub 仓库（默认 YeRongfeng/multi-codex-tui）
  --branch BRANCH       分支名（默认 main）
  --editable, -e        本地源码可编辑安装
  --update, -u          先拉取最新源码再更新
  --skip-multi-codex    跳过 multi-codex 安装/升级
EOF
      exit 0
      ;;
    *)
      printf '[mcx-install] 未知参数: %s\n' "$1" >&2
      exit 2
      ;;
  esac
done

log() {
  printf '[mcx-install] %s\n' "$*"
}

warn() {
  printf '[mcx-install] WARN: %s\n' "$*" >&2
}

export PATH="$HOME/.local/bin:$PATH"

# 判断是否在本地仓库目录中执行
LOCAL_DIR=""
if [ -n "${0:-}" ] && [ -f "$0" ]; then
  SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
  if [ -f "$SCRIPT_DIR/pyproject.toml" ]; then
    LOCAL_DIR="$SCRIPT_DIR"
  fi
fi

if [ -n "$LOCAL_DIR" ] && [ "$DO_UPDATE" -eq 1 ] && [ -d "$LOCAL_DIR/.git" ]; then
  log "正在拉取最新源码 (git pull --ff-only)..."
  git -C "$LOCAL_DIR" pull --ff-only
fi

ensure_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  if [ -x "$HOME/.local/bin/uv" ]; then
    printf '%s\n' "$HOME/.local/bin/uv"
    return 0
  fi
  if command -v curl >/dev/null 2>&1; then
    log "未检测到 uv，正在安装 uv（隔离环境，不污染系统 Python）..."
    if curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; then
      export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
      if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
      fi
    else
      warn "自动安装 uv 失败，将回退尝试 pipx / pip3。"
    fi
  fi
  return 1
}

REPO_URL="git+https://github.com/${REPO}.git@${BRANCH}"

if UV_BIN=$(ensure_uv); then
  log "使用 uv: $UV_BIN"
  if [ "$SKIP_MULTI_CODEX" -eq 0 ]; then
    log "安装 / 升级底层依赖 multi-codex..."
    "$UV_BIN" tool install --upgrade multi-codex || warn "multi-codex 安装出现警告，继续安装 mcx..."
  fi
  if [ -n "$LOCAL_DIR" ]; then
    if [ "$EDITABLE" -eq 1 ]; then
      log "以可编辑模式安装本地 mcx: $LOCAL_DIR"
      "$UV_BIN" tool install --force --editable "$LOCAL_DIR"
    else
      log "从本地源码安装 mcx: $LOCAL_DIR"
      "$UV_BIN" tool install --force "$LOCAL_DIR"
    fi
  else
    log "从 GitHub 安装 / 更新 mcx: $REPO_URL"
    "$UV_BIN" tool install --force --reinstall "$REPO_URL"
  fi
elif command -v pipx >/dev/null 2>&1; then
  log "使用 pipx 安装..."
  if [ "$SKIP_MULTI_CODEX" -eq 0 ]; then
    pipx install --force multi-codex || true
  fi
  if [ -n "$LOCAL_DIR" ]; then
    if [ "$EDITABLE" -eq 1 ]; then
      pipx install --force --editable "$LOCAL_DIR"
    else
      pipx install --force "$LOCAL_DIR"
    fi
  else
    pipx install --force "$REPO_URL"
  fi
elif command -v python3 >/dev/null 2>&1; then
  log "使用 python3 -m pip --user 安装..."
  if [ "$SKIP_MULTI_CODEX" -eq 0 ]; then
    python3 -m pip install --user --upgrade multi-codex || true
  fi
  if [ -n "$LOCAL_DIR" ]; then
    if [ "$EDITABLE" -eq 1 ]; then
      python3 -m pip install --user -e "$LOCAL_DIR"
    else
      python3 -m pip install --user --upgrade "$LOCAL_DIR"
    fi
  else
    python3 -m pip install --user --upgrade "$REPO_URL"
  fi
else
  printf '[mcx-install] 错误：未找到 uv、pipx 或 python3，请先安装 Python 3.9+ 或 uv。\n' >&2
  exit 1
fi

printf '\n'
log "安装完成！"
if command -v multi-codex >/dev/null 2>&1; then
  printf '  multi-codex : %s\n' "$(multi-codex --version 2>&1 || true)"
fi
if command -v mcx >/dev/null 2>&1; then
  printf '  mcx         : %s\n' "$(mcx --version 2>&1 || true)"
else
  warn "$HOME/.local/bin 可能尚未加入 PATH，请将下面一行写入你的 shell 配置（~/.bashrc 或 ~/.zshrc）："
  printf '  export PATH="$HOME/.local/bin:$PATH"\n'
fi
printf '\n运行 `mcx` 即可启动交互界面；运行 `mcx update` 或在界面工具箱 [o] 中可随时一键更新。\n'
