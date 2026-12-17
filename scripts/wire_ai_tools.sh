#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLAUDE_CFG="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
PLIST_SRC="$APP_DIR/launchd/com.noahdabney.local-tripo-3d.plist"
PLIST_DST="$HOME/Library/LaunchAgents/com.noahdabney.local-tripo-3d.plist"

echo "==> 1. Starting LocalTripo3D HTTP Queue Bridge (LaunchAgent on port 7865)..."
mkdir -p "$HOME/Library/LaunchAgents"
cp "$PLIST_SRC" "$PLIST_DST"
launchctl unload "$PLIST_DST" 2>/dev/null || true
launchctl load "$PLIST_DST"
echo "    Loaded com.noahdabney.local-tripo-3d"

echo "==> 2. Wiring Claude Desktop MCP config..."
mkdir -p "$(dirname "$CLAUDE_CFG")"
if [ -f "$CLAUDE_CFG" ]; then
  cp "$CLAUDE_CFG" "${CLAUDE_CFG}.bak.$(date +%Y%m%d_%H%M%S)"
fi

python3 - "$CLAUDE_CFG" "$APP_DIR/server/local_3d_mcp.py" << 'PYEOF'
import json, shutil, sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
mcp_script = sys.argv[2]

data = {}
if cfg_path.exists():
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        data = {}

servers = data.setdefault("mcpServers", {})
servers["local-tripo-3d"] = {
    "command": "python3",
    "args": [mcp_script],
}
if shutil.which("uvx"):
    servers.setdefault("blender", {
        "command": "uvx",
        "args": ["mcp-for-blender"],
    })

cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"    Updated {cfg_path}")
PYEOF

if command -v claude >/dev/null 2>&1; then
  echo "==> 3. Wiring Claude Code MCP..."
  claude mcp remove local-tripo-3d 2>/dev/null || true
  claude mcp add local-tripo-3d -- python3 "$APP_DIR/server/local_3d_mcp.py" || true
fi

echo "==> 4. Installing Blender add-on directly into Blender 5.3 extensions (if Blender config exists)..."
BLENDER_EXT_DIR="$HOME/Library/Application Support/Blender/5.3/extensions/user_default/local_tripo_3d"
if [ -d "$HOME/Library/Application Support/Blender/5.3" ]; then
  mkdir -p "$BLENDER_EXT_DIR"
  cp "$APP_DIR/blender_addon/pkg/__init__.py" "$BLENDER_EXT_DIR/__init__.py"
  cp "$APP_DIR/blender_addon/pkg/blender_manifest.toml" "$BLENDER_EXT_DIR/blender_manifest.toml"
  echo "    Installed add-on files to $BLENDER_EXT_DIR"
  echo "    Open Blender 5.3 -> Edit -> Preferences -> Add-ons -> enable 'Local Tripo 3D (MLX-Serve)'."
else
  echo "    Open Blender 5.3 once, then drag $APP_DIR/dist/local_tripo_3d_addon.zip onto the Blender window."
fi

echo ""
echo "==> Done! Restart Claude Desktop (if open) to activate 'local-tripo-3d'."
