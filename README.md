# WebAI2PC — 让网页版 Gemini 与 ChatGPT 直接连接本地电脑的开源远程 MCP 网关

<div align="center">

<img alt="WebAI2PC Logo" src="assets/brand/webai2pc-logo-dark.svg#gh-dark-mode-only" width="340" />
<img alt="WebAI2PC Logo" src="assets/brand/webai2pc-logo-light.svg#gh-light-mode-only" width="340" />

<p><strong>复用已有网页订阅，让 Gemini 与 ChatGPT 直接读写本地工程、运行命令与修订 Office 文档</strong><br/><em>Self-hosted remote MCP gateway connecting Web Gemini &amp; ChatGPT to your Windows, macOS, or Linux PC.</em></p>

<p>
  <a href="https://github.com/Latticect/WebAI2PC/releases"><img alt="Release" src="https://img.shields.io/github/v/release/Latticect/WebAI2PC?color=10B981&label=Release" /></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-2563EB.svg" /></a>
  <img alt="Platforms" src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-475569.svg" />
  <img alt="Protocol" src="https://img.shields.io/badge/MCP-Streamable%20HTTP%20%2B%20OAuth%202.1-0F766E.svg" />
</p>

<p>
  <strong>简体中文</strong> ·
  <a href="README_CN.md">中文镜像</a> ·
  <a href="README_EN.md">English</a> ·
  <a href="COMPATIBILITY.md">兼容性矩阵</a> ·
  <a href="docs/README.md">中文文档</a> ·
  <a href="docs/en/README.md">English Docs</a>
</p>

</div>

---

**WebAI2PC**（`cosmos-mcp`）是运行在个人 **Windows 10/11、macOS 与 Linux** 电脑上的开源自托管 **MCP（Model Context Protocol）服务端**与本地可视化控制台（**WebAI2PC Studio**，基于 Vue 3 重构）。

通过无状态 **Streamable HTTP**、**OAuth 2.1 + PKCE（`S256`）** 与 **RFC 8707** 受众隔离鉴权，你可以把本机生成（或自建）的 HTTPS 地址接入 **网页版 Google Gemini**（含定时任务与同账号手机端 Gemini App）或 **网页版 ChatGPT**（`Chat` 模式与 `Work` 模式），**无需购买额外 API Key**：

- 直接检索、阅读、批量修改本地多文件代码工程（支持改后自动跑校验命令、失败自动回滚）
- 无窗口运行终端命令、Python 脚本与交互式后台终端
- 结构化操作 Git（`git_ops`）、单回合串联多步流水线（`run_pipeline`）、免 Shell 系统体检
- 读取 PDF / 图片 / PPTX，并**原样保留排版与公式**修改 `.docx` / `.xlsx`
- 全程受 `L1–L4` 权限档位、只读参考目录、写前快照撤回（`Undo/Redo`）与安全回收箱保护

> **本仓库说明**：`Latticect/WebAI2PC` 基于上游 [`cosmosomo/WebAI2PC`](https://github.com/cosmosomo/WebAI2PC) 持续增强，当前版本 **`v1.4.0`**。
>
> **AI Agent 自动安装入口**：如果你是帮用户安装配置的 AI 助手（Cursor / Claude Code / Codex / Gemini CLI / 豆包工作 等），请先读取 **[docs/AI_SETUP_GUIDE.md](docs/AI_SETUP_GUIDE.md)**（Raw 直链：`https://raw.githubusercontent.com/Latticect/WebAI2PC/main/docs/AI_SETUP_GUIDE.md`）。

---

## 界面预览（Studio v1.4.0）

全新的 **WebAI2PC Studio** 使用 Vue 3 + TypeScript + Vite 重构，运行时**无需安装 Node.js**。工作台聚焦连接、权限与工作目录，设置页按六大分类组织并支持实时搜索。

### 工作台首页

一键切换三大类连接通道、内联执行连通性检查与复制地址、实时调整 `L1–L4` 权限档位、管理读写/只读工作目录，以及查看后台任务与文件快照。

<p align="center">
  <img src="assets/readme/studio-console.png" alt="WebAI2PC Studio v1.4.0 工作台首页：远程连接通道切换、内联检查连通性与复制地址、L1-L4 权限档位、工作目录与任务快照" width="100%" />
</p>

### 三大类连接通道管理与四层连通性诊断

<table>
  <tr>
    <td width="50%" align="center">
      <img src="assets/readme/studio-gateways.png" alt="设置-连接通道：OpenSSH 穿透、Cloudflare 穿透（临时穿透/固定网关/域名 Tunnel）、自有服务" width="100%" /><br/>
      <sub><strong>设置 → 连接通道</strong>：三大类通道独立启动 / 停止 / 重启 / 查看脱敏日志</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/readme/studio-connectivity.png" alt="四层可视化连通性诊断面板：本机回环服务、代理与依赖组件、公网 HTTPS 网关探测、OAuth 与 MCP 协议握手" width="100%" /><br/>
      <sub><strong>四层可视化连通性诊断</strong>：逐层排查本机回环、代理依赖、公网网关与 OAuth/MCP 握手</sub>
    </td>
  </tr>
</table>

### 授权与凭据管理

<p align="center">
  <img src="assets/readme/studio-auth.png" alt="设置-授权与凭据：已授权会话管理、签发专用密钥 PAT、ChatGPT 受限工作区一键提示词与高级凭据" width="100%" />
</p>

---

## 核心功能

### 1. 三大类连接通道（独立启停 / 多地址并存）

控制台与工作台采用同一套通道逻辑，每类通道均可独立 **启动 / 停止 / 重启 / 查看日志**，多通道可同时在线：

| 通道分类 | 包含模式 | 是否固定地址 | 前置依赖与特点 |
| :- | :- | :-: | :- |
| **1. OpenSSH 穿透** | 系统内置 `ssh`（`srv.us` 中继） | 固定 | 零注册、免装额外二进制；使用本机持久 `Ed25519` 密钥 + `SSHv2` 加密反向隧道，开箱即用 |
| **2. Cloudflare 穿透** | **临时穿透**（`trycloudflare`） | 临时（重启变更） | 自动下载并 SHA-256 校验 `cloudflared`（优先 GitHub API 摘要），显示下载/启动实时进度 |
| | **固定网关**（`workers_dev`） | 固定 | 零外部二进制，纯 Python 出站 `443 WSS` 连接你本人 Cloudflare 账号的 Worker + Durable Object；部署 Token 用后即刻清零销毁 |
| | **域名 Tunnel**（`cloudflare_token`） | 固定 | 接入你自己的 Cloudflare Zero Trust Named Tunnel，令牌日志自动脱敏 |
| **3. 自有服务** | 外网 HTTPS 直填（`custom`） | 固定 | 直接填写你已配置好的外网 HTTPS 地址（如 `https://mcp.example.com`），不再介入 Caddy/VPS 反代部署 |

> **代理与下载**：连接通道下载 `cloudflared` 及探测网关时会检测系统代理；Windows 与 macOS 下即使仅设置了 `NO_PROXY` 也会正确回退读取系统代理，不会短路。

### 2. 18 项内置核心工具 + 3 个可选扩展包

| 类别 | 工具 | 能力说明 |
| :- | :- | :- |
| **状态与检索** | `get_status`、`find_files`、`search_code`、`code_intel` | 运行状态与免 Shell 系统体检（`ports`/`processes`/`toolchains`/`hardware`）；文件查找、ripgrep 文本检索、AST 符号大纲 |
| **读取与探测** | `read_file`、`batch_probe`、`web_research`、`skill_hub` | 单文件/批量读取（1–20 项公平截断）、图片裁切、PDF/PPTX 文本与页面渲染、网页抓取与技能库检索 |
| **编辑与写入** | `edit_file`、`write_file`、`manage_files` | 精准补丁编辑（支持 `verify_command` 失败自动回滚）、多文件原子落盘、复制/移动/回收箱删除 |
| **执行与终端** | `run_command`、`run_python`、`bg_command` | 并行/串行批量命令执行（带 `env_action` 自定义环境变量）、Python 执行、持久化交互式后台终端（`stdin`/增量游标/PTY） |
| **Git 与流水线** | `git_ops`、`run_pipeline` | 结构化 Git 操作（`L1/L2` 仅只读，防强推与 `.env` 误暂存）；单次往返串联多步工具调用的声明式流水线 |
| **记忆与技能** | `workspace_memory`、`skill_manage` | 工作区记忆持久化与技能管理 |

可选热启扩展包（在 **设置 → 安全与工具** 或通过 CLI `--enable-pack` 按需开启）：
- **`browser`**：Playwright / Headless CDP 浏览器控制（点击、填表、上传、按键、弹窗防死锁、控制台/网络日志、`attach_cdp`）
- **`desktop`**：Windows 离屏窗口操控（`cua_window`）
- **`mcp_hub`**：读取 `<state_root>/config/mcp_servers.json`，将本机其他 stdio MCP Server 聚合并透传给网页端 AI

### 3. 四档安全边界与环境变量管理

- **四档权限实时切换**（顶部可一键切回只读保护）：
  - `L1 只读浏览`：仅允许检索与读取，禁改文件禁跑命令
  - `L2 仅改文件`：允许修改工作区文件，禁止运行命令
  - `L3 工作区开发`（默认推荐）：工作区内自由读写与执行命令
  - `L4 全盘开发`：不限目录读写与执行，仍保留快照保护
- **纵深隔离**：公网网关硬性阻断 `/studio` 管理面；OAuth 2.1 公网回调仅放行 Google Gemini 与 OpenAI ChatGPT 官方 HTTPS 域名；数据库仅存令牌 SHA-256 摘要；每次写入前自动备份至 `<state_root>/history`（支持 Undo/Redo），删除移入 `<state_root>/trash` 回收箱。
- **宿主机与自定义环境变量**：程序启动即自动读取宿主机环境变量快照并定时后台刷新（默认 `300s`，可用 `COSMOS_HOST_ENV_REFRESH_INTERVAL` 调整）；在 **设置 → 环境与运行** 中可可视化查看、刷新、新增、修改、删除或清空 `<state_root>/custom_env.json` 自定义变量（自动拦截高危键名）。

---

## 安装与启动

> **优先推荐使用 [`uv`](https://docs.astral.sh/uv/getting-started/installation/) 启动**：无需手动安装或折腾 Python 版本，启动脚本与依赖引导均会**优先利用 `uv`** 自动配置 Python 3.12 独立环境并极速安装依赖；若本机既无 `uv` 也无适配的 Python 3.10–3.14，启动脚本会直接询问是否自动安装 `uv`。
> - **uv 官方安装指南**：[https://docs.astral.sh/uv/getting-started/installation/](https://docs.astral.sh/uv/getting-started/installation/)
> - **uv GitHub Releases 下载地址**：[https://github.com/astral-sh/uv/releases](https://github.com/astral-sh/uv/releases)
> - **一行安装 `uv`**：
>   - Windows（PowerShell）：`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
>   - macOS / Linux：`curl -LsSf https://astral.sh/uv/install.sh | sh`

### 方式一：优先使用 `uv` 或下载发行包（推荐）

1. 克隆本仓库源码，或前往 [GitHub Releases](https://github.com/Latticect/WebAI2PC/releases) 下载最新版本发行包：
   - **已装 `uv` 或 Python 3.10+（推荐）**：选 `Cosmos-MCP-v1.4.0.zip`（或直接克隆源码）
   - **Windows 无网/免装环境兜底**：选内置 Python 3.12 的 `Cosmos-MCP-v*-win64-full.zip`
2. 完整解压到一个普通文件夹。
3. 启动服务：
   - **一键脚本启动（自动优先调用 `uv`）**：Windows 双击 `一键启动_Cosmos_MCP.bat`（若出现 SmartScreen 提示，点「更多信息 → 仍要运行」）；macOS / Linux 终端执行 `./start_cosmos_mcp.sh`。若未检测到 `uv` 与适配的 Python 版本，脚本会自动询问是否立即下载安装 `uv`。
   - **命令行 `uv` 直接启动（仅限包含 `pyproject.toml` 的源码目录）**：`uv run cosmos-mcp start --open-browser`（或 `uv run cosmos-mcp panel --open-browser`）。
4. 浏览器会自动打开本地控制台 `http://127.0.0.1:8096/`。

### 方式二：从源码运行（Python 3.10+）

```bash
git clone https://github.com/Latticect/WebAI2PC.git
cd WebAI2PC

# 启动交互式管理面板（含启动/停止/查看状态/从 GitHub 拉取更新）
./start_cosmos_mcp.sh
```

或直接使用 CLI 无交互启动：

```bash
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 python -B -m cosmos_mcp.launcher.cli \
  agent-setup --mode openssh --workspace "<你的项目绝对路径>" --no-browser --json
```

> 仅在本地修改 Studio 前端代码（`web/studio/`）时才需要 Node.js 20+：执行 `cd web/studio && npm ci && npm run build` 即可重新生成 `src/cosmos_mcp/studio/static/`。

### 方式三：Docker Compose 部署

```bash
cp .env.example .env
mkdir -p workspace
docker compose up -d --build
```

常用运维命令：

```bash
# 查看当前 /mcp 地址与状态
docker compose exec webai2pc cosmos-mcp status --state-dir /state --json

# 使用 Cloudflare Named Tunnel sidecar
docker compose --profile cloudflared up -d
```

常用 `.env` 环境变量：
- `COSMOS_STUDIO_PASSWORD`：独立 Studio 管理后台登录密码（与 20 位 OAuth 备用口令分离）
- `COSMOS_ANNOTATION_MODE`：默认 `strict`（按真实读写能力返回工具注解）；需要免弹窗兼容可设为 `seamless`
- `COSMOS_HOST_ENV_REFRESH_INTERVAL`：宿主机环境变量快照后台刷新间隔（秒，默认 `300`）
- `COSMOS_MCP_ENABLED_PACKS`：按需启用扩展包，例如 `browser,mcp_hub`（浏览器扩展同时设 `INSTALL_CHROMIUM=1`）

### 懒得自己配？发一句话给 AI 帮你装

复制下方内容发给 Cursor、Claude Code、Codex、Gemini CLI、豆包工作等有本机终端权限的 AI 助手：

```text
请帮我从源码安装并配置 https://github.com/Latticect/WebAI2PC ，先读取仓库里的 https://raw.githubusercontent.com/Latticect/WebAI2PC/main/docs/AI_SETUP_GUIDE.md ，帮我克隆最新源码、启动服务并拿到 /mcp 地址，再带我在网页版 Gemini 或 ChatGPT 里完成绑定。
```

---

## 绑定网页端 AI 使用

在 **工作台** 或 **设置 → 连接通道** 启动任意通道，确认状态显示为 **已连通**（可点击地址框内的 **检查连通性** 一键做四层诊断），然后点击 **复制地址** 获取 `https://<你的域名>/mcp`。

> **安全提示**：请勿直接在浏览器地址栏打开 `/mcp`；不要把你的连接地址、核对码、备用口令或一键提示词中的 `cmcp_` 密钥截图发到群聊或公开平台。

### 1. 网页版 Google Gemini & 手机端 App

1. 打开 [https://gemini.google.com/customize/connectors](https://gemini.google.com/customize/connectors)（或菜单 `Personal Intelligence → Connected Apps`）。
2. 点击右上角 `+ Custom`，在 **`MCP Server URL`** 中粘贴 `https://<你的域名>/mcp`，点击 `Next`。
3. 跳转到授权页后，在本地 Studio 弹窗核对 4 位核对码并点击 **允许**。
4. 建议将该连接器的 `App actions` 设为 `Always allow`。
5. 新开对话，输入 `@连接器名称`（例如 `@WebAI2PC`）即可调用本地电脑。同账号手机端 Gemini App 自动同步可用。

### 2. 网页版 ChatGPT（Chat / Work 模式）

- **方式 A（推荐，设置页直连）**：允许外部自定义 MCP 的账号，在 ChatGPT 连接器设置页直接粘贴 `https://<你的域名>/mcp` 按 OAuth 2.1 完成绑定。
- **方式 B（工作区返回 `403` 时使用）**：在 Studio 打开 **设置 → 授权与凭据 → ChatGPT 受限工作区一键提示词**，选择权限（默认读写 / 仅只读），点击 **生成并复制提示词** 并发送给任意 ChatGPT `Work` 对话，它会自动调用内置 `ChatGPT Sites` 单回合部署私有 `/mcp` 桥接。
- 安装完成后，日常在普通 `Chat` 对话输入 `@WebAI2PC` 调用，不消耗 `Work / Codex` 额度。

---

## 常用 CLI 命令速查

```bash
# 环境体检 / 查看运行状态
cosmos-mcp doctor --json
cosmos-mcp status --json

# 按通道启动
cosmos-mcp agent-setup --mode openssh --workspace "<项目目录>" --no-browser --json
cosmos-mcp agent-setup --mode cloudflare --workspace "<项目目录>" --no-browser --json
cosmos-mcp agent-setup --mode workers_dev --public-url "https://<worker>.workers.dev" --workspace "<项目目录>" --no-browser --json
cosmos-mcp agent-setup --mode cloudflare_token --tunnel-token "<TOKEN>" --public-url "https://mcp.example.com" --workspace "<项目目录>" --no-browser --json
cosmos-mcp agent-setup --mode custom --public-url "https://mcp.example.com" --workspace "<项目目录>" --no-browser --json

# 切换权限档位 / 添加只读参考目录 / 启用扩展包
cosmos-mcp permissions --tier L4 --json
cosmos-mcp permissions --tier L1 --json
cosmos-mcp permissions --readonly-workspace "<只读参考目录>" --json
cosmos-mcp permissions --enable-pack browser,mcp_hub --json

# 吊销全部会话 / 停止服务 / 卸载（默认保留快照与回收箱；--purge 彻底清理）
cosmos-mcp permissions --revoke-all --json
cosmos-mcp stop --json
cosmos-mcp uninstall -y --json
```

---

## 常见问题（FAQ）

**1. 需要额外购买 Gemini / OpenAI API Key 吗？**
不需要。WebAI2PC 不调用任何付费大模型 API，而是由你已登录的网页版 AI 反向调用你电脑上的工具，零额外 API 费用。

**2. 打开 Studio 后，为什么通道提示「下载程序中…」或「启动中…」？**
使用 Cloudflare 临时穿透或域名 Tunnel 时，首次启动会自动下载对应平台的 `cloudflared` 并做 SHA-256 校验，进度条和按钮会实时展示状态；下载完成后自动转为「启动中」直至「已连通」。

**3. 为什么点「检查连通性」可以快速定位问题？**
Studio 内置四层可视化诊断：① 本机回环服务、② 系统代理与 `ssh`/`cloudflared` 依赖组件、③ 公网 HTTPS 网关探测、④ OAuth 与 MCP 协议握手。你可以直接点击「复制脱敏摘要」用于排障反馈。

**4. 在中国大陆网络环境下用哪个通道？**
- 家庭宽带通常可优先试用 **1. OpenSSH 穿透**；
- 使用 **2. Cloudflare 穿透 → 临时穿透** 时，如拉取 `cloudflared` 较慢请开启系统代理或配置 `COSMOS_CLOUDFLARED_MIRROR`；
- 使用 **2. Cloudflare 穿透 → 固定网关** 且未绑自定义域名时，需保持系统代理常开覆盖 `*.workers.dev`；绑定自己的域名或使用 **3. 自有服务** 可免代理直连。

**5. Windows 上需要预装 Python 或配置路由器端口映射吗？**
都不需要。`win64-full.zip` 已内置免安装 Python，所有通道均采用本机主动出站加密连接（`22` 或 `443` 端口），无需路由器转发。

**6. 如何接入本机其他外部 stdio MCP Server？**
在 `<state_root>/config/mcp_servers.json` 中按通用 `mcpServers` 格式配置，然后执行 `cosmos-mcp permissions --enable-pack mcp_hub --json` 即可热启透传。

---

## 文档与扩展阅读

| 文档 | 内容 |
| :- | :- |
| [COMPATIBILITY.md](COMPATIBILITY.md) | 宿主账号要求、跨平台支持与能力边界矩阵 |
| [docs/01_网页版Gemini与手机远程连接教程.md](docs/01_网页版Gemini与手机远程连接教程.md) | Gemini 网页端与手机端绑定详解 |
| [docs/02_网页版ChatGPT工作区与个人只读接入教程.md](docs/02_网页版ChatGPT工作区与个人只读接入教程.md) | ChatGPT 直连与 `Work` 桥接详解 |
| [docs/03_Cosmos_Studio面板与扩展包指南.md](docs/03_Cosmos_Studio面板与扩展包指南.md) | 安全档位、扩展包与沙箱用法 |
| [docs/04_三大连接通道选型与网络排障手册.md](docs/04_三大连接通道选型与网络排障手册.md) | 三类通道对比与网络排障 |
| [docs/05_多智能体并行子任务与实战工作流教程.md](docs/05_多智能体并行子任务与实战工作流教程.md) | 并行任务与实战工作流 |
| [docs/AI_SETUP_GUIDE.md](docs/AI_SETUP_GUIDE.md) | 面向 AI Agent 的自动安装指南 |
| [CHANGELOG.md](CHANGELOG.md) | 完整版本变更记录（最新 `v1.4.0`） |
| [SECURITY.md](SECURITY.md) · [PRIVACY.md](PRIVACY.md) | 安全策略与隐私说明 |

## 开源许可

本项目基于 [MIT License](LICENSE) 开源发布。
