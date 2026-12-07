# agy-codex-bridge

**English** | [简体中文](README.zh-CN.md)

**A zero-dependency dual-engine bridge between Google Antigravity (Gemini) and OpenAI Codex CLI**: includes a 7-tool Stdio MCP Server, a native Antigravity Aux-Pane Sidecar monitor for watching live & historical Codex conversations, and a safe, lossless 1-click promoter to surface selected `codex exec` threads directly inside **Codex Desktop**.

Orchestrate **OpenAI Codex CLI** from **Antigravity (macOS App / SSH / CLI)** with full visibility into every prompt, shell command, and file diff—let Antigravity seamlessly read all your existing `~/.codex` history, and push any completed collaboration session into your Codex Desktop sidebar whenever you want to take over by hand.

![Native Antigravity Sidecar Preview](docs/screenshots/agy-sidecar-hero.png)
*Runs natively inside Antigravity's right-hand Aux Pane as a built-in Sidecar plugin—no separate web server or extra browser tab required.*

---

## Why This Exists

1. **Let Gemini speak plain human language as coordinator, and Codex do the heavy lifting—without a black box**
   - Antigravity (Gemini) shines at high-level planning, breaking down complex goals, synthesizing trade-offs, and communicating clearly in natural, human-friendly language. OpenAI Codex excels at deep codebase digging, large refactors, long-running training/evaluation pipelines, and stubborn debugging.
   - Out of the box, invoking `codex exec` over MCP feels like a black box: you only see the final summary in chat, with no visibility into the exact prompt sent, commands executed, or diffs applied along the way. `agy-codex-bridge` brings the entire Antigravity ↔ Codex conversation live into Antigravity's right-hand Sidecar pane.
2. **Give Antigravity frictionless read access to your past Codex IDE/Desktop conversations**
   - If you already have rich context and experiment discussions stored in Codex Desktop / VS Code, you shouldn't have to copy-paste transcripts into Antigravity. With read-only `codex_list_sessions` and `codex_read_session` MCP tools, Antigravity can search and pull any thread from `~/.codex` directly.
3. **Enjoy desktop GUIs locally while heavy workloads run on a remote Linux server**
   - Your code, GPUs, Docker containers, and experiments live on a remote Linux machine, yet you prefer inspecting progress and diffs inside your native macOS **Antigravity App** and **Codex Desktop** clients rather than tailing terminal logs.
   - Because Codex Desktop hides `source="exec"` batch threads by default, `agy-codex-bridge` provides a safe, reversible **Push to Codex Desktop** button so you can promote *only* the sessions you care about—keeping your sidebar clean while letting you jump in anytime.

---

## Who This Is For & Prerequisites

This toolkit is built for a very specific, increasingly common workflow:

- **Desktop-first dual-client users**: You run both **Antigravity App (Gemini)** and **Codex Desktop / IDE** locally (e.g., on macOS) and prefer visual clients for reading conversations, command output, and diffs.
- **Dual-engine fans**: You like planning, iterating, and reviewing results with Gemini in clear, human-friendly prose while delegating heavy engineering and long-running execution to Codex.
- **Remote Linux developers & researchers**: Your repos, GPUs, containers, and benchmarks live on a remote Linux workstation or cluster node.
- **Required environment**:
  - **OpenSSH access** from your local machine to the remote Linux server (with TCP port forwarding enabled so Antigravity App `Connect over SSH` and remote Codex Desktop work smoothly);
  - **Direct connectivity on the remote server** to both **OpenAI Codex** (`codex` CLI installed and authenticated) and **Google Antigravity** (hub server / `agy` CLI).

---

## Key Features

- **Zero-Dependency 7-Tool MCP Server (`mcp/codex-mcp-server.py`)**
  - `codex_run`, `codex_start`, `codex_status`, `codex_resume`, `codex_review`: full sync + async background job orchestration (never hits 3-minute MCP timeouts) and git code review.
  - **Preserves sandbox policy on `session_id` resume**: automatically maps `sandbox` to `--dangerously-bypass-approvals-and-sandbox` or `-c sandbox_mode="..."` when resuming via `codex_start(session_id=...)` or `codex_resume(...)`.
  - **`codex_list_sessions` & `codex_read_session`**: strictly read-only (`SQLite ?mode=ro`) search and structured transcript reader across `~/.codex/state_5.sqlite`, `thread_history_1.sqlite`, `session_index.jsonl`, `.jsonl` / `.jsonl.zst` rollouts, and live `/tmp/codex-mcp-jobs/`, with optional Markdown export (great for syncing into Antigravity Artifacts).
- **Antigravity Aux-Pane Sidecar Monitor (`sidecars/codex-monitor/`)**
  - Native `sidecar_sdk` integration (`SIDECAR_UI_ENTRYPOINT_AUX_PANE`), plus a zero-dependency Python 3 standalone server (`standalone.py`, bound strictly to `127.0.0.1` for SSH port-forwarding).
  - Automatic Light / Dark theme adaptation (detects Antigravity host `--background` luminance), zero external CDN dependencies, 100% offline/intranet safe.
  - Filter by **All / MCP Jobs / Codex IDE / Exec**, instant keyword search, 3-second auto-refresh for running jobs, and collapsible shell commands & file diffs.
- **Safe On-Demand Promote to Codex Desktop (`mcp/codex-promote-to-ide.py`)**
  - One-click **Promote to Codex Desktop** / **Revert (`unpromote`)** button right in the Sidecar header, plus CLI support with custom titles.
  - **4 safety guarantees**: refuses to touch actively running sessions (checks MCP jobs & `thread-writer-locks`), **never** modifies `rollout-*.jsonl` (preserving `thread_history_1.sqlite` byte offsets), uses SQLite WAL `BEGIN IMMEDIATE` single-row transactions, and stores original metadata in `~/.local/share/codex-promote-history.json` for 100% lossless rollback.

---

## Screenshots

### Light Theme (Wide View: Exec Thread + Expanded `pytest` Output + One-Click Promote)
![Codex Conversation Monitor - Light Mode](docs/screenshots/monitor-light.png)

### Dark Theme (Promoted Session + Expanded File Diff + One-Click Revert)
![Codex Conversation Monitor - Dark Mode](docs/screenshots/monitor-dark.png)

### Antigravity Right Aux Pane (440px Narrow Responsive View with Live Running Job)
<p align="center">
  <img src="docs/screenshots/monitor-aux-pane.png" alt="Antigravity Aux Pane Narrow Live View" width="440" />
</p>

---

## Architecture

```mermaid
flowchart LR
    AGY["Antigravity App / CLI"] -- "Stdio MCP (7 tools)" --> MCP["codex-mcp-server.py"]
    MCP -- "codex exec / resume / review" --> CLI["OpenAI Codex CLI"]
    CLI -- "WAL SQLite + JSONL" --> DB["~/.codex/\nstate_5.sqlite\nthread_history_1.sqlite"]
    MCP -- "meta.json + stdout.jsonl" --> JOBS["/tmp/codex-mcp-jobs/"]

    READER["codex_history_reader.py\n(Read-Only SQLite URI)"] -. "mode=ro" .-> DB
    READER -. "live stream" .-> JOBS
    MCP --> READER

    SIDECAR["Codex Monitor Sidecar\n(server.mjs / standalone.py)"] --> READER
    SIDECAR -- "POST /api/promote (opt-in)" --> PROMOTE["codex-promote-to-ide.py"]
    PROMOTE -- "WAL single-row UPDATE\n+ rollback log" --> DB
    DB --> DESKTOP["Codex Desktop / IDE"]
```

---

## Quick Install

### Requirements (on the Remote Linux Server)
- **Python 3.9+** (standard library only, zero `pip` packages)
- **Node.js 18+** (required for Antigravity native `sidecar_sdk`; optional if you only use `standalone.py`)
- **OpenAI Codex CLI** installed and signed in (`codex` available in `$PATH`)
- *(Optional)* `zstd` for reading compressed `.jsonl.zst` archives

### One-Command Setup

```bash
git clone https://github.com/KadeeYoung/agy-codex-bridge.git
cd agy-codex-bridge
chmod +x install.sh
./install.sh
```

`install.sh` automatically creates `.bak` backups before editing existing config files, and:
1. Installs `codex-mcp-server.py`, `codex_history_reader.py`, and `codex-promote-to-ide.py` into `~/.local/bin/`.
2. Installs the Sidecar panel into `~/.gemini/config/sidecars/codex-monitor/`.
3. Installs the orchestration skill into `~/.gemini/config/skills/codex-bridge-orchestrator/SKILL.md`.
4. Registers `codex-bridge` in `~/.gemini/config/mcp_config.json`.
5. Enables `sidecars.codex-monitor` in `~/.gemini/config/config.json`.

> To keep a custom MCP server name (e.g. `codex-astra`), run:
> `CODEX_MCP_SERVER_NAME=codex-astra ./install.sh`

Then restart the MCP server in Antigravity (or click **Stop SSH Server…** and reconnect in the macOS Antigravity App), and open **`Codex 对话`** from the top-right **`+`** Aux Pane menu.

---

## Usage Guide

### 1. MCP Tools Reference

| Tool | Description |
| :--- | :--- |
| `codex_run` | Run a synchronous Codex task (best for tasks < 2.5 min) |
| `codex_start` | Start a background Codex task and return `job_id`; supports resuming `session_id` with preserved `sandbox` |
| `codex_status` | Poll `job_id` for running status, event count, `session_id`, and final response |
| `codex_resume` | Synchronously continue an existing `session_id` with preserved `sandbox` |
| `codex_review` | Run non-interactive Codex code review on a git repository |
| `codex_list_sessions` | Search & list all local `~/.codex` conversations and `/tmp/codex-mcp-jobs/` runs |
| `codex_read_session` | Read structured turns from any `session_id` or `job_id`, with optional `export_markdown_path` |

Optional environment variables (configurable in `mcp_config.json` under `env`):
- `CODEX_BIN`: Path to `codex` binary (defaults to `which codex`)
- `CODEX_DEFAULT_MODEL`: Default model override (empty = inherit `~/.codex/config.toml`)
- `CODEX_DEFAULT_EFFORT`: Default reasoning effort override (e.g. `medium`, `high`, `xhigh`, `ultra`)
- `CODEX_DEFAULT_SANDBOX`: Default sandbox mode (defaults to `workspace-write`)

### 2. Understanding the 4 Monitor Tabs

| Tab | Source | Granularity | Best For |
| :--- | :--- | :--- | :--- |
| **MCP 协作** | `/tmp/codex-mcp-jobs/` | Single `codex_start` invocation (`job_id`) | Watching live running background tasks |
| **Exec** | `~/.codex/` (`source="exec"`) | Full multi-turn thread (`session_id`) | Reviewing complete historical collaboration threads |
| **Codex IDE** | `~/.codex/` (`source="vscode"`) | Full multi-turn thread (`session_id`) | Browsing conversations started in Codex Desktop / VS Code |
| **全部 (All)** | Merged view | Running jobs pinned first + newest history | Fast global search |

### 3. Promoting `exec` Threads to Codex Desktop

- **In the UI**: Open any completed `Exec` or `MCP 协作` thread in the Sidecar monitor and click **推送到 Codex Desktop** in the header (click **撤回推送 (还原 exec)** anytime to undo).
- **Via CLI**:
  ```bash
  # Promote a session_id to Codex Desktop with a custom title
  codex-promote-to-ide.py promote <session_id> --title "[AGY] Custom Title"

  # Losslessly revert to original source / originator / name
  codex-promote-to-ide.py unpromote <session_id>

  # Inspect promotion status
  codex-promote-to-ide.py status <session_id>
  ```

### 4. Standalone Browser / SSH Port-Forward Mode

Launch the exact same monitor UI without Node.js or Antigravity App:

```bash
python3 ~/.gemini/config/sidecars/codex-monitor/standalone.py --port 18766
```

Forward from your local laptop over SSH:

```bash
ssh -N -L 18766:127.0.0.1:18766 <your-server>
# Open http://127.0.0.1:18766 (supports ?theme=light or ?theme=dark)
```

---

## Running Tests

All tests run against an isolated mock SQLite database in `/tmp` and **never touch your real `~/.codex` directory**:

```bash
python3 tests/test_suite.py
```

---

## License

[MIT](LICENSE)
