#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_BIN="${HOME}/.local/bin"
GEMINI_CFG="${HOME}/.gemini/config"
SIDECAR_DIR="${GEMINI_CFG}/sidecars/codex-monitor"
SKILL_DIR="${GEMINI_CFG}/skills/codex-bridge-orchestrator"
MCP_SERVER_NAME="${CODEX_MCP_SERVER_NAME:-codex-bridge}"

echo "==> Installing agy-codex-bridge from ${REPO_DIR}"

mkdir -p "${LOCAL_BIN}" "${SIDECAR_DIR}" "${SKILL_DIR}"

# 1. Install MCP server, history reader, and promote CLI
install -m 755 "${REPO_DIR}/mcp/codex-mcp-server.py" "${LOCAL_BIN}/codex-mcp-server.py"
install -m 755 "${REPO_DIR}/mcp/codex_history_reader.py" "${LOCAL_BIN}/codex_history_reader.py"
install -m 755 "${REPO_DIR}/mcp/codex-promote-to-ide.py" "${LOCAL_BIN}/codex-promote-to-ide.py"
echo "  [OK] Installed MCP scripts to ${LOCAL_BIN}"

# 2. Install Antigravity Sidecar
cp "${REPO_DIR}/sidecars/codex-monitor/sidecar.json" "${SIDECAR_DIR}/sidecar.json"
cp "${REPO_DIR}/sidecars/codex-monitor/package.json" "${SIDECAR_DIR}/package.json"
cp "${REPO_DIR}/sidecars/codex-monitor/server.mjs" "${SIDECAR_DIR}/server.mjs"
cp "${REPO_DIR}/sidecars/codex-monitor/index.html" "${SIDECAR_DIR}/index.html"
install -m 755 "${REPO_DIR}/sidecars/codex-monitor/standalone.py" "${SIDECAR_DIR}/standalone.py"
echo "  [OK] Installed Sidecar to ${SIDECAR_DIR}"

# 3. Install Antigravity Skill
cp "${REPO_DIR}/skill/SKILL.md" "${SKILL_DIR}/SKILL.md"
echo "  [OK] Installed Skill to ${SKILL_DIR}"

# 4. Merge MCP config (~/.gemini/config/mcp_config.json) with backup
python3 - "${GEMINI_CFG}/mcp_config.json" "${MCP_SERVER_NAME}" "${LOCAL_BIN}/codex-mcp-server.py" <<'PY'
import json, os, shutil, sys

cfg_path, server_name, script_path = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
data = {}
if os.path.exists(cfg_path):
    shutil.copy2(cfg_path, cfg_path + ".bak")
    with open(cfg_path, "r", encoding="utf-8") as f:
        data = json.load(f)

servers = data.setdefault("mcpServers", {})
servers[server_name] = {
    "command": shutil.which("python3") or "/usr/bin/python3",
    "args": [script_path],
}

with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
    f.write("\n")
print(f"  [OK] Registered MCP server '{server_name}' in {cfg_path}")
PY

# 5. Enable sidecar in ~/.gemini/config/config.json (with backup)
if [[ "${1:-}" != "--skip-config-json" ]]; then
python3 - "${GEMINI_CFG}/config.json" <<'PY'
import json, os, shutil, sys

cfg_path = sys.argv[1]
os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
data = {}
if os.path.exists(cfg_path):
    shutil.copy2(cfg_path, cfg_path + ".bak")
    with open(cfg_path, "r", encoding="utf-8") as f:
        data = json.load(f)

data.setdefault("sidecars", {})["codex-monitor"] = {"enabled": True}

with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
    f.write("\n")
print(f"  [OK] Enabled sidecar 'codex-monitor' in {cfg_path}")
PY
fi

# 6. Environment checks
echo ""
echo "==> Environment Check:"
for bin in python3 node codex zstd; do
    if command -v "${bin}" >/dev/null 2>&1; then
        echo "  [OK] ${bin}: $(command -v "${bin}")"
    else
        echo "  [WARN] ${bin} not found in PATH"
    fi
done

echo ""
echo "Done! Next steps:"
echo "  1. Restart Antigravity MCP server (Customizations -> MCP Servers -> Restart) or reconnect SSH Server."
echo "  2. Open the '+' menu in Antigravity's right Aux Pane and select 'Codex 对话'."
echo "  3. Optional standalone preview: python3 ${SIDECAR_DIR}/standalone.py --port 18766"
