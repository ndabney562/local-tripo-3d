#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="$APP_DIR/dist"
PKG_DIR="$APP_DIR/blender_addon/pkg"
mkdir -p "$DIST_DIR" "$APP_DIR/exports" "$PKG_DIR"

echo "==> 1. Packaging Blender 4.2+/5.x Extension Add-on zip..."
cp "$APP_DIR/blender_addon/local_tripo_3d.py" "$PKG_DIR/__init__.py"
ZIP_PATH="$DIST_DIR/local_tripo_3d_addon.zip"
rm -f "$ZIP_PATH"
(cd "$PKG_DIR" && zip -q "$ZIP_PATH" __init__.py blender_manifest.toml)
echo "    Created: $ZIP_PATH"

echo "==> 2. Checking Homebrew / mlx-serve / Blender / uv..."
if ! command -v brew >/dev/null 2>&1; then
  echo "    Homebrew not found. Install it from https://brew.sh or download:"
  echo "      - MLX-Serve app: https://mlxserve.com/ (free, MIT)"
  echo "      - Blender:       https://www.blender.org/download/ (free, GPL)"
else
  echo "    Installing mlx-serve (free, MIT)..."
  brew tap ddalcu/mlx-serve https://github.com/ddalcu/mlx-serve
  brew trust ddalcu/mlx-serve
  brew install --cask mlx-serve || true
  brew install mlx-serve || true

  if [ ! -d "/Applications/Blender.app" ]; then
    echo "    Installing Blender..."
    brew install --cask blender
  else
    echo "    Blender already installed."
  fi

  if ! command -v uv >/dev/null 2>&1; then
    echo "    Installing uv (for optional free mcp-for-blender)..."
    brew install uv
  fi
fi

chmod +x "$APP_DIR/server/local_3d_mcp.py" "$APP_DIR/server/http_bridge.py"

cat <<EOF

==> Setup next steps (all 100% free):
1. Open MLX-Serve (/Applications/MLX-Serve.app) -> 3D tab -> click to download Hunyuan3D-2.1 (and optionally FLUX.2-klein or Krea-2 for Text->3D).
   Or run the CLI server:  mlx-serve serve
2. Reveal the add-on zip and drag it onto Blender 5.3.1:
   open -R "$ZIP_PATH"
   Then press N in the 3D Viewport -> "Local 3D AI" -> "Check mlx-serve".
3. Add LocalTripo3D to Claude Desktop (claude_desktop_config.json):
   {
     "mcpServers": {
       "local-tripo-3d": {
         "command": "python3",
         "args": ["$APP_DIR/server/local_3d_mcp.py"]
       },
       "blender": {
         "command": "uvx",
         "args": ["mcp-for-blender"]
       }
     }
   }
4. Optional: install the background HTTP queue daemon for HiveMind / HiveWorld:
   cp "$APP_DIR/launchd/com.noahdabney.local-tripo-3d.plist" ~/Library/LaunchAgents/
   launchctl load ~/Library/LaunchAgents/com.noahdabney.local-tripo-3d.plist
EOF
