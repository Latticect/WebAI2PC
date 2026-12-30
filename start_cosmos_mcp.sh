#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUTF8=1

if [[ ! -f "${SCRIPT_DIR}/src/cosmos_mcp/__init__.py" ]]; then
    echo "未找到 src/cosmos_mcp/__init__.py。请先将压缩包完整解压到任意目录，再进入解压后的目录运行 ./start_cosmos_mcp.sh。" >&2
    exit 1
fi

export COSMOS_REPO_SRC="${SCRIPT_DIR}/src"
export PYTHONPATH="${SCRIPT_DIR}/src:${PYTHONPATH:-}"
STATE_ROOT="${COSMOS_MCP_STATE_DIR:-${LOCALPC_MCP_STATE_DIR:-${HOME}/.cosmos-mcp}}"

probe_py() {
    local cand="$1"
    if [[ -n "${cand}" && "${cand}" != */* ]]; then
        cand="$(command -v "${cand}" 2>/dev/null || true)"
    fi
    [[ -n "${cand}" && -x "${cand}" ]] || return 1
    "${cand}" -B -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 14) else 1)" >/dev/null 2>&1
}

probe_core_deps() {
    local cand="$1"
    probe_py "${cand}" || return 1
    "${cand}" -B -c "import mcp, starlette, uvicorn, websockets, pydantic, multipart, cryptography" >/dev/null 2>&1
}

find_uv() {
    local u
    u="$(command -v uv 2>/dev/null || true)"
    if [[ -n "${u}" && -x "${u}" ]]; then
        echo "${u}"
        return 0
    fi
    for u in "${HOME}/.local/bin/uv" "${HOME}/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
        if [[ -x "${u}" ]]; then
            echo "${u}"
            return 0
        fi
    done
    return 1
}

IS_LIGHTWEIGHT=0
case "${1:-}" in
    --version|--help|-h)
        IS_LIGHTWEIGHT=1
        ;;
esac

resolve_py_with_uv() {
    local uv_bin="$1"
    [[ -n "${uv_bin}" && -x "${uv_bin}" ]] || return 1
    local uv_found=""
    uv_found="$("${uv_bin}" python find '>=3.10,<3.15' 2>/dev/null || true)"
    if [[ -n "${uv_found}" ]] && probe_py "${uv_found}"; then
        PY_BIN="${uv_found}"
        return 0
    fi
    if [[ "${IS_LIGHTWEIGHT}" != "1" && "${COSMOS_NO_UV_INSTALL:-}" != "1" ]]; then
        if [[ "${COSMOS_NO_PAUSE:-}" == "1" || -n "${PYTEST_CURRENT_TEST:-}" ]]; then
            "${uv_bin}" python install 3.12 >/dev/null 2>&1 || true
        else
            echo "未检测到 Python 3.10~3.14，正在通过 uv 自动安装 Python 3.12..." >&2
            "${uv_bin}" python install 3.12 >&2 || true
        fi
        uv_found="$("${uv_bin}" python find 3.12 2>/dev/null || true)"
        if [[ -n "${uv_found}" ]] && probe_py "${uv_found}"; then
            PY_BIN="${uv_found}"
            return 0
        fi
    fi
    return 1
}

PY_BIN=""
UV_BIN=""
if [[ -n "${PYTHON:-}" ]] && probe_py "${PYTHON}"; then
    if [[ "${PYTHON}" != */* ]]; then
        PY_BIN="$(command -v "${PYTHON}")"
    else
        PY_BIN="${PYTHON}"
    fi
elif [[ -x "${SCRIPT_DIR}/python-embed/bin/python3" ]] && probe_core_deps "${SCRIPT_DIR}/python-embed/bin/python3"; then
    PY_BIN="${SCRIPT_DIR}/python-embed/bin/python3"
elif [[ -x "${SCRIPT_DIR}/python-embed/bin/python" ]] && probe_core_deps "${SCRIPT_DIR}/python-embed/bin/python"; then
    PY_BIN="${SCRIPT_DIR}/python-embed/bin/python"
elif [[ -x "${STATE_ROOT}/python-embed/bin/python3" ]] && probe_core_deps "${STATE_ROOT}/python-embed/bin/python3"; then
    PY_BIN="${STATE_ROOT}/python-embed/bin/python3"
elif [[ -x "${STATE_ROOT}/python-embed/bin/python" ]] && probe_core_deps "${STATE_ROOT}/python-embed/bin/python"; then
    PY_BIN="${STATE_ROOT}/python-embed/bin/python"
elif [[ -x "${STATE_ROOT}/.venv/bin/python" ]] && probe_py "${STATE_ROOT}/.venv/bin/python"; then
    PY_BIN="${STATE_ROOT}/.venv/bin/python"
else
    # 优先检测并利用 uv 获取 Python 3.10~3.14（后续由 bootstrap.py 自动通过 uv venv / uv pip 管理独立环境）
    UV_BIN="$(find_uv || true)"
    if [[ -n "${UV_BIN}" ]]; then
        resolve_py_with_uv "${UV_BIN}" || true
    fi
    if [[ -z "${PY_BIN}" ]]; then
        for cand in \
            "$(command -v python3 2>/dev/null || true)" \
            "/opt/homebrew/bin/python3" \
            "/usr/local/bin/python3" \
            "${HOME}/miniconda3/bin/python3" \
            "${HOME}/anaconda3/bin/python3" \
            "/opt/miniconda3/bin/python3" \
            "/opt/anaconda3/bin/python3"; do
            if probe_py "${cand}"; then
                PY_BIN="${cand}"
                break
            fi
        done
    fi
    if [[ -z "${PY_BIN}" && -d "${HOME}/.local/share/uv/python" ]]; then
        for uv_py in "${HOME}/.local/share/uv/python"/cpython-3.1*/bin/python3; do
            if probe_py "${uv_py}"; then
                PY_BIN="${uv_py}"
                break
            fi
        done
    fi
    if [[ -z "${PY_BIN}" && -x "${SCRIPT_DIR}/python-embed/bin/python3" ]] && probe_py "${SCRIPT_DIR}/python-embed/bin/python3"; then
        PY_BIN="${SCRIPT_DIR}/python-embed/bin/python3"
    elif [[ -z "${PY_BIN}" && -x "${SCRIPT_DIR}/python-embed/bin/python" ]] && probe_py "${SCRIPT_DIR}/python-embed/bin/python"; then
        PY_BIN="${SCRIPT_DIR}/python-embed/bin/python"
    elif [[ -z "${PY_BIN}" && -x "${STATE_ROOT}/python-embed/bin/python3" ]] && probe_py "${STATE_ROOT}/python-embed/bin/python3"; then
        PY_BIN="${STATE_ROOT}/python-embed/bin/python3"
    elif [[ -z "${PY_BIN}" && -x "${STATE_ROOT}/python-embed/bin/python" ]] && probe_py "${STATE_ROOT}/python-embed/bin/python"; then
        PY_BIN="${STATE_ROOT}/python-embed/bin/python"
    fi
fi

if [[ -z "${PY_BIN}" ]]; then
    echo "未检测到 uv 或可用的 Python 3.10~3.14 环境。" >&2
    echo "优先推荐安装 uv（自动配置 Python 3.12 与依赖，极速启动）：" >&2
    echo "  uv 官方安装指南：https://docs.astral.sh/uv/getting-started/installation/" >&2
    echo "  uv GitHub 下载地址：https://github.com/astral-sh/uv/releases" >&2
    if [[ -z "${UV_BIN}" && -t 0 && "${COSMOS_NO_PAUSE:-}" != "1" && "${COSMOS_NO_UV_INSTALL:-}" != "1" && -z "${PYTEST_CURRENT_TEST:-}" ]]; then
        read -r -p "是否立即自动下载并安装 uv 并继续启动？[Y/n] (直接回车默认 Y): " INSTALL_UV_CHOICE || INSTALL_UV_CHOICE="N"
        INSTALL_UV_CHOICE="${INSTALL_UV_CHOICE:-Y}"
        case "${INSTALL_UV_CHOICE}" in
            [Yy]*)
                echo "正在通过官方脚本安装 uv，请稍候..." >&2
                if command -v curl >/dev/null 2>&1; then
                    curl -LsSf https://astral.sh/uv/install.sh | sh >&2 || true
                elif command -v wget >/dev/null 2>&1; then
                    wget -qO- https://astral.sh/uv/install.sh | sh >&2 || true
                else
                    echo "未找到 curl 或 wget，无法自动下载 uv，请手动前往上方地址安装。" >&2
                fi
                UV_BIN="$(find_uv || true)"
                if [[ -n "${UV_BIN}" ]]; then
                    echo "uv 安装完成，正在通过 uv 准备 Python 3.12 运行环境..." >&2
                    resolve_py_with_uv "${UV_BIN}" || true
                fi
                ;;
            *)
                ;;
        esac
    fi
fi

if [[ -z "${PY_BIN}" ]]; then
    echo "也可从 https://www.python.org/downloads/ 或 Homebrew 安装 Python 3.12 后重试。" >&2
    exit 1
fi

run_cli() {
    exec "${PY_BIN}" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" "$@"
}

FIRST_ARG="${1:-}"
case "${FIRST_ARG}" in
    restart)
        shift
        run_cli start --restart "$@"
        ;;
    reset-password)
        shift
        run_cli permissions --reset-password "$@"
        ;;
    start|panel|stop|status|doctor|permissions|agent-setup|uninstall|setup|daemon|stdio|identity|export-identity|import-identity|bind-desktop|vps-caddy-snippet|update|--stdio|--help|-h|--version)
        run_cli "$@"
        ;;
esac

if [[ "$(uname -s)" == "Darwin" || ( -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" && -z "${SSH_CONNECTION:-}${SSH_TTY:-}" ) ]]; then
    BROWSER_FLAG="--open-browser"
else
    BROWSER_FLAG="--no-browser"
fi
if [[ -t 0 && "${COSMOS_NO_MENU:-}" != "1" && "${COSMOS_NO_PAUSE:-}" != "1" && "${LOCALPC_NO_BROWSER:-}" != "1" ]]; then
    ENTRY_CMD="panel"
else
    ENTRY_CMD="start"
fi
run_cli "${ENTRY_CMD}" "${BROWSER_FLAG}" "$@"
