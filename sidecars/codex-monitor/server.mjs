/**
 * Antigravity Sidecar backend for Codex Conversation Monitor.
 *
 * Delegates read-only SQLite / JSONL / .jsonl.zst / MCP-job parsing to codex_history_reader.py,
 * and opt-in promote/unpromote actions to codex-promote-to-ide.py.
 */
import { execFile } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import http from 'node:http';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const HTML_PATH = join(__dirname, 'index.html');
const PYTHON_BIN = process.env.PYTHON_BIN || 'python3';

function resolveHelper(envKey, filename) {
  if (process.env[envKey] && existsSync(process.env[envKey])) return process.env[envKey];
  const localBin = join(homedir(), '.local', 'bin', filename);
  if (existsSync(localBin)) return localBin;
  const repoLocal = join(__dirname, '..', '..', 'mcp', filename);
  if (existsSync(repoLocal)) return repoLocal;
  return localBin;
}

const READER_SCRIPT = resolveHelper('CODEX_READER_SCRIPT', 'codex_history_reader.py');
const PROMOTE_SCRIPT = resolveHelper('CODEX_PROMOTE_SCRIPT', 'codex-promote-to-ide.py');

function readHtml() {
  return readFileSync(HTML_PATH, 'utf-8');
}

function runPythonJson(scriptPath, args) {
  return new Promise((resolve) => {
    execFile(
      PYTHON_BIN,
      [scriptPath, ...args],
      { maxBuffer: 32 * 1024 * 1024, timeout: 20000 },
      (err, stdout, stderr) => {
        if (stdout && stdout.trim().startsWith('{')) {
          try {
            resolve(JSON.parse(stdout));
            return;
          } catch {}
        }
        if (err) {
          resolve({ ok: false, error: (stderr || err.message || 'Helper failed').trim() });
          return;
        }
        try {
          resolve(JSON.parse(stdout));
        } catch (parseErr) {
          resolve({ ok: false, error: `Invalid JSON: ${parseErr.message}` });
        }
      },
    );
  });
}

function extractParams(req) {
  if (!req) return {};
  if (typeof req.url === 'string') {
    const u = new URL(req.url, 'http://127.0.0.1');
    const out = {};
    for (const [k, v] of u.searchParams.entries()) out[k] = v;
    return out;
  }
  const src = (req && typeof req.query === 'object' && req.query) ? req.query : req;
  const out = {};
  for (const [k, v] of Object.entries(src || {})) {
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
      out[k] = String(v);
    }
  }
  return out;
}

async function handleListSessions(req) {
  const q = extractParams(req);
  const args = ['list', '--source', q.source || 'all', '--limit', String(Number(q.limit) || 80)];
  if (q.query) args.push('--query', q.query);
  if (q.cwd) args.push('--cwd', q.cwd);
  if (q.include_subagents === '1' || q.include_subagents === 'true') {
    args.push('--include-subagents');
  }
  return runPythonJson(READER_SCRIPT, args);
}

async function handleReadSession(req) {
  const q = extractParams(req);
  const args = ['read'];
  if (q.session_id) args.push('--session-id', q.session_id);
  if (q.job_id) args.push('--job-id', q.job_id);
  if (q.last_turns !== undefined && q.last_turns !== '') {
    args.push('--last-turns', String(Number(q.last_turns) || 0));
  } else {
    args.push('--last-turns', '30');
  }
  if (q.include_tools === '0' || q.include_tools === 'false') args.push('--no-tools');
  if (q.include_reasoning === '1' || q.include_reasoning === 'true') args.push('--include-reasoning');
  args.push('--max-items', String(Number(q.max_items) || 500));
  return runPythonJson(READER_SCRIPT, args);
}

async function handlePromote(req) {
  const q = extractParams(req);
  const sid = (q.session_id || '').trim();
  if (!sid) return { ok: false, error: 'Missing session_id' };
  const args = ['promote', sid];
  if (q.title) args.push('--title', q.title);
  return runPythonJson(PROMOTE_SCRIPT, args);
}

async function handleUnpromote(req) {
  const q = extractParams(req);
  const sid = (q.session_id || '').trim();
  if (!sid) return { ok: false, error: 'Missing session_id' };
  return runPythonJson(PROMOTE_SCRIPT, ['unpromote', sid]);
}

async function start() {
  if (
    process.env.ANTIGRAVITY_LS_ADDRESS &&
    process.env.ANTIGRAVITY_CSRF_TOKEN &&
    process.env.ANTIGRAVITY_SIDECAR_WEB_PORT
  ) {
    const { SidecarApp } = await import('sidecar_sdk');
    const app = new SidecarApp();
    app.page('/', () => readHtml());
    app.api('/api/sessions', (req) => handleListSessions(req), 'GET');
    app.api('/api/session', (req) => handleReadSession(req), 'GET');
    app.api('/api/promote', (req) => handlePromote(req), 'POST');
    app.api('/api/unpromote', (req) => handleUnpromote(req), 'POST');
    app.api('/healthz', () => ({ ok: true, mode: 'sidecar_sdk' }), 'GET');
    await app.run();
    return;
  }

  if (process.env.CODEX_MONITOR_STANDALONE !== '1') {
    console.error(
      '[codex-monitor] Antigravity sidecar_sdk environment not detected. Set CODEX_MONITOR_STANDALONE=1 for local standalone mode.',
    );
    process.exit(1);
  }

  const PORT = Number(process.env.ANTIGRAVITY_SIDECAR_WEB_PORT || process.env.PORT || 18766);
  const server = http.createServer(async (req, res) => {
    const urlPath = (req.url || '/').split('?')[0];
    if (urlPath === '/preload.js') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      res.end('// standalone mode\n');
      return;
    }
    if ((urlPath === '/api/sessions' || urlPath.endsWith('/api/sessions')) && req.method === 'GET') {
      const data = await handleListSessions(req);
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(data));
      return;
    }
    if ((urlPath === '/api/session' || urlPath.endsWith('/api/session')) && req.method === 'GET') {
      const data = await handleReadSession(req);
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(data));
      return;
    }
    if ((urlPath === '/api/promote' || urlPath.endsWith('/api/promote')) && req.method === 'POST') {
      const data = await handlePromote(req);
      res.writeHead(data.ok ? 200 : 400, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(data));
      return;
    }
    if ((urlPath === '/api/unpromote' || urlPath.endsWith('/api/unpromote')) && req.method === 'POST') {
      const data = await handleUnpromote(req);
      res.writeHead(data.ok ? 200 : 400, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(data));
      return;
    }
    if (urlPath === '/healthz' || urlPath.endsWith('/healthz')) {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify({ ok: true, mode: 'standalone' }));
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(readHtml());
  });

  server.listen(PORT, '127.0.0.1', () => {
    console.log(`Codex Monitor standalone listening on http://127.0.0.1:${PORT}`);
  });
}

start();
