#!/usr/bin/env python3
"""
Read-only reader for local OpenAI Codex sessions (~/.codex) and MCP background jobs (/tmp/codex-mcp-jobs).

Strictly read-only:
  - Uses SQLite read-only URI (?mode=ro) with immutable fallback; never mutates ~/.codex.
  - Supports state_5.sqlite, thread_history_1.sqlite, session_index.jsonl,
    sessions/**/*.jsonl and .jsonl.zst (via zstd -dc), and /tmp/codex-mcp-jobs/*.
  - Usable both as a Python module (imported by codex-mcp-server.py) and as a JSON CLI
    (invoked by the codex-monitor Antigravity Sidecar).
"""

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

CODEX_HOME = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
JOBS_DIR = os.environ.get("CODEX_MCP_JOBS_DIR", "/tmp/codex-mcp-jobs")
ZSTD_BIN = os.environ.get("ZSTD_BIN", shutil.which("zstd") or "/usr/bin/zstd")
PROMOTE_HISTORY_PATH = os.environ.get(
    "CODEX_PROMOTE_HISTORY",
    os.path.expanduser("~/.local/share/codex-promote-history.json"),
)


def _ts_to_iso(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        val = float(ts)
        if val > 1e12:
            val = val / 1000.0
        dt = datetime.datetime.fromtimestamp(val).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S %z")
    except Exception:
        return ""


def _parse_iso_ts(raw: Optional[str]) -> float:
    if not raw or not isinstance(raw, str):
        return 0.0
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
        if m:
            base, frac, tz = m.groups()
            if frac:
                frac = (frac + "000000")[:6]
                s = f"{base}.{frac}{tz}"
            else:
                s = f"{base}{tz}"
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def _open_sqlite_ro(path: str) -> Optional[sqlite3.Connection]:
    if not os.path.exists(path):
        return None
    for suffix in ("mode=ro", "mode=ro&immutable=1"):
        try:
            con = sqlite3.connect(f"file:{path}?{suffix}", uri=True, timeout=2.0)
            con.row_factory = sqlite3.Row
            return con
        except Exception:
            continue
    return None


def _is_pid_running(pid: Optional[int]) -> bool:
    if not pid or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    stat_path = f"/proc/{pid}/stat"
    if os.path.exists(stat_path):
        try:
            with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
                data = f.read()
            rparen = data.rfind(")")
            if rparen != -1:
                fields = data[rparen + 2 :].split()
                if fields and fields[0] == "Z":
                    return False
        except Exception:
            pass
    return True


def _read_text_safe(path: str, max_bytes: Optional[int] = None) -> str:
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            if max_bytes is not None:
                return f.read(max_bytes)
            return f.read()
    except Exception:
        return ""


def _read_jsonl_lines(path: str) -> List[str]:
    if not path or not os.path.exists(path):
        return []
    if path.endswith(".zst"):
        if ZSTD_BIN and os.path.exists(ZSTD_BIN):
            try:
                proc = subprocess.run(
                    [ZSTD_BIN, "-dc", path],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=15,
                )
                if proc.returncode == 0:
                    return proc.stdout.splitlines()
            except Exception:
                pass
        try:
            import zstandard  # type: ignore

            with open(path, "rb") as fh:
                dctx = zstandard.ZstdDecompressor()
                with dctx.stream_reader(fh) as reader:
                    return reader.read().decode("utf-8", errors="replace").splitlines()
        except Exception:
            return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except Exception:
        return []


def _load_session_index_names() -> Dict[str, Dict[str, Any]]:
    path = os.path.join(CODEX_HOME, "session_index.jsonl")
    names: Dict[str, Dict[str, Any]] = {}
    if not os.path.exists(path):
        return names
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                sid = d.get("id")
                if sid:
                    names[sid] = d
    except Exception:
        pass
    return names


def _classify_source(raw_source: Optional[str]) -> Tuple[str, bool]:
    s = (raw_source or "").strip()
    if not s:
        return ("codex", False)
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and "subagent" in obj:
                sub = obj["subagent"]
                if isinstance(sub, dict):
                    if sub.get("other") == "guardian":
                        return ("subagent:guardian", True)
                    if "thread_spawn" in sub:
                        ts = sub["thread_spawn"] or {}
                        nick = ts.get("agent_nickname") or ts.get("agent_path") or "spawn"
                        return (f"subagent:{nick}", True)
                return (f"subagent:{sub}", True)
        except Exception:
            pass
    return (s, "subagent" in s.lower() or "guardian" in s.lower())


def _clean_single_line(text: Optional[str], limit: int = 160) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", str(text)).strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 1] + "…"
    return cleaned


def _extract_mcp_job_summary(job_dir: str) -> Optional[Dict[str, Any]]:
    meta_path = os.path.join(job_dir, "meta.json")
    if not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8", errors="replace") as f:
            meta = json.load(f)
    except Exception:
        return None

    job_id = meta.get("job_id") or os.path.basename(job_dir)
    pid = meta.get("pid")
    running = bool(meta.get("_force_running")) or _is_pid_running(pid)
    stdout_path = meta.get("stdout_path") or os.path.join(job_dir, "stdout.jsonl")
    last_msg_path = meta.get("last_msg_path") or os.path.join(job_dir, "last_message.txt")
    stderr_path = meta.get("stderr_path") or os.path.join(job_dir, "stderr.log")

    started_at = float(meta.get("started_at") or 0.0)
    updated_at = started_at
    for p in (stdout_path, last_msg_path, meta_path):
        if p and os.path.exists(p):
            try:
                updated_at = max(updated_at, os.path.getmtime(p))
            except Exception:
                pass

    session_id = (meta.get("session_id") or meta.get("session_id_requested") or "").strip()
    first_agent_msg = ""
    event_count = 0
    if os.path.exists(stdout_path):
        try:
            with open(stdout_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    event_count += 1
                    if not line.startswith("{"):
                        continue
                    if not session_id or not first_agent_msg:
                        try:
                            evt = json.loads(line)
                        except Exception:
                            continue
                        if not session_id:
                            for k in ("thread_id", "session_id", "conversation_id"):
                                if isinstance(evt.get(k), str) and evt[k]:
                                    session_id = evt[k]
                                    break
                        if not first_agent_msg and evt.get("type") == "item.completed":
                            item = evt.get("item") or {}
                            if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
                                txt = item.get("text")
                                if isinstance(txt, str) and txt.strip():
                                    first_agent_msg = txt.strip()
        except Exception:
            pass

    prompt = (meta.get("prompt") or "").strip()
    last_msg = _read_text_safe(last_msg_path, max_bytes=2048).strip()
    title = _clean_single_line(prompt, 110) or _clean_single_line(first_agent_msg, 110) or f"MCP Job {job_id}"
    preview = _clean_single_line(last_msg or first_agent_msg or prompt, 180)
    elapsed = int((time.time() if running else updated_at) - started_at) if started_at else 0

    return {
        "id": job_id,
        "kind": "mcp_job",
        "job_id": job_id,
        "session_id": session_id or "",
        "source": "mcp_job",
        "is_subagent": False,
        "status": "running" if running else "completed",
        "title": title,
        "preview": preview,
        "cwd": meta.get("cwd") or "",
        "model": meta.get("model") or "",
        "reasoning_effort": meta.get("reasoning_effort") or "",
        "sandbox": meta.get("sandbox") or "",
        "started_at": started_at,
        "started_at_iso": _ts_to_iso(started_at),
        "updated_at": updated_at,
        "updated_at_iso": _ts_to_iso(updated_at),
        "elapsed_seconds": max(elapsed, 0),
        "event_count": event_count,
        "has_stderr": bool(_read_text_safe(stderr_path, max_bytes=128).strip()),
    }


def _list_mcp_jobs() -> List[Dict[str, Any]]:
    if not os.path.isdir(JOBS_DIR):
        return []
    jobs: List[Dict[str, Any]] = []
    try:
        entries = os.listdir(JOBS_DIR)
    except Exception:
        return []
    for name in entries:
        full = os.path.join(JOBS_DIR, name)
        if os.path.isdir(full):
            info = _extract_mcp_job_summary(full)
            if info:
                jobs.append(info)
    jobs.sort(key=lambda x: (1 if x["status"] == "running" else 0, x["updated_at"]), reverse=True)
    return jobs


def _list_codex_threads(include_subagents: bool = False) -> List[Dict[str, Any]]:
    idx_names = _load_session_index_names()
    items: Dict[str, Dict[str, Any]] = {}

    state_db = os.path.join(CODEX_HOME, "state_5.sqlite")
    con = _open_sqlite_ro(state_db)
    if con is not None:
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
            select_cols = [
                "id",
                "rollout_path",
                "created_at",
                "updated_at",
                "source",
                "cwd",
                "title",
                "first_user_message" if "first_user_message" in cols else "'' AS first_user_message",
                "name" if "name" in cols else "'' AS name",
                "preview" if "preview" in cols else "'' AS preview",
                "model" if "model" in cols else "'' AS model",
                "reasoning_effort" if "reasoning_effort" in cols else "'' AS reasoning_effort",
                "tokens_used" if "tokens_used" in cols else "0 AS tokens_used",
                "archived" if "archived" in cols else "0 AS archived",
            ]
            sql = f"SELECT {', '.join(select_cols)} FROM threads ORDER BY updated_at DESC"
            for row in con.execute(sql):
                sid = row["id"]
                src, is_sub = _classify_source(row["source"])
                if is_sub and not include_subagents:
                    continue
                idx_entry = idx_names.get(sid) or {}
                raw_name = (row["name"] or idx_entry.get("thread_name") or "").strip()
                raw_title = (row["title"] or row["first_user_message"] or "").strip()
                display_title = _clean_single_line(raw_name or raw_title or sid, 120)
                preview_src = row["preview"] or row["first_user_message"] or row["title"] or ""
                updated_at = float(row["updated_at"] or 0)
                created_at = float(row["created_at"] or 0)
                items[sid] = {
                    "id": sid,
                    "kind": "codex_session",
                    "job_id": "",
                    "session_id": sid,
                    "source": src,
                    "is_subagent": is_sub,
                    "status": "archived" if row["archived"] else "history",
                    "title": display_title,
                    "name": raw_name,
                    "preview": _clean_single_line(preview_src, 180),
                    "cwd": row["cwd"] or "",
                    "model": row["model"] or "",
                    "reasoning_effort": row["reasoning_effort"] or "",
                    "tokens_used": int(row["tokens_used"] or 0),
                    "rollout_path": row["rollout_path"] or "",
                    "created_at": created_at,
                    "created_at_iso": _ts_to_iso(created_at),
                    "updated_at": updated_at,
                    "updated_at_iso": _ts_to_iso(updated_at),
                }
        except Exception:
            pass
        finally:
            con.close()

    for sid, idx in idx_names.items():
        if sid in items:
            continue
        tname = (idx.get("thread_name") or "").strip()
        is_sub = tname.lower() == "guardian review"
        if is_sub and not include_subagents:
            continue
        ts = _parse_iso_ts(idx.get("updated_at"))
        items[sid] = {
            "id": sid,
            "kind": "codex_session",
            "job_id": "",
            "session_id": sid,
            "source": "codex",
            "is_subagent": is_sub,
            "status": "history",
            "title": _clean_single_line(tname or sid, 120),
            "name": tname,
            "preview": "",
            "cwd": "",
            "model": "",
            "reasoning_effort": "",
            "tokens_used": 0,
            "rollout_path": "",
            "created_at": ts,
            "created_at_iso": _ts_to_iso(ts),
            "updated_at": ts,
            "updated_at_iso": _ts_to_iso(ts),
        }

    result = list(items.values())
    result.sort(key=lambda x: x["updated_at"], reverse=True)
    return result


def list_sessions(
    query: str = "",
    cwd: str = "",
    source: str = "all",
    include_subagents: bool = False,
    limit: int = 30,
) -> Dict[str, Any]:
    src_norm = (source or "all").strip().lower()
    q_norm = (query or "").strip().lower()
    cwd_norm = (cwd or "").strip().lower()
    limit = min(max(int(limit or 30), 1), 200)

    mcp_jobs = _list_mcp_jobs()
    codex_threads = _list_codex_threads(include_subagents=include_subagents)

    job_by_sid: Dict[str, Dict[str, Any]] = {}
    for j in mcp_jobs:
        sid = j.get("session_id")
        if sid and sid not in job_by_sid:
            job_by_sid[sid] = j

    thread_by_sid = {t["session_id"]: t for t in codex_threads}
    for j in mcp_jobs:
        sid = j.get("session_id")
        if sid and sid in thread_by_sid:
            th = thread_by_sid[sid]
            if not j.get("title") or j["title"].startswith("MCP Job "):
                j["title"] = th["title"]
            elif th.get("name"):
                j["thread_name"] = th["name"]
            if not j.get("preview") and th.get("preview"):
                j["preview"] = th["preview"]

    for t in codex_threads:
        sid = t["session_id"]
        if sid in job_by_sid:
            j = job_by_sid[sid]
            t["job_id"] = j["job_id"]
            if j["status"] == "running":
                t["status"] = "running"

    if src_norm == "mcp_jobs":
        pool = list(mcp_jobs)
    elif src_norm == "codex":
        pool = list(codex_threads)
    elif src_norm in ("vscode", "exec", "cli"):
        pool = [t for t in codex_threads if t.get("source", "").lower() == src_norm]
    else:
        seen_sids = {t["session_id"] for t in codex_threads}
        pool = list(codex_threads)
        for j in mcp_jobs:
            sid = j.get("session_id")
            if not sid or sid not in seen_sids:
                pool.append(j)
        pool.sort(key=lambda x: (1 if x.get("status") == "running" else 0, x.get("updated_at") or 0), reverse=True)

    filtered: List[Dict[str, Any]] = []
    for item in pool:
        if cwd_norm and cwd_norm not in (item.get("cwd") or "").lower():
            continue
        if q_norm:
            hay = " ".join(
                str(item.get(k) or "")
                for k in ("id", "job_id", "session_id", "title", "name", "preview", "cwd", "source", "model")
            ).lower()
            if q_norm not in hay:
                continue
        filtered.append(item)

    running_count = sum(1 for j in mcp_jobs if j.get("status") == "running")
    return {
        "ok": True,
        "source": src_norm,
        "total_matched": len(filtered),
        "total_mcp_jobs": len(mcp_jobs),
        "running_mcp_jobs": running_count,
        "total_codex_sessions": len(codex_threads),
        "items": filtered[:limit],
    }


def _find_rollout_path(session_id: str) -> str:
    state_db = os.path.join(CODEX_HOME, "state_5.sqlite")
    con = _open_sqlite_ro(state_db)
    if con is not None:
        try:
            row = con.execute("SELECT rollout_path FROM threads WHERE id = ?", (session_id,)).fetchone()
            if row and row["rollout_path"] and os.path.exists(row["rollout_path"]):
                return row["rollout_path"]
        except Exception:
            pass
        finally:
            con.close()

    pattern = os.path.join(CODEX_HOME, "sessions", "*", "*", "*", f"*{session_id}*.jsonl*")
    matches = sorted(glob.glob(pattern))
    if matches:
        return matches[-1]
    return ""


def _parse_thread_history_item(
    item_type: str, raw_json: str, created_at_ms: Optional[int], ordinal: int
) -> Optional[Dict[str, Any]]:
    try:
        d = json.loads(raw_json)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None

    t = item_type or d.get("type") or ""
    ts_iso = _ts_to_iso(created_at_ms)

    if t == "userMessage":
        parts: List[str] = []
        for c in d.get("content") or []:
            if isinstance(c, dict):
                if c.get("type") in ("text", "input_text") and c.get("text"):
                    parts.append(str(c["text"]))
                elif c.get("type") in ("image", "localImage", "input_image"):
                    parts.append("[image]")
            elif isinstance(c, str):
                parts.append(c)
        text = "\n".join(parts).strip()
        if not text:
            return None
        return {"ordinal": ordinal, "kind": "user", "timestamp": ts_iso, "text": text}

    if t == "agentMessage":
        text = (d.get("text") or "").strip()
        if not text:
            return None
        return {
            "ordinal": ordinal,
            "kind": "assistant",
            "phase": d.get("phase") or "",
            "timestamp": ts_iso,
            "text": text,
        }

    if t == "commandExecution":
        return {
            "ordinal": ordinal,
            "kind": "command",
            "timestamp": ts_iso,
            "command": d.get("command") or "",
            "cwd": d.get("cwd") or "",
            "output": d.get("aggregatedOutput") or "",
            "exit_code": d.get("exitCode"),
            "duration_ms": d.get("durationMs"),
            "status": d.get("status") or "",
        }

    if t == "fileChange":
        changes = []
        for ch in d.get("changes") or []:
            if isinstance(ch, dict):
                kind_obj = ch.get("kind")
                kind_str = kind_obj.get("type") if isinstance(kind_obj, dict) else str(kind_obj or "")
                changes.append(
                    {
                        "path": ch.get("path") or "",
                        "kind": kind_str,
                        "diff": (ch.get("diff") or "")[:4000],
                    }
                )
        return {
            "ordinal": ordinal,
            "kind": "file_change",
            "timestamp": ts_iso,
            "status": d.get("status") or "",
            "changes": changes,
        }

    if t == "plan":
        text = (d.get("text") or "").strip()
        if not text:
            return None
        return {"ordinal": ordinal, "kind": "plan", "timestamp": ts_iso, "text": text}

    if t == "webSearch":
        return {
            "ordinal": ordinal,
            "kind": "web_search",
            "timestamp": ts_iso,
            "query": d.get("query") or "",
            "action": d.get("action") or {},
        }

    if t in ("mcpToolCall", "dynamicToolCall", "collabAgentToolCall"):
        return {
            "ordinal": ordinal,
            "kind": "tool_call",
            "tool_type": t,
            "timestamp": ts_iso,
            "server": d.get("server") or "",
            "tool": d.get("tool") or d.get("name") or t,
            "status": d.get("status") or "",
            "duration_ms": d.get("durationMs"),
            "arguments": d.get("arguments"),
            "error": d.get("error"),
        }

    if t == "reasoning":
        summary_list = d.get("summary") or []
        content_list = d.get("content") or []
        texts = [str(x) for x in summary_list if x] + [str(x) for x in content_list if x]
        text = "\n".join(texts).strip()
        if not text:
            return None
        return {"ordinal": ordinal, "kind": "reasoning", "timestamp": ts_iso, "text": text}

    if t == "contextCompaction":
        return {"ordinal": ordinal, "kind": "compaction", "timestamp": ts_iso, "text": "[Context compacted]"}

    return None


def _read_items_from_sqlite(session_id: str) -> List[Dict[str, Any]]:
    hist_db = os.path.join(CODEX_HOME, "thread_history_1.sqlite")
    con = _open_sqlite_ro(hist_db)
    if con is None:
        return []
    events: List[Dict[str, Any]] = []
    try:
        rows = con.execute(
            "SELECT rollout_ordinal, item_type, created_at_ms, item_json "
            "FROM thread_items WHERE thread_id = ? ORDER BY rollout_ordinal ASC",
            (session_id,),
        ).fetchall()
        for r in rows:
            ev = _parse_thread_history_item(r["item_type"], r["item_json"], r["created_at_ms"], r["rollout_ordinal"])
            if ev:
                events.append(ev)
    except Exception:
        return []
    finally:
        con.close()
    return events


def _read_items_from_rollout(path: str) -> List[Dict[str, Any]]:
    lines = _read_jsonl_lines(path)
    events: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        ts = d.get("timestamp") or ""
        t = d.get("type")
        payload = d.get("payload") if isinstance(d.get("payload"), dict) else {}

        if t == "response_item":
            pt = payload.get("type")
            if pt == "message":
                role = payload.get("role")
                parts = []
                for c in payload.get("content") or []:
                    if isinstance(c, dict) and c.get("text"):
                        parts.append(str(c["text"]))
                text = "\n".join(parts).strip()
                if text and role in ("user", "assistant"):
                    events.append(
                        {
                            "ordinal": idx,
                            "kind": "user" if role == "user" else "assistant",
                            "timestamp": ts,
                            "text": text,
                        }
                    )
            elif pt == "function_call":
                events.append(
                    {
                        "ordinal": idx,
                        "kind": "tool_call",
                        "tool_type": "function_call",
                        "timestamp": ts,
                        "tool": payload.get("name") or "tool",
                        "arguments": payload.get("arguments"),
                    }
                )
            elif pt == "function_call_output":
                events.append(
                    {
                        "ordinal": idx,
                        "kind": "command",
                        "timestamp": ts,
                        "command": payload.get("call_id") or "tool_output",
                        "output": str(payload.get("output") or "")[:4000],
                    }
                )
        elif t == "event_msg":
            pt = payload.get("type")
            if pt == "user_message" and payload.get("message"):
                events.append({"ordinal": idx, "kind": "user", "timestamp": ts, "text": str(payload["message"])})
            elif pt == "agent_message" and payload.get("message"):
                events.append({"ordinal": idx, "kind": "assistant", "timestamp": ts, "text": str(payload["message"])})
    return events


def _read_items_from_mcp_job(job_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    job_dir = os.path.join(JOBS_DIR, job_id)
    meta = _extract_mcp_job_summary(job_dir)
    if not meta:
        return ({}, [])
    meta_json = {}
    try:
        with open(os.path.join(job_dir, "meta.json"), "r", encoding="utf-8", errors="replace") as f:
            meta_json = json.load(f)
    except Exception:
        pass

    events: List[Dict[str, Any]] = []
    prompt = (meta_json.get("prompt") or "").strip()
    if prompt:
        events.append(
            {
                "ordinal": 0,
                "kind": "user",
                "timestamp": meta.get("started_at_iso") or "",
                "text": prompt,
            }
        )

    stdout_path = meta_json.get("stdout_path") or os.path.join(job_dir, "stdout.jsonl")
    lines = _read_jsonl_lines(stdout_path)
    by_id: Dict[str, int] = {}
    for idx, line in enumerate(lines, start=1):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except Exception:
            continue
        et = evt.get("type")
        if et not in ("item.started", "item.updated", "item.completed"):
            continue
        item = evt.get("item")
        if not isinstance(item, dict):
            continue
        it = item.get("type")
        iid = item.get("id") or f"line_{idx}"
        parsed: Optional[Dict[str, Any]] = None
        if it in ("agent_message", "message"):
            txt = (item.get("text") or "").strip()
            if txt:
                parsed = {"ordinal": idx, "kind": "assistant", "timestamp": "", "text": txt}
        elif it == "command_execution":
            parsed = {
                "ordinal": idx,
                "kind": "command",
                "timestamp": "",
                "command": item.get("command") or "",
                "output": item.get("aggregated_output") or "",
                "exit_code": item.get("exit_code"),
                "status": item.get("status") or ("completed" if et == "item.completed" else "in_progress"),
            }
        elif it == "file_change":
            parsed = {
                "ordinal": idx,
                "kind": "file_change",
                "timestamp": "",
                "status": item.get("status") or "",
                "changes": item.get("changes") or [],
            }
        elif it == "reasoning":
            txt = (item.get("text") or "").strip()
            if txt:
                parsed = {"ordinal": idx, "kind": "reasoning", "timestamp": "", "text": txt}
        elif it == "mcp_tool_call":
            parsed = {
                "ordinal": idx,
                "kind": "tool_call",
                "tool_type": "mcp_tool_call",
                "timestamp": "",
                "server": item.get("server") or "",
                "tool": item.get("tool") or "",
                "status": item.get("status") or "",
                "arguments": item.get("arguments"),
            }

        if parsed is not None:
            if iid in by_id:
                events[by_id[iid]] = parsed
            else:
                by_id[iid] = len(events)
                events.append(parsed)

    last_msg = _read_text_safe(meta_json.get("last_msg_path") or os.path.join(job_dir, "last_message.txt")).strip()
    if last_msg and not any(e.get("kind") == "assistant" and e.get("text", "").strip() == last_msg for e in events):
        events.append({"ordinal": len(events) + 1, "kind": "assistant", "timestamp": meta.get("updated_at_iso") or "", "text": last_msg})

    stderr_text = _read_text_safe(meta_json.get("stderr_path") or os.path.join(job_dir, "stderr.log"), max_bytes=4096).strip()
    if stderr_text:
        meta["stderr_preview"] = stderr_text[-1500:]

    return (meta, events)


def _load_promote_history() -> Dict[str, Any]:
    if not os.path.exists(PROMOTE_HISTORY_PATH):
        return {}
    try:
        with open(PROMOTE_HISTORY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _get_codex_meta(session_id: str) -> Dict[str, Any]:
    state_db = os.path.join(CODEX_HOME, "state_5.sqlite")
    idx_names = _load_session_index_names()
    prom_hist = _load_promote_history()
    con = _open_sqlite_ro(state_db)
    if con is not None:
        try:
            row = con.execute("SELECT * FROM threads WHERE id = ?", (session_id,)).fetchone()
            if row:
                keys = row.keys()
                src, is_sub = _classify_source(row["source"])
                raw_name = (row["name"] if "name" in keys else "") or (idx_names.get(session_id) or {}).get("thread_name") or ""
                title = _clean_single_line(raw_name or row["title"] or session_id, 140)
                return {
                    "id": session_id,
                    "kind": "codex_session",
                    "session_id": session_id,
                    "source": src,
                    "is_subagent": is_sub,
                    "promoted_to_ide": session_id in prom_hist,
                    "status": "archived" if ("archived" in keys and row["archived"]) else "history",
                    "title": title,
                    "name": raw_name,
                    "cwd": row["cwd"] or "",
                    "model": row["model"] if "model" in keys else "",
                    "reasoning_effort": row["reasoning_effort"] if "reasoning_effort" in keys else "",
                    "tokens_used": int(row["tokens_used"] or 0) if "tokens_used" in keys else 0,
                    "rollout_path": row["rollout_path"] or "",
                    "created_at": float(row["created_at"] or 0),
                    "created_at_iso": _ts_to_iso(row["created_at"]),
                    "updated_at": float(row["updated_at"] or 0),
                    "updated_at_iso": _ts_to_iso(row["updated_at"]),
                }
        except Exception:
            pass
        finally:
            con.close()

    idx = idx_names.get(session_id) or {}
    return {
        "id": session_id,
        "kind": "codex_session",
        "session_id": session_id,
        "source": "codex",
        "promoted_to_ide": session_id in prom_hist,
        "status": "history",
        "title": idx.get("thread_name") or session_id,
        "cwd": "",
        "updated_at_iso": idx.get("updated_at") or "",
    }


def _slice_last_turns(events: List[Dict[str, Any]], last_turns: int) -> List[Dict[str, Any]]:
    if last_turns <= 0 or not events:
        return events
    user_indices = [i for i, e in enumerate(events) if e.get("kind") == "user"]
    if len(user_indices) > last_turns:
        start_idx = user_indices[-last_turns]
        return events[start_idx:]
    return events


def format_session_markdown(meta: Dict[str, Any], events: List[Dict[str, Any]], max_chars: int = 0) -> str:
    lines: List[str] = []
    title = meta.get("title") or meta.get("session_id") or meta.get("job_id") or "Codex Session"
    lines.append(f"# {title}")
    lines.append("")
    meta_fields = [
        ("session_id", meta.get("session_id")),
        ("job_id", meta.get("job_id")),
        ("source", meta.get("source")),
        ("status", meta.get("status")),
        ("cwd", meta.get("cwd")),
        ("model", meta.get("model")),
        ("reasoning_effort", meta.get("reasoning_effort")),
        ("updated_at", meta.get("updated_at_iso")),
    ]
    for k, v in meta_fields:
        if v:
            lines.append(f"- **{k}**: `{v}`")
    lines.append("")
    lines.append("---")
    lines.append("")

    for ev in events:
        kind = ev.get("kind")
        ts = f" ({ev['timestamp']})" if ev.get("timestamp") else ""
        if kind == "user":
            lines.append(f"### User / Prompt{ts}")
            lines.append("")
            lines.append(ev.get("text") or "")
            lines.append("")
        elif kind == "assistant":
            phase = f" [{ev['phase']}]" if ev.get("phase") else ""
            lines.append(f"### Codex{phase}{ts}")
            lines.append("")
            lines.append(ev.get("text") or "")
            lines.append("")
        elif kind == "plan":
            lines.append(f"### Plan{ts}")
            lines.append("")
            lines.append(ev.get("text") or "")
            lines.append("")
        elif kind == "command":
            cmd = _clean_single_line(ev.get("command") or "", 140)
            ec = ev.get("exit_code")
            ec_str = f"exit={ec}" if ec is not None else (ev.get("status") or "")
            dur = f" {ev['duration_ms']}ms" if ev.get("duration_ms") is not None else ""
            out = (ev.get("output") or "").strip()
            if len(out) > 1200:
                out = out[:1200] + "\n... [truncated]"
            lines.append(f"<details><summary>Command ({ec_str}{dur}): <code>{cmd}</code></summary>")
            lines.append("")
            lines.append("```bash")
            lines.append(ev.get("command") or "")
            lines.append("```")
            if out:
                lines.append("```text")
                lines.append(out)
                lines.append("```")
            lines.append("</details>")
            lines.append("")
        elif kind == "file_change":
            changes = ev.get("changes") or []
            paths = ", ".join(os.path.basename(c.get("path") or "") for c in changes[:6])
            lines.append(f"<details><summary>File Change ({len(changes)} files): {paths}</summary>")
            lines.append("")
            for c in changes:
                lines.append(f"- `{c.get('kind', '')}` `{c.get('path', '')}`")
                diff = (c.get("diff") or "").strip()
                if diff:
                    lines.append("```diff")
                    lines.append(diff[:1200])
                    lines.append("```")
            lines.append("</details>")
            lines.append("")
        elif kind == "web_search":
            lines.append(f"- **Web Search**: `{ev.get('query', '')}`")
            lines.append("")
        elif kind == "tool_call":
            srv = f"{ev['server']}." if ev.get("server") else ""
            lines.append(f"- **Tool**: `{srv}{ev.get('tool', '')}` ({ev.get('status', '')})")
            lines.append("")
        elif kind == "reasoning":
            lines.append(f"<details><summary>Reasoning{ts}</summary>\n\n{ev.get('text', '')}\n\n</details>\n")
        elif kind == "compaction":
            lines.append(f"> *{ev.get('text', '[Context compacted]')}*\n")

    md = "\n".join(lines).strip() + "\n"
    if max_chars > 0 and len(md) > max_chars:
        head_len = min(1800, max_chars // 4)
        tail_len = max_chars - head_len - 80
        md = md[:head_len] + "\n\n... [middle truncated; pass larger max_chars or smaller last_turns] ...\n\n" + md[-tail_len:]
    return md


def read_session(
    session_id: str = "",
    job_id: str = "",
    last_turns: int = 20,
    include_tools: bool = True,
    include_reasoning: bool = False,
    max_items: int = 600,
    max_output_chars: int = 2500,
    export_markdown_path: str = "",
) -> Dict[str, Any]:
    sid = (session_id or "").strip()
    jid = (job_id or "").strip()

    if not sid and not jid:
        return {"ok": False, "error": "Provide either session_id or job_id."}

    meta: Dict[str, Any] = {}
    events: List[Dict[str, Any]] = []
    source_used = ""

    if jid:
        j_meta, j_events = _read_items_from_mcp_job(jid)
        if not j_meta:
            return {"ok": False, "error": f"Unknown job_id: {jid}"}
        meta = j_meta
        if not sid and j_meta.get("session_id"):
            sid = j_meta["session_id"]

        if j_meta.get("status") == "running" or not sid:
            events = j_events
            source_used = "mcp_job_live"
        else:
            sq_events = _read_items_from_sqlite(sid)
            if sq_events:
                events = sq_events
                source_used = "thread_history_sqlite"
                c_meta = _get_codex_meta(sid)
                meta["thread_title"] = c_meta.get("title") or ""
                meta["tokens_used"] = c_meta.get("tokens_used") or 0
                meta["promoted_to_ide"] = bool(c_meta.get("promoted_to_ide"))
                if c_meta.get("source") == "vscode":
                    meta["source"] = "vscode"
            else:
                events = j_events
                source_used = "mcp_job_stdout"
    else:
        meta = _get_codex_meta(sid)
        for j in _list_mcp_jobs():
            if j.get("session_id") == sid:
                meta["job_id"] = j["job_id"]
                if j.get("status") == "running":
                    meta["status"] = "running"
                    _, events = _read_items_from_mcp_job(j["job_id"])
                    source_used = "mcp_job_live"
                break

        if not events:
            events = _read_items_from_sqlite(sid)
            if events:
                source_used = "thread_history_sqlite"

        if not events:
            rpath = meta.get("rollout_path") or _find_rollout_path(sid)
            if rpath:
                events = _read_items_from_rollout(rpath)
                source_used = "rollout_jsonl"

        if not events and meta.get("job_id"):
            _, events = _read_items_from_mcp_job(meta["job_id"])
            source_used = "mcp_job_stdout"

    total_events = len(events)
    if last_turns and last_turns > 0:
        events = _slice_last_turns(events, last_turns)

    filtered_events: List[Dict[str, Any]] = []
    for ev in events:
        k = ev.get("kind")
        if k == "reasoning" and not include_reasoning:
            continue
        if not include_tools and k in ("command", "file_change", "web_search", "tool_call"):
            continue
        ev_copy = dict(ev)
        if k == "command" and isinstance(ev_copy.get("output"), str) and len(ev_copy["output"]) > max_output_chars:
            ev_copy["output"] = ev_copy["output"][:max_output_chars] + "\n... [truncated]"
        filtered_events.append(ev_copy)

    truncated_items = False
    if max_items > 0 and len(filtered_events) > max_items:
        first_user = next((e for e in filtered_events if e.get("kind") == "user"), None)
        tail = filtered_events[-(max_items - (1 if first_user else 0)) :]
        if first_user and (not tail or tail[0] is not first_user):
            filtered_events = [first_user] + tail
        else:
            filtered_events = tail
        truncated_items = True

    exported_path = ""
    if export_markdown_path:
        abs_out = os.path.abspath(os.path.expanduser(export_markdown_path))
        os.makedirs(os.path.dirname(abs_out), exist_ok=True)
        md_full = format_session_markdown(meta, filtered_events, max_chars=0)
        with open(abs_out, "w", encoding="utf-8") as f:
            f.write(md_full)
        exported_path = abs_out

    return {
        "ok": True,
        "source_used": source_used or "empty",
        "meta": meta,
        "total_events": total_events,
        "returned_events": len(filtered_events),
        "truncated_items": truncated_items,
        "exported_markdown_path": exported_path,
        "events": filtered_events,
    }


def _cli() -> None:
    p = argparse.ArgumentParser(description="Read-only Codex session & MCP job reader")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list")
    p_list.add_argument("--query", default="")
    p_list.add_argument("--cwd", default="")
    p_list.add_argument("--source", default="all")
    p_list.add_argument("--include-subagents", action="store_true")
    p_list.add_argument("--limit", type=int, default=60)

    p_read = sub.add_parser("read")
    p_read.add_argument("--session-id", default="")
    p_read.add_argument("--job-id", default="")
    p_read.add_argument("--last-turns", type=int, default=30)
    p_read.add_argument("--no-tools", action="store_true")
    p_read.add_argument("--include-reasoning", action="store_true")
    p_read.add_argument("--max-items", type=int, default=500)
    p_read.add_argument("--export-md", default="")

    args = p.parse_args()
    if args.cmd == "list":
        res = list_sessions(
            query=args.query,
            cwd=args.cwd,
            source=args.source,
            include_subagents=args.include_subagents,
            limit=args.limit,
        )
    else:
        res = read_session(
            session_id=args.session_id,
            job_id=args.job_id,
            last_turns=args.last_turns,
            include_tools=not args.no_tools,
            include_reasoning=args.include_reasoning,
            max_items=args.max_items,
            export_markdown_path=args.export_md,
        )
    sys.stdout.write(json.dumps(res, ensure_ascii=False))
    sys.stdout.flush()


if __name__ == "__main__":
    _cli()
