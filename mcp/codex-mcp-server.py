#!/usr/bin/env python3
"""
Zero-dependency Stdio MCP Server wrapping local OpenAI Codex CLI.

Tools:
  - codex_run: Synchronous non-interactive Codex task (best for quick tasks < 2.5 min).
  - codex_start: Asynchronous background Codex task returning job_id (avoids MCP timeouts; supports session_id resume with sandbox).
  - codex_status: Check status/output of an async job started by codex_start.
  - codex_resume: Continue an existing Codex session by session_id (preserving sandbox policy).
  - codex_review: Run non-interactive Codex code review in a git repository.
  - codex_list_sessions: Read-only list/search of ~/.codex historical sessions and /tmp/codex-mcp-jobs background jobs.
  - codex_read_session: Read-only structured transcript reader (with optional Markdown export) for any session_id or job_id.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import codex_history_reader  # noqa: E402

CODEX_BIN = os.environ.get("CODEX_BIN") or shutil.which("codex") or os.path.expanduser("~/.local/bin/codex")
DEFAULT_MODEL = os.environ.get("CODEX_DEFAULT_MODEL", "").strip()
DEFAULT_EFFORT = os.environ.get("CODEX_DEFAULT_EFFORT", "").strip()
DEFAULT_SANDBOX = os.environ.get("CODEX_DEFAULT_SANDBOX", "workspace-write")
DEFAULT_SYNC_TIMEOUT = int(os.environ.get("CODEX_DEFAULT_TIMEOUT", "150"))
JOBS_DIR = os.environ.get("CODEX_MCP_JOBS_DIR", "/tmp/codex-mcp-jobs")

SERVER_INFO = {
    "name": "codex-bridge",
    "version": "1.2.0",
}

TOOLS = [
    {
        "name": "codex_run",
        "description": (
            "Run a synchronous non-interactive coding/analysis task using local OpenAI Codex CLI. "
            "Best for tasks completing within ~2.5 minutes. "
            "For long/complex tasks, use codex_start + codex_status instead to avoid MCP tool timeouts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Actionable instructions for Codex."},
                "cwd": {"type": "string", "description": "Absolute path to working directory."},
                "model": {"type": "string", "description": "Optional Codex model override (defaults to ~/.codex/config.toml or CODEX_DEFAULT_MODEL)."},
                "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override (e.g. low/medium/high/xhigh/ultra)."},
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                    "description": f"Sandbox policy (default: {DEFAULT_SANDBOX}).",
                },
                "skip_git_repo_check": {"type": "boolean", "description": "Allow running outside a git repo (default: true)."},
                "timeout_seconds": {"type": "integer", "description": f"Timeout in seconds (default: {DEFAULT_SYNC_TIMEOUT})."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "codex_start",
        "description": (
            "Start a long-running Codex task in the background and immediately return a job_id. "
            "Use codex_status(job_id) to poll progress and retrieve session_id + final response. "
            "Supports resuming an existing session_id while preserving the requested sandbox policy."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Actionable instructions for Codex."},
                "cwd": {"type": "string", "description": "Absolute path to working directory."},
                "model": {"type": "string", "description": "Optional Codex model override."},
                "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override."},
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                    "description": f"Sandbox policy (default: {DEFAULT_SANDBOX}). Also honored when resuming session_id.",
                },
                "skip_git_repo_check": {"type": "boolean", "description": "Allow running outside a git repo (default: true)."},
                "session_id": {"type": "string", "description": "Optional existing session_id to resume asynchronously."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "codex_status",
        "description": (
            "Check status and retrieve output of a background Codex job started with codex_start. "
            "Optionally wait up to wait_seconds (max 120) before returning."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID returned by codex_start."},
                "wait_seconds": {"type": "integer", "description": "Seconds to wait for completion before returning (default: 0, max: 120)."},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "codex_resume",
        "description": (
            "Synchronously continue an existing Codex session by session_id (or --last if omitted). "
            "Honors the requested sandbox policy."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Follow-up prompt for the existing Codex session."},
                "session_id": {"type": "string", "description": "Session UUID from previous codex_run/codex_start or codex_list_sessions."},
                "cwd": {"type": "string", "description": "Working directory."},
                "model": {"type": "string", "description": "Optional model override."},
                "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override."},
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                    "description": f"Sandbox policy to enforce on resume (default: {DEFAULT_SANDBOX}).",
                },
                "timeout_seconds": {"type": "integer", "description": f"Timeout in seconds (default: {DEFAULT_SYNC_TIMEOUT})."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "codex_review",
        "description": "Run non-interactive Codex code review against a git repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the git repository to review."},
                "prompt": {"type": "string", "description": "Optional custom review instructions."},
                "model": {"type": "string", "description": "Optional Codex model override."},
                "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override."},
                "timeout_seconds": {"type": "integer", "description": f"Timeout in seconds (default: {DEFAULT_SYNC_TIMEOUT})."},
            },
            "required": ["cwd"],
        },
    },
    {
        "name": "codex_list_sessions",
        "description": (
            "Read-only search and list of all local OpenAI Codex historical conversations (~/.codex) "
            "and MCP background jobs (/tmp/codex-mcp-jobs), sorted newest-first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional case-insensitive keyword filter."},
                "cwd": {"type": "string", "description": "Optional working directory substring filter."},
                "source": {
                    "type": "string",
                    "enum": ["all", "codex", "mcp_jobs", "vscode", "exec"],
                    "description": "Filter by session origin (default: all).",
                },
                "include_subagents": {"type": "boolean", "description": "Include internal guardian/subagent threads (default: false)."},
                "limit": {"type": "integer", "description": "Maximum sessions to return (default: 30, max: 200)."},
            },
        },
    },
    {
        "name": "codex_read_session",
        "description": (
            "Read-only transcript reader for any local Codex session_id or MCP job_id. "
            "Supports live running MCP jobs, thread_history_1.sqlite, and rollout .jsonl/.jsonl.zst files. "
            "Optionally exports the full formatted transcript to a Markdown file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Codex session UUID."},
                "job_id": {"type": "string", "description": "Background MCP job_id."},
                "last_turns": {"type": "integer", "description": "Number of most recent user turns to include (default: 15; 0 = all turns)."},
                "include_tools": {"type": "boolean", "description": "Include command executions, file diffs, and tool calls (default: true)."},
                "include_reasoning": {"type": "boolean", "description": "Include reasoning summaries if available (default: false)."},
                "max_chars": {"type": "integer", "description": "Max characters returned in the tool response (default: 24000)."},
                "export_markdown_path": {"type": "string", "description": "Optional absolute file path to write the full Markdown transcript."},
            },
        },
    },
]

ACTIVE_PROCS: Dict[str, subprocess.Popen] = {}


def send_message(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def build_env() -> Dict[str, str]:
    env = os.environ.copy()
    local_bin = os.path.expanduser("~/.local/bin")
    if local_bin not in env.get("PATH", ""):
        env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
    return env


def extract_session_id_and_text(stdout_text: str) -> Dict[str, Optional[str]]:
    session_id: Optional[str] = None
    last_agent_text: Optional[str] = None
    for raw_line in stdout_text.splitlines():
        raw_line = raw_line.strip()
        if not raw_line.startswith("{"):
            continue
        try:
            evt = json.loads(raw_line)
        except Exception:
            continue
        if not isinstance(evt, dict):
            continue
        for key in ("thread_id", "session_id", "conversation_id"):
            if key in evt and isinstance(evt[key], str) and evt[key]:
                session_id = evt[key]
        if evt.get("type") == "item.completed":
            item = evt.get("item", {})
            if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    last_agent_text = text
    return {"session_id": session_id, "last_agent_text": last_agent_text}


def read_text_file(path: str) -> str:
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def append_resume_sandbox_args(cmd: List[str], sandbox: Optional[str]) -> None:
    sb = (sandbox or "").strip()
    if sb == "danger-full-access":
        cmd.append("--dangerously-bypass-approvals-and-sandbox")
    elif sb in ("workspace-write", "read-only"):
        cmd.extend(["-c", f'sandbox_mode="{sb}"'])


def build_exec_cmd(args: Dict[str, Any], last_msg_path: str) -> List[str]:
    model = (args.get("model") or DEFAULT_MODEL or "").strip()
    prompt = args.get("prompt", "").strip()
    session_id = (args.get("session_id") or "").strip()
    effort = (args.get("reasoning_effort") or DEFAULT_EFFORT or "").strip()
    sandbox = args.get("sandbox") or DEFAULT_SANDBOX

    if session_id:
        cmd = [CODEX_BIN, "exec", "resume"]
        if model:
            cmd.extend(["-m", model])
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
        append_resume_sandbox_args(cmd, sandbox)
        cmd.extend(
            [
                "--json",
                "-o",
                last_msg_path,
                "--skip-git-repo-check",
                session_id,
                prompt,
            ]
        )
        return cmd

    skip_git = args.get("skip_git_repo_check", True)
    cwd = args.get("cwd")

    cmd = [CODEX_BIN, "exec"]
    if model:
        cmd.extend(["-m", model])
    if effort:
        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    cmd.extend(["-s", sandbox, "--json", "-o", last_msg_path])
    if skip_git:
        cmd.append("--skip-git-repo-check")
    if cwd:
        cmd.extend(["-C", cwd])
    cmd.append(prompt)
    return cmd


def run_codex_sync(
    cmd: List[str],
    cwd: Optional[str],
    timeout_seconds: int,
    last_msg_path: str,
) -> Dict[str, Any]:
    effective_cwd = cwd if (cwd and os.path.isdir(cwd)) else os.path.expanduser("~")
    try:
        proc = subprocess.run(
            cmd,
            cwd=effective_cwd,
            env=build_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "isError": True,
            "text": (
                f"Codex timed out after {timeout_seconds}s. "
                f"For longer tasks, use codex_start + codex_status.\n"
                f"Stderr:\n{(exc.stderr or '')[-2000:]}"
            ),
        }
    except Exception as exc:
        return {"isError": True, "text": f"Failed to execute Codex CLI: {exc}"}

    parsed = extract_session_id_and_text(proc.stdout or "")
    file_msg = read_text_file(last_msg_path).strip()
    final_msg = file_msg or parsed.get("last_agent_text") or (proc.stdout or "").strip()
    session_id = parsed.get("session_id") or "unknown"

    parts = [
        f"session_id: {session_id}",
        f"exit_code: {proc.returncode}",
        f"cwd: {effective_cwd}",
        "",
        "--- Codex Response ---",
        final_msg or "(no response output)",
    ]
    if proc.returncode != 0 and proc.stderr:
        parts.extend(["", "--- Stderr ---", proc.stderr.strip()[-3000:]])

    return {"isError": proc.returncode != 0, "text": "\n".join(parts)}


def start_codex_async(args: Dict[str, Any]) -> Dict[str, Any]:
    prompt = args.get("prompt", "").strip()
    if not prompt:
        return {"isError": True, "text": "Missing required parameter: prompt"}

    os.makedirs(JOBS_DIR, exist_ok=True)
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    cwd = args.get("cwd")
    effective_cwd = cwd if (cwd and os.path.isdir(cwd)) else os.path.expanduser("~")
    last_msg_path = os.path.join(job_dir, "last_message.txt")
    stdout_path = os.path.join(job_dir, "stdout.jsonl")
    stderr_path = os.path.join(job_dir, "stderr.log")
    meta_path = os.path.join(job_dir, "meta.json")

    cmd = build_exec_cmd(args, last_msg_path)
    out_f = open(stdout_path, "w", encoding="utf-8")
    err_f = open(stderr_path, "w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=effective_cwd,
            env=build_env(),
            stdin=subprocess.DEVNULL,
            stdout=out_f,
            stderr=err_f,
            start_new_session=True,
        )
    except Exception as exc:
        out_f.close()
        err_f.close()
        return {"isError": True, "text": f"Failed to launch Codex job: {exc}"}

    out_f.close()
    err_f.close()
    ACTIVE_PROCS[job_id] = proc

    meta = {
        "job_id": job_id,
        "pid": proc.pid,
        "cwd": effective_cwd,
        "started_at": time.time(),
        "model": args.get("model") or DEFAULT_MODEL,
        "reasoning_effort": args.get("reasoning_effort") or DEFAULT_EFFORT,
        "sandbox": args.get("sandbox") or DEFAULT_SANDBOX,
        "session_id_requested": (args.get("session_id") or "").strip(),
        "prompt": prompt,
        "last_msg_path": last_msg_path,
        "stdout_path": stdout_path,
        "stderr_path": stderr_path,
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    return {
        "isError": False,
        "text": (
            f"Started background Codex job.\n"
            f"job_id: {job_id}\n"
            f"pid: {proc.pid}\n"
            f"cwd: {effective_cwd}\n"
            f"sandbox: {meta['sandbox']}\n"
            f"Call codex_status(job_id=\"{job_id}\", wait_seconds=30) to check progress or get results."
        ),
    }


def check_codex_status(args: Dict[str, Any]) -> Dict[str, Any]:
    job_id = (args.get("job_id") or "").strip()
    if not job_id:
        return {"isError": True, "text": "Missing required parameter: job_id"}
    wait_seconds = min(max(int(args.get("wait_seconds") or 0), 0), 120)

    job_dir = os.path.join(JOBS_DIR, job_id)
    meta_path = os.path.join(job_dir, "meta.json")
    if not os.path.exists(meta_path):
        return {"isError": True, "text": f"Unknown job_id: {job_id}"}

    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    proc = ACTIVE_PROCS.get(job_id)
    deadline = time.time() + wait_seconds
    while True:
        if proc is not None:
            ret = proc.poll()
            if ret is not None:
                break
        else:
            pid = meta.get("pid")
            if codex_history_reader._is_pid_running(pid):
                ret = None
            else:
                ret = meta.get("exit_code", 0)
                break
        if time.time() >= deadline:
            break
        time.sleep(1.0)

    stdout_text = read_text_file(meta["stdout_path"])
    stderr_text = read_text_file(meta["stderr_path"])
    parsed = extract_session_id_and_text(stdout_text)
    session_id = parsed.get("session_id") or meta.get("session_id_requested") or "pending"
    elapsed = int(time.time() - meta.get("started_at", time.time()))

    if ret is None:
        return {
            "isError": False,
            "text": (
                f"status: running\n"
                f"job_id: {job_id}\n"
                f"session_id: {session_id}\n"
                f"elapsed_seconds: {elapsed}\n"
                f"events_lines: {len(stdout_text.splitlines())}\n"
                f"Call codex_status(job_id=\"{job_id}\", wait_seconds=30) again shortly."
            ),
        }

    try:
        if meta.get("finished_at") is None or meta.get("session_id") != session_id:
            meta["session_id"] = session_id if session_id != "pending" else meta.get("session_id", "")
            meta["exit_code"] = ret
            meta["finished_at"] = meta.get("finished_at") or time.time()
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

    file_msg = read_text_file(meta["last_msg_path"]).strip()
    final_msg = file_msg or parsed.get("last_agent_text") or stdout_text.strip()[-4000:]
    parts = [
        "status: completed",
        f"job_id: {job_id}",
        f"session_id: {session_id}",
        f"exit_code: {ret}",
        f"elapsed_seconds: {elapsed}",
        "",
        "--- Codex Response ---",
        final_msg or "(no response output)",
    ]
    if ret != 0 and stderr_text.strip():
        parts.extend(["", "--- Stderr ---", stderr_text.strip()[-3000:]])

    return {"isError": ret != 0, "text": "\n".join(parts)}


def handle_list_sessions(args: Dict[str, Any]) -> Dict[str, Any]:
    res = codex_history_reader.list_sessions(
        query=args.get("query") or "",
        cwd=args.get("cwd") or "",
        source=args.get("source") or "all",
        include_subagents=bool(args.get("include_subagents", False)),
        limit=int(args.get("limit") or 30),
    )
    items = res.get("items") or []
    lines = [
        f"Matched {res['total_matched']} sessions "
        f"(showing {len(items)}; running_mcp_jobs={res['running_mcp_jobs']}, "
        f"total_mcp_jobs={res['total_mcp_jobs']}, total_codex_sessions={res['total_codex_sessions']})",
        "",
    ]
    for i, it in enumerate(items, start=1):
        sid = it.get("session_id") or "-"
        jid = it.get("job_id") or "-"
        src = it.get("source") or "-"
        st = it.get("status") or "-"
        ts = it.get("updated_at_iso") or "-"
        cwd = it.get("cwd") or "-"
        title = it.get("title") or "(untitled)"
        lines.append(f"{i}. [{st} | {src}] {title}")
        lines.append(f"   session_id: {sid} | job_id: {jid} | updated: {ts}")
        lines.append(f"   cwd: {cwd}")
    if not items:
        lines.append("(no matching sessions found)")
    return {"isError": False, "text": "\n".join(lines)}


def handle_read_session(args: Dict[str, Any]) -> Dict[str, Any]:
    sid = (args.get("session_id") or "").strip()
    jid = (args.get("job_id") or "").strip()
    if not sid and not jid:
        return {"isError": True, "text": "Provide either session_id or job_id."}

    last_turns = int(args.get("last_turns") if args.get("last_turns") is not None else 15)
    include_tools = bool(args.get("include_tools", True))
    include_reasoning = bool(args.get("include_reasoning", False))
    max_chars = int(args.get("max_chars") or 24000)
    export_path = (args.get("export_markdown_path") or "").strip()

    res = codex_history_reader.read_session(
        session_id=sid,
        job_id=jid,
        last_turns=last_turns,
        include_tools=include_tools,
        include_reasoning=include_reasoning,
        export_markdown_path=export_path,
    )
    if not res.get("ok"):
        return {"isError": True, "text": res.get("error") or "Failed to read session."}

    md = codex_history_reader.format_session_markdown(
        res["meta"], res["events"], max_chars=max_chars
    )
    header = [
        f"source_used: {res['source_used']}",
        f"events_returned: {res['returned_events']} / {res['total_events']}",
    ]
    if res.get("exported_markdown_path"):
        header.append(f"exported_markdown_path: {res['exported_markdown_path']}")
    header.append("")
    return {"isError": False, "text": "\n".join(header) + md}


def handle_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "codex_start":
        return start_codex_async(args)
    if name == "codex_status":
        return check_codex_status(args)
    if name == "codex_list_sessions":
        return handle_list_sessions(args)
    if name == "codex_read_session":
        return handle_read_session(args)

    timeout_seconds = int(args.get("timeout_seconds") or DEFAULT_SYNC_TIMEOUT)
    cwd = args.get("cwd")
    model = (args.get("model") or DEFAULT_MODEL or "").strip()
    effort = (args.get("reasoning_effort") or DEFAULT_EFFORT or "").strip()

    with tempfile.NamedTemporaryFile(prefix="codex-last-", suffix=".txt", delete=False) as tf:
        last_msg_path = tf.name

    try:
        if name == "codex_run":
            prompt = args.get("prompt", "").strip()
            if not prompt:
                return {"isError": True, "text": "Missing required parameter: prompt"}
            cmd = build_exec_cmd(args, last_msg_path)
            return run_codex_sync(cmd, cwd, timeout_seconds, last_msg_path)

        elif name == "codex_resume":
            prompt = args.get("prompt", "").strip()
            if not prompt:
                return {"isError": True, "text": "Missing required parameter: prompt"}
            session_id = (args.get("session_id") or "").strip()
            sandbox = args.get("sandbox") or DEFAULT_SANDBOX
            cmd = [CODEX_BIN, "exec", "resume"]
            if model:
                cmd.extend(["-m", model])
            if effort:
                cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
            append_resume_sandbox_args(cmd, sandbox)
            cmd.extend(
                [
                    "--json",
                    "-o",
                    last_msg_path,
                    "--skip-git-repo-check",
                    session_id if session_id else "--last",
                    prompt,
                ]
            )
            return run_codex_sync(cmd, cwd, timeout_seconds, last_msg_path)

        elif name == "codex_review":
            if not cwd:
                return {"isError": True, "text": "Missing required parameter: cwd"}
            prompt = (args.get("prompt") or "").strip()
            cmd = [CODEX_BIN, "exec", "review"]
            if model:
                cmd.extend(["-m", model])
            if effort:
                cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
            cmd.extend(["--json", "-o", last_msg_path])
            if prompt:
                cmd.append(prompt)
            return run_codex_sync(cmd, cwd, timeout_seconds, last_msg_path)

        else:
            return {"isError": True, "text": f"Unknown tool: {name}"}
    finally:
        try:
            if os.path.exists(last_msg_path):
                os.unlink(last_msg_path)
        except Exception:
            pass


def main() -> None:
    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            req = json.loads(raw_line)
        except Exception:
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if req_id is None:
            continue

        if method == "initialize":
            client_version = params.get("protocolVersion", "2024-11-05")
            send_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": client_version,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                }
            )
        elif method == "ping":
            send_message({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            send_message({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            res = handle_tool_call(tool_name, tool_args)
            send_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": res["text"]}],
                        "isError": res["isError"],
                    },
                }
            )
        else:
            send_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )


if __name__ == "__main__":
    main()
