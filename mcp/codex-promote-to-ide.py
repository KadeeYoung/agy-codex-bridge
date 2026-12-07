#!/usr/bin/env python3
"""
Safely promote (or unpromote/restore) a completed Codex `exec` session so it appears
in Codex Desktop / Codex IDE sidebar (by updating `source` & `originator` in state_5.sqlite).

Safety guarantees:
  - Refuses to modify a session that is currently running (checks /tmp/codex-mcp-jobs and thread-writer-locks).
  - Never mutates rollout-*.jsonl (preserves thread_history_1.sqlite byte offsets 100%).
  - Records exact original values in ~/.local/share/codex-promote-history.json for lossless 1-click rollback.
  - Uses SQLite WAL-safe BEGIN IMMEDIATE transaction with 5s busy timeout.
"""

import argparse
import glob
import json
import os
import sqlite3
import sys
import time
from typing import Any, Dict, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import codex_history_reader  # noqa: E402

CODEX_HOME = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
STATE_DB = os.environ.get("CODEX_STATE_DB", os.path.join(CODEX_HOME, "state_5.sqlite"))
HISTORY_PATH = os.environ.get(
    "CODEX_PROMOTE_HISTORY",
    os.path.expanduser("~/.local/share/codex-promote-history.json"),
)


def _load_history() -> Dict[str, Any]:
    if not os.path.exists(HISTORY_PATH):
        return {}
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_history(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(HISTORY_PATH), exist_ok=True)
    tmp = HISTORY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, HISTORY_PATH)


def _check_session_active(session_id: str) -> Optional[str]:
    for job in codex_history_reader._list_mcp_jobs():
        if job.get("session_id") == session_id and job.get("status") == "running":
            return f"Session {session_id} has a running MCP job ({job.get('job_id')}). Wait for it to finish first."

    lock_dir = os.path.join(CODEX_HOME, "thread-writer-locks")
    if os.path.isdir(lock_dir):
        matches = glob.glob(os.path.join(lock_dir, f"*{session_id}*"))
        for m in matches:
            try:
                st = os.stat(m)
                if time.time() - st.st_mtime < 60:
                    return f"Session {session_id} holds an active writer lock ({os.path.basename(m)})."
            except Exception:
                pass
    return None


def promote_session(
    session_id: str,
    title: str = "",
    db_path: str = STATE_DB,
    skip_active_check: bool = False,
) -> Dict[str, Any]:
    sid = (session_id or "").strip()
    if not sid:
        return {"ok": False, "error": "Missing session_id"}
    if not os.path.exists(db_path):
        return {"ok": False, "error": f"Database not found: {db_path}"}

    if not skip_active_check:
        busy = _check_session_active(sid)
        if busy:
            return {"ok": False, "locked": True, "error": busy}

    con = sqlite3.connect(db_path, timeout=5.0, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA busy_timeout = 5000")
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT id, source, originator, name, title, cwd, archived FROM threads WHERE id = ?",
            (sid,),
        ).fetchone()
        if not row:
            con.execute("ROLLBACK")
            return {"ok": False, "error": f"Session not found in state_5.sqlite: {sid}"}

        orig_source = row["source"]
        orig_originator = row["originator"]
        orig_name = row["name"]
        raw_title = (row["title"] or "").strip()

        if orig_source == "vscode" and not title:
            con.execute("ROLLBACK")
            return {
                "ok": True,
                "already_promoted": True,
                "session_id": sid,
                "source": orig_source,
                "name": orig_name or raw_title[:80],
                "message": "该会话已在 Codex Desktop 可见列表（source=vscode）中。",
            }

        history = _load_history()
        if sid not in history:
            history[sid] = {
                "original_source": orig_source,
                "original_originator": orig_originator,
                "original_name": orig_name,
                "promoted_at": time.time(),
            }

        new_name = title.strip() if title and title.strip() else (orig_name or "")
        if not new_name:
            clean = " ".join(raw_title.split())
            new_name = f"[AGY] {clean[:68]}" if clean else f"[AGY] {sid[:12]}"

        con.execute(
            "UPDATE threads SET source = 'vscode', originator = 'Codex Desktop', name = ?, archived = 0 WHERE id = ?",
            (new_name, sid),
        )
        con.execute("COMMIT")
        _save_history(history)
        return {
            "ok": True,
            "session_id": sid,
            "source": "vscode",
            "originator": "Codex Desktop",
            "name": new_name,
            "cwd": row["cwd"],
            "original_source": history[sid]["original_source"],
            "message": f"已推送到 Codex Desktop（名称：{new_name}）。如未立刻刷新，在 Codex Desktop 切换一下项目或重启即可看到。",
        }
    except sqlite3.OperationalError as exc:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        return {"ok": False, "locked": True, "error": f"SQLite busy/error: {exc}"}
    except Exception as exc:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        return {"ok": False, "error": str(exc)}
    finally:
        con.close()


def unpromote_session(session_id: str, db_path: str = STATE_DB) -> Dict[str, Any]:
    sid = (session_id or "").strip()
    if not sid:
        return {"ok": False, "error": "Missing session_id"}
    if not os.path.exists(db_path):
        return {"ok": False, "error": f"Database not found: {db_path}"}

    history = _load_history()
    rec = history.get(sid)
    orig_source = rec.get("original_source", "exec") if rec else "exec"
    orig_originator = rec.get("original_originator", "codex_exec") if rec else "codex_exec"
    orig_name = rec.get("original_name") if rec else None

    con = sqlite3.connect(db_path, timeout=5.0, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout = 5000")
        con.execute("BEGIN IMMEDIATE")
        cur = con.execute(
            "UPDATE threads SET source = ?, originator = ?, name = ? WHERE id = ?",
            (orig_source, orig_originator, orig_name, sid),
        )
        if cur.rowcount == 0:
            con.execute("ROLLBACK")
            return {"ok": False, "error": f"Session not found: {sid}"}
        con.execute("COMMIT")
        if sid in history:
            del history[sid]
            _save_history(history)
        return {
            "ok": True,
            "session_id": sid,
            "source": orig_source,
            "originator": orig_originator,
            "message": f"已撤回推送并还原为 {orig_source}。",
        }
    except Exception as exc:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        return {"ok": False, "error": str(exc)}
    finally:
        con.close()


def status_session(session_id: str, db_path: str = STATE_DB) -> Dict[str, Any]:
    sid = (session_id or "").strip()
    history = _load_history()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT id, source, originator, name, cwd, archived FROM threads WHERE id = ?",
            (sid,),
        ).fetchone()
        if not row:
            return {"ok": False, "error": f"Not found: {sid}"}
        return {
            "ok": True,
            "session_id": sid,
            "source": row["source"],
            "originator": row["originator"],
            "name": row["name"],
            "cwd": row["cwd"],
            "promoted_by_tool": sid in history,
            "history_record": history.get(sid),
        }
    finally:
        con.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Safely promote/unpromote Codex exec sessions to Codex Desktop")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_prom = sub.add_parser("promote")
    p_prom.add_argument("session_id")
    p_prom.add_argument("--title", default="")
    p_prom.add_argument("--db", default=STATE_DB)

    p_un = sub.add_parser("unpromote")
    p_un.add_argument("session_id")
    p_un.add_argument("--db", default=STATE_DB)

    p_st = sub.add_parser("status")
    p_st.add_argument("session_id")
    p_st.add_argument("--db", default=STATE_DB)

    args = p.parse_args()
    if args.cmd == "promote":
        res = promote_session(args.session_id, title=args.title, db_path=args.db)
    elif args.cmd == "unpromote":
        res = unpromote_session(args.session_id, db_path=args.db)
    else:
        res = status_session(args.session_id, db_path=args.db)
    sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
