# agy-codex-bridge

[English](README.md) | **简体中文**

**Antigravity ↔ OpenAI Codex 双引擎协作桥接套件**：包含零依赖 Stdio MCP Server、Antigravity 右侧实时对话监视器（Sidecar 面板），以及可无损撤回的「一键推送 `exec` 会话到 Codex Desktop」工具。

让你在 **Antigravity（macOS App / SSH / CLI）** 中以总控身份编排 **OpenAI Codex CLI** 时，既能**透明围观每一轮指令、命令与 Diff**，也能让 Antigravity **零摩擦直读本地全部 `~/.codex` 历史对话**，并在需要时把任意协作会话**一键推送到 Codex Desktop 侧边栏**亲自接管。

![Antigravity 原生右侧 Sidecar 面板实机效果](docs/screenshots/agy-sidecar-hero.png)
*作为 Antigravity 原生 Sidecar 插件直接嵌在客户端右侧辅助面板中（与内置 `Swarm` 并列），无需另起独立 Web 服务或额外打开浏览器标签页。*

---

## 解决的具体需求

1. **让 Gemini 讲“人话”做总控，让 Codex 做重型执行，但不想变成黑盒**
   - Antigravity（Gemini）擅长拆解复杂目标、梳理实验思路、用清晰易懂的“人话”沟通和验收；OpenAI Codex 擅长深挖代码库、编写复杂改动、长耗时训练/评测与排查 Bug。
   - 默认通过 MCP 调用 `codex exec` 时，用户在客户端里只能看到最后一段总结，看不到 Antigravity 给 Codex 下发了什么指令、Codex 中间跑了哪些命令和改了什么代码。本项目把整个双引擎协作过程直接搬进 Antigravity 右侧辅助面板实时可视化。
2. **让 Antigravity 无痛接入你之前在 Codex 客户端聊过的历史**
   - 平时在 Codex Desktop / IDE 里积累了大量上下文和实验讨论，切到 Antigravity 协作时不想反复复制粘贴背景。通过只读 MCP 工具 `codex_list_sessions` / `codex_read_session`，Antigravity 可以直接按关键词检索并读取服务器 `~/.codex` 下的全部历史会话。
3. **习惯在本地桌面客户端看远程服务器干活，且随时能回 Codex Desktop 亲手接管**
   - 代码、GPU、Docker 和训练任务全在远程 Linux 服务器上，但更习惯在本地 macOS 的 Antigravity App 和 Codex Desktop 图形客户端里查看进度与 Diff。
   - Codex Desktop 默认隐藏 `codex exec` 生成的批处理会话；本项目提供安全可撤回的**一键推送按钮**，按 `session_id` 只把你关心的那几条协作会话推到 Codex Desktop 侧边栏，既不刷屏又能随时接手继续聊。

---

## 面向的人群与适用环境

如果你符合下面这套典型工作流，这个项目就是为你准备的：

- **双客户端重度用户**：本机（如 macOS）同时安装了 **Antigravity App（Gemini 客户端）** 和 **Codex Desktop / IDE**，更喜欢在图形客户端里直观浏览对话、命令输出和文件 Diff，而不是纯靠终端翻日志。
- **喜欢双引擎分工**：喜欢和 Gemini（Antigravity）用“人话”讨论方向、规划阶段、看验收报告，同时把重型编码、重构、训练/评测脚本执行委托给 Codex。
- **远程 Linux 服务器开发/科研**：核心代码仓库、算力卡、容器和长耗时任务运行在远程 Linux 服务器上（如 GPU 训练机 / 云开发机）。
- **基础网络与环境满足**：
  - 本机支持 **SSH 访问远程服务器**（允许 TCP 端口转发，便于 Antigravity App 的 `Connect over SSH` 与 Codex Desktop 远程连接）；
  - 远程服务器能够**直连 OpenAI Codex（已安装并登录 `codex` CLI）与 Google Antigravity（服务端 / `agy` CLI）**。

---

## 核心特性

- **7 合 1 零依赖 MCP Server（`mcp/codex-mcp-server.py`）**
  - `codex_run` / `codex_start` / `codex_status` / `codex_resume` / `codex_review`：完整覆盖同步任务、后台异步长任务（不触发 MCP 3 分钟超时）与代码审查；
  - **修复异步/同步 `session_id` 续跑丢失沙箱权限问题**：按传入的 `sandbox` 自动映射到 `--dangerously-bypass-approvals-and-sandbox` 或 `-c sandbox_mode="..."`；
  - **新增 `codex_list_sessions` 与 `codex_read_session`**：严格只读检索 `~/.codex` 历史库（`state_5.sqlite`、`thread_history_1.sqlite`、`session_index.jsonl`、`.jsonl` / `.jsonl.zst`）与 `/tmp/codex-mcp-jobs/` 运行中任务，并支持一键导出 Markdown（便于同步为 Antigravity Artifact）。
- **Antigravity 右侧辅助面板 Sidecar（`sidecars/codex-monitor/`）**
  - 原生接入 `sidecar_sdk`（`SIDECAR_UI_ENTRYPOINT_AUX_PANE`），并附带纯 Python 3 独立 Web 启动器（`standalone.py`，仅绑定 `127.0.0.1`，支持 SSH 端口转发）；
  - 浅色 / 暗色双主题自适应（自动感知 Antigravity 宿主 `--background` 亮度），零外部 CDN 依赖，离线/内网可用；
  - 支持按 **全部 / MCP 协作 / Codex IDE / Exec** 分类查看、实时关键词搜索、运行中任务每 3 秒自动刷新、可折叠 Shell 命令输出与文件 Diff。
- **按 `session_id` 按需推送到 Codex Desktop（`mcp/codex-promote-to-ide.py`）**
  - 既可在 Sidecar 详情页右上角一键点击 **`推送到 Codex Desktop`**，也可通过命令行执行并自定义标题；
  - **4 重安全保障**：拒绝改写运行中会话（检测 MCP 活跃任务与 `thread-writer-locks`）、绝不修改 `rollout-*.jsonl`（完整保护 `thread_history_1.sqlite` 字节偏移）、SQLite WAL `BEGIN IMMEDIATE` 单行事务、自动记录原始值至 `~/.local/share/codex-promote-history.json` 支持 **100% 无损撤回**。

---

## 界面预览

### 浅色主题（宽屏：Exec 会话详情 + 命令输出展开 + 一键推送按钮）
![Codex 对话监视器 - 浅色模式](docs/screenshots/monitor-light.png)

### 暗色主题（已推送会话 + 文件 Diff 展开 + 一键撤回还原）
![Codex 对话监视器 - 暗色模式](docs/screenshots/monitor-dark.png)

### Antigravity 右侧 Aux Pane 窄栏视图（实时运行中 MCP 任务）
<p align="center">
  <img src="docs/screenshots/monitor-aux-pane.png" alt="Antigravity Aux Pane 窄栏实时任务视图" width="440" />
</p>

---

## 架构概览

```mermaid
flowchart LR
    AGY["Antigravity App / CLI"] -- "Stdio MCP (7 tools)" --> MCP["codex-mcp-server.py"]
    MCP -- "codex exec / resume / review" --> CLI["OpenAI Codex CLI"]
    CLI -- "WAL SQLite + JSONL" --> DB["~/.codex/\nstate_5.sqlite\nthread_history_1.sqlite"]
    MCP -- "meta.json + stdout.jsonl" --> JOBS["/tmp/codex-mcp-jobs/"]

    READER["codex_history_reader.py\n(Read-Only SQLite URI)"] -. "mode=ro" .-> DB
    READER -. "live stream" .-> JOBS
    MCP --> READER

    SIDECAR["Codex 对话监视器\n(server.mjs / standalone.py)"] --> READER
    SIDECAR -- "POST /api/promote (opt-in)" --> PROMOTE["codex-promote-to-ide.py"]
    PROMOTE -- "WAL single-row UPDATE\n+ rollback log" --> DB
    DB --> DESKTOP["Codex Desktop / IDE"]
```

---

## 快速安装

### 前置依赖
- **Python 3.9+**（仅使用标准库，零 `pip` 依赖）
- **Node.js 18+**（用于 Antigravity 原生 `sidecar_sdk`；如仅使用 `standalone.py` 可不装）
- 已安装并登录 **OpenAI Codex CLI**（`codex` 在 `$PATH` 中）
- （可选）`zstd` 用于读取压缩归档的 `.jsonl.zst` 会话

### 一键安装

```bash
git clone https://github.com/KadeeYoung/agy-codex-bridge.git
cd agy-codex-bridge
chmod +x install.sh
./install.sh
```

`install.sh` 会自动完成以下操作（修改已有配置前会自动生成 `.bak` 备份）：
1. 安装 `codex-mcp-server.py`、`codex_history_reader.py`、`codex-promote-to-ide.py` 至 `~/.local/bin/`；
2. 安装 Sidecar 面板至 `~/.gemini/config/sidecars/codex-monitor/`；
3. 安装编排 Skill 至 `~/.gemini/config/skills/codex-bridge-orchestrator/SKILL.md`；
4. 在 `~/.gemini/config/mcp_config.json` 中注册 `codex-bridge` MCP 服务；
5. 在 `~/.gemini/config/config.json` 中启用 `sidecars.codex-monitor`。

> 如果你希望保留原有 MCP 服务名（例如 `codex-astra`），可通过环境变量指定：
> `CODEX_MCP_SERVER_NAME=codex-astra ./install.sh`

安装完成后，在 Antigravity 中重启 MCP 服务（或通过 macOS App SSH 连接时执行一次 **Stop SSH Server…** 后重连），点击右上角 **`+`** 菜单即可打开 **Codex 对话** 面板。

---

## 使用指南

### 1. MCP 工具一览

| 工具名 | 说明 |
| :--- | :--- |
| `codex_run` | 同步执行短任务（建议 < 2.5 分钟） |
| `codex_start` | 后台异步执行长任务，立即返回 `job_id`；支持传 `session_id` + `sandbox` 续跑 |
| `codex_status` | 轮询 `job_id` 进度、实时事件行数、`session_id` 与最终回复 |
| `codex_resume` | 同步续跑已有 `session_id`（保留指定 `sandbox` 权限） |
| `codex_review` | 在指定 Git 仓库执行非交互式代码审查 |
| `codex_list_sessions` | 检索本地全部 `~/.codex` 历史对话与 `/tmp/codex-mcp-jobs/` 后台任务 |
| `codex_read_session` | 读取任意 `session_id` / `job_id` 的结构化多轮记录，支持 `export_markdown_path` 导出 |

可选环境变量（可在 `mcp_config.json` 的 `env` 中配置）：
- `CODEX_BIN`：自定义 `codex` 可执行文件路径（默认自动 `which codex`）
- `CODEX_DEFAULT_MODEL`：默认模型覆盖（留空则沿用 `~/.codex/config.toml`）
- `CODEX_DEFAULT_EFFORT`：默认推理强度覆盖（如 `medium` / `high` / `xhigh` / `ultra`）
- `CODEX_DEFAULT_SANDBOX`：默认沙箱模式（默认 `workspace-write`）

### 2. 面板中 4 个标签页的区别

| 标签页 | 数据来源 | 粒度 | 适用场景 |
| :--- | :--- | :--- | :--- |
| **MCP 协作** | `/tmp/codex-mcp-jobs/` | 单次 `codex_start` 调用（`job_id`） | 实时盯正在运行中的后台任务 |
| **Exec** | `~/.codex/` (`source="exec"`) | 完整多轮会话线程（`session_id`） | 回看完整的历史协作过程 |
| **Codex IDE** | `~/.codex/` (`source="vscode"`) | 完整多轮会话线程（`session_id`） | 浏览你在 Codex Desktop / VS Code 中聊过的历史 |
| **全部** | 合并视图 | 运行中任务置顶 + 全部历史按时间倒序 | 全局快速检索 |

### 3. 按需推送 `exec` 会话到 Codex Desktop

- **界面操作**：在 **Codex 对话监视器** 中打开任意已完成的 `Exec` 或 `MCP 协作` 会话 → 点击右上角 **`推送到 Codex Desktop`**；如需撤回，点击 **`撤回推送 (还原 exec)`**。
- **命令行操作**：
  ```bash
  # 推送指定 session_id 到 Codex Desktop（支持自定义标题）
  codex-promote-to-ide.py promote <session_id> --title "[AGY] 自定义标题"

  # 撤回推送，无损还原原始 source / originator / name
  codex-promote-to-ide.py unpromote <session_id>

  # 查看状态
  codex-promote-to-ide.py status <session_id>
  ```

### 4. 独立浏览器 / SSH 端口转发模式

如果当前环境未通过 Antigravity App 打开 Sidecar，也可零依赖直接启动本地 Web 服务：

```bash
python3 ~/.gemini/config/sidecars/codex-monitor/standalone.py --port 18766
```

远程服务器可通过 SSH 端口转发到本机浏览器：

```bash
ssh -N -L 18766:127.0.0.1:18766 <your-server>
# 浏览器打开 http://127.0.0.1:18766（支持 ?theme=light 或 ?theme=dark）
```

---

## 运行自测

所有测试均在 `/tmp` 隔离的模拟数据库上运行，**不会修改你真实的 `~/.codex` 目录**：

```bash
python3 tests/test_suite.py
```

---

## License

[MIT](LICENSE)
