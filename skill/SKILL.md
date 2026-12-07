---
name: codex-bridge-orchestrator
description: >-
  Use this skill whenever delegating coding, refactoring, debugging, implementation,
  or code review tasks on this machine to OpenAI Codex CLI via the codex-bridge MCP server,
  or when inspecting local ~/.codex historical sessions.
---

# Orchestrating OpenAI Codex via MCP (`codex-bridge`)

You are the lead architect and coordinator. Local OpenAI Codex CLI is connected to you via the `codex-bridge` MCP server as your implementation engineer, with read-only access to all local `~/.codex` sessions and `/tmp/codex-mcp-jobs` runs.

## Available MCP Tools
- `codex_run`: Synchronous Codex task (best for quick tasks under 2 minutes).
- `codex_start`: Start a background Codex task and immediately return a `job_id` (recommended for complex coding tasks or high reasoning effort so it never hits MCP tool timeouts). Supports `session_id` + `sandbox` to resume asynchronously while preserving sandbox permissions.
- `codex_status`: Poll a background `job_id` (supports `wait_seconds` up to 120) to get progress, `session_id`, and final response.
- `codex_resume`: Synchronously continue an existing Codex session by `session_id` (or `--last`) while preserving the requested `sandbox` policy.
- `codex_review`: Run a non-interactive Codex code review in a git repository (`cwd`).
- `codex_list_sessions`: Read-only search/list of all local `~/.codex` historical conversations (Codex Desktop/VSCode/CLI/`exec`) and `/tmp/codex-mcp-jobs` background runs, sorted newest-first.
- `codex_read_session`: Read-only structured transcript reader for any `session_id` or `job_id` (supports live running MCP jobs, `thread_history_1.sqlite`, and `.jsonl` / `.jsonl.zst` rollouts), with optional Markdown export.

## Workflow
1. **Context Discovery**: If the user references a prior Codex IDE/CLI/MCP conversation, call `codex_list_sessions(query=...)` followed by `codex_read_session(session_id=..., last_turns=15)` to pull exact context seamlessly.
2. **Delegate**:
   - Quick tasks: `codex_run(cwd=..., prompt=..., sandbox="workspace-write")`.
   - Heavy/long tasks: `codex_start(cwd=..., prompt=..., sandbox="workspace-write")`, then poll via `codex_status(job_id=..., wait_seconds=60)`.
3. **Session Lifecycle (Same-Stage Reuse, New-Stage Fresh)**:
   - Within the same stage, resume the same thread via `codex_start(session_id=..., sandbox=..., prompt=...)` or `codex_resume(...)`.
   - Across new stages, start a fresh Codex session with a concise handoff summary so context stays focused.
4. **Visibility & Handoff**:
   - Users can inspect live & historical Codex conversations in Antigravity's **Codex 对话监视器** sidecar pane and optionally promote any completed `exec` session into Codex Desktop in one click.
