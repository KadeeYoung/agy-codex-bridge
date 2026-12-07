#!/usr/bin/env python3
"""
Automated self-test suite for agy-codex-bridge (uses an isolated temporary ~/.codex mock DB).
Never touches the user's real ~/.codex directory.
"""

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MCP_DIR = os.path.join(REPO_ROOT, "mcp")
SIDECAR_DIR = os.path.join(REPO_ROOT, "sidecars", "codex-monitor")


def create_mock_env(tmp: str):
    codex_home = os.path.join(tmp, "codex_home")
    jobs_dir = os.path.join(tmp, "mcp_jobs")
    prom_hist = os.path.join(tmp, "promote-history.json")
    os.makedirs(codex_home, exist_ok=True)
    os.makedirs(jobs_dir, exist_ok=True)

    now = int(time.time())
    state_db = os.path.join(codex_home, "state_5.sqlite")
    hist_db = os.path.join(codex_home, "thread_history_1.sqlite")

    sid_exec = "01a90001-1111-7000-8000-000000000001"
    sid_ide = "01a90002-2222-7000-8000-000000000002"
    sid_live = "01a90003-3333-7000-8000-000000000003"

    con = sqlite3.connect(state_db)
    con.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER,
            source TEXT, cwd TEXT, title TEXT, first_user_message TEXT, name TEXT,
            preview TEXT, model TEXT, reasoning_effort TEXT, tokens_used INTEGER,
            archived INTEGER, originator TEXT
        )
        """
    )
    con.executemany(
        "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (sid_exec, "", now - 300, now - 60, "exec", "/workspace/demo-app",
             "Fix streaming backpressure", "Fix streaming backpressure", None,
             "28 passed", "gpt-5.4", "high", 50000, 0, "codex_exec"),
            (sid_ide, "", now - 600, now - 120, "vscode", "/workspace/demo-app",
             "Design auth middleware", "Design auth middleware", "Auth Middleware Design",
             "Done", "gpt-5.4", "medium", 32000, 0, "Codex Desktop"),
        ],
    )
    con.commit()
    con.close()

    hcon = sqlite3.connect(hist_db)
    hcon.execute(
        """
        CREATE TABLE thread_items (
            thread_id TEXT, turn_id TEXT, item_id TEXT,
            rollout_ordinal INTEGER, created_at_ms INTEGER, item_json TEXT, item_type TEXT
        )
        """
    )
    hcon.executemany(
        "INSERT INTO thread_items VALUES (?,?,?,?,?,?,?)",
        [
            (sid_exec, "t1", "u1", 1, (now - 290) * 1000,
             json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "Fix backpressure"}]}), "userMessage"),
            (sid_exec, "t1", "c1", 2, (now - 200) * 1000,
             json.dumps({"type": "commandExecution", "command": "pytest -q", "aggregatedOutput": "28 passed", "exitCode": 0, "durationMs": 420, "status": "completed"}), "commandExecution"),
            (sid_exec, "t1", "a1", 3, (now - 60) * 1000,
             json.dumps({"type": "agentMessage", "phase": "final_answer", "text": "All 28 tests pass."}), "agentMessage"),
        ],
    )
    hcon.commit()
    hcon.close()

    # Running mock MCP job
    live_dir = os.path.join(jobs_dir, "joblive00001")
    os.makedirs(live_dir, exist_ok=True)
    with open(os.path.join(live_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "job_id": "joblive00001",
                "pid": os.getpid(),
                "_force_running": True,
                "cwd": "/workspace/demo-app",
                "started_at": now - 15,
                "session_id": sid_live,
                "prompt": "Run benchmark",
            },
            f,
        )
    with open(os.path.join(live_dir, "stdout.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "thread.started", "thread_id": sid_live}) + "\n")

    env = os.environ.copy()
    env["CODEX_HOME"] = codex_home
    env["CODEX_MCP_JOBS_DIR"] = jobs_dir
    env["CODEX_PROMOTE_HISTORY"] = prom_hist
    return env, state_db, sid_exec, sid_ide, sid_live


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="agy-codex-test-")
    try:
        env, state_db, sid_exec, sid_ide, sid_live = create_mock_env(tmp)

        # 1. Verify sidecar manifests
        for fname in ("sidecar.json", "package.json"):
            with open(os.path.join(SIDECAR_DIR, fname), "r", encoding="utf-8") as f:
                json.load(f)
        print("[PASS] sidecar JSON manifests")

        # 2. Unit-test build_exec_cmd resume sandbox flags
        sys.path.insert(0, MCP_DIR)
        spec = importlib.util.spec_from_file_location("mcp_srv", os.path.join(MCP_DIR, "codex-mcp-server.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        c1 = mod.build_exec_cmd({"prompt": "hi", "session_id": sid_exec, "sandbox": "danger-full-access"}, "/tmp/m.txt")
        assert "--dangerously-bypass-approvals-and-sandbox" in c1, c1
        c2 = mod.build_exec_cmd({"prompt": "hi", "session_id": sid_exec, "sandbox": "workspace-write"}, "/tmp/m.txt")
        assert 'sandbox_mode="workspace-write"' in c2, c2
        c3 = mod.build_exec_cmd({"prompt": "hi", "session_id": sid_exec, "sandbox": "read-only"}, "/tmp/m.txt")
        assert 'sandbox_mode="read-only"' in c3, c3
        print("[PASS] build_exec_cmd resume sandbox preservation")

        # 3. MCP JSON-RPC end-to-end test
        md_out = os.path.join(tmp, "exported.md")
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "codex_list_sessions", "arguments": {"query": "backpressure"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "codex_read_session", "arguments": {"session_id": sid_exec, "export_markdown_path": md_out}}},
        ]
        p = subprocess.run(
            [sys.executable, os.path.join(MCP_DIR, "codex-mcp-server.py")],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert p.returncode == 0, p.stderr
        resps = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        assert len(resps) == 4
        tools = [t["name"] for t in resps[1]["result"]["tools"]]
        assert len(tools) == 7 and "codex_list_sessions" in tools and "codex_read_session" in tools
        assert not resps[2]["result"]["isError"] and sid_exec in resps[2]["result"]["content"][0]["text"]
        assert not resps[3]["result"]["isError"] and os.path.exists(md_out)
        print("[PASS] MCP JSON-RPC (7 tools + list + read + markdown export)")

        # 4. Promote / Unpromote safety & round-trip test
        def run_prom(*args):
            return subprocess.run(
                [sys.executable, os.path.join(MCP_DIR, "codex-promote-to-ide.py"), *args],
                env=env, capture_output=True, text=True, timeout=10,
            )

        # Running session must be rejected
        p_busy = run_prom("promote", sid_live, "--db", state_db)
        assert p_busy.returncode != 0 and json.loads(p_busy.stdout).get("locked"), p_busy.stdout

        # Completed exec session promotes cleanly & restores cleanly
        p_ok = run_prom("promote", sid_exec, "--title", "[AGY] Demo", "--db", state_db)
        assert p_ok.returncode == 0 and json.loads(p_ok.stdout)["source"] == "vscode", p_ok.stdout
        p_un = run_prom("unpromote", sid_exec, "--db", state_db)
        assert p_un.returncode == 0 and json.loads(p_un.stdout)["source"] == "exec", p_un.stdout
        print("[PASS] codex-promote-to-ide safety & round-trip")

        # 5. Standalone HTTP API smoke test
        srv = subprocess.Popen(
            [sys.executable, os.path.join(SIDECAR_DIR, "standalone.py"), "--port", "18793"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.7)
            for path in ("/", "/healthz", "/api/sessions?limit=10", f"/api/session?session_id={sid_exec}"):
                with urllib.request.urlopen(f"http://127.0.0.1:18793{path}", timeout=5) as r:
                    assert r.status == 200
            req_p = urllib.request.Request(f"http://127.0.0.1:18793/api/promote?session_id={sid_exec}", method="POST")
            with urllib.request.urlopen(req_p, timeout=5) as r:
                assert json.loads(r.read())["ok"]
            req_u = urllib.request.Request(f"http://127.0.0.1:18793/api/unpromote?session_id={sid_exec}", method="POST")
            with urllib.request.urlopen(req_u, timeout=5) as r:
                assert json.loads(r.read())["ok"]
            print("[PASS] standalone HTTP GET + POST /api/promote & /api/unpromote")
        finally:
            srv.terminate()
            srv.wait(timeout=5)

        # 6. Node syntax check on server.mjs if node is available
        node_bin = shutil.which("node") or os.path.expanduser("~/.local/bin/node")
        if node_bin and os.path.exists(node_bin):
            chk = subprocess.run([node_bin, "--check", os.path.join(SIDECAR_DIR, "server.mjs")], capture_output=True, text=True)
            assert chk.returncode == 0, chk.stderr
            print("[PASS] server.mjs syntax check")

        print("\nALL TESTS PASSED!")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
