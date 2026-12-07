#!/usr/bin/env python3
"""
Zero-dependency Python 3 standalone HTTP launcher for Codex Conversation Monitor.
Binds strictly to 127.0.0.1 (ideal for local preview or SSH port forwarding).

Usage:
  python3 standalone.py --port 18766
"""

import argparse
import http.server
import importlib.util
import json
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(HERE, "index.html")


def _find_mcp_dir() -> str:
    repo_mcp = os.path.abspath(os.path.join(HERE, "..", "..", "mcp"))
    if os.path.exists(os.path.join(repo_mcp, "codex_history_reader.py")):
        return repo_mcp
    return os.path.expanduser("~/.local/bin")


MCP_DIR = _find_mcp_dir()
if MCP_DIR not in sys.path:
    sys.path.insert(0, MCP_DIR)

import codex_history_reader  # noqa: E402

_prom_path = os.path.join(MCP_DIR, "codex-promote-to-ide.py")
_prom_spec = importlib.util.spec_from_file_location("codex_promote", _prom_path)
codex_promote = importlib.util.module_from_spec(_prom_spec)
_prom_spec.loader.exec_module(codex_promote)


class MonitorHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        pass

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if path == "/preload.js":
            self._send(200, "application/javascript; charset=utf-8", b"// standalone mode\n")
            return
        if path == "/healthz":
            self._send(200, "application/json; charset=utf-8", b'{"ok":true,"mode":"python_standalone"}')
            return
        if path == "/api/sessions":
            data = codex_history_reader.list_sessions(
                query=qs.get("query", ""),
                cwd=qs.get("cwd", ""),
                source=qs.get("source", "all"),
                include_subagents=qs.get("include_subagents") in ("1", "true"),
                limit=int(qs.get("limit", "80") or 80),
            )
            self._send(200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return
        if path == "/api/session":
            data = codex_history_reader.read_session(
                session_id=qs.get("session_id", ""),
                job_id=qs.get("job_id", ""),
                last_turns=int(qs.get("last_turns", "30") or 0),
                include_tools=qs.get("include_tools", "1") not in ("0", "false"),
                include_reasoning=qs.get("include_reasoning", "0") in ("1", "true"),
                max_items=int(qs.get("max_items", "500") or 500),
            )
            self._send(200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return

        with open(HTML_PATH, "rb") as f:
            self._send(200, "text/html; charset=utf-8", f.read())

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if path == "/api/promote":
            data = codex_promote.promote_session(qs.get("session_id", ""), title=qs.get("title", ""))
            self._send(200 if data.get("ok") else 400, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return
        if path == "/api/unpromote":
            data = codex_promote.unpromote_session(qs.get("session_id", ""))
            self._send(200 if data.get("ok") else 400, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return
        self._send(404, "application/json; charset=utf-8", b'{"ok":false,"error":"Not Found"}')


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone Codex Conversation Monitor")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "18766")))
    args = parser.parse_args()
    srv = http.server.ThreadingHTTPServer((args.host, args.port), MonitorHandler)
    print(f"Codex Monitor (Python standalone) listening on http://{args.host}:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
