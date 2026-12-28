# LocalTripo3D v1.1.0 (Zero-Disk Hybrid 3D Studio + Blender 5.3 Add-on + MCP/HTTP Bridge)

<h1>LocalTripo3D</h1>

100% free 3D asset workflow for Apple Silicon Macs (16 GB RAM, 0 GB local model storage required).

## In plain English

Turns a picture or a sentence into a 3D model you can use in games or Blender, using free services and your own Mac.

![LocalTripo3D Studio offline WebGL turntable preview showing smoke_test_pyramid.glb](docs/media/studio-preview.png)

## Zero-Disk Hybrid Workflow (Default)
1. Generate a `.glb` for free on Hugging Face ZeroGPU:
   - [microsoft/TRELLIS.2](https://huggingface.co/spaces/microsoft/TRELLIS.2) (MIT license)
   - [tencent/Hunyuan3D-2.1](https://huggingface.co/spaces/tencent/Hunyuan3D-2.1) (Tencent Community License)
2. Drag the downloaded `.glb` onto **LocalTripo3D Studio** (`http://localhost:7865`).
   - Saves to `exports/`, previews immediately in the offline WebGL turntable, and pushes directly into open **Blender 5.3.1** over port `9877`.
3. Finish inside Blender's **`N` → Local 3D AI** panel:
   - **Clean, Smooth & Floor** (apply scale/rotation, shade smooth, center origin, drop to `Z = 0`)
   - **QuadriFlow Retopo** (configurable target quad count)
   - **Add 3-Point Studio Rig** (key/fill/rim area lights + 50 mm camera)
   - **Export Selected (`.glb` + `.usdz`)** (ready for `HiveWorld` / RealityKit / Three.js)

## Optional 100% Offline Mode (External SSD)
To run local `mlx-serve` inference without using internal SSD headroom, point `mlx-serve` at an external drive:
```bash
mlx-serve serve --model-dir /Volumes/<YourDrive>/mlx-models
```
Then use the **Image → 3D** or **Text → 3D** tabs in `localhost:7865` or Blender's `Local 3D AI` sidebar.

## Components
- `blender_addon/local_tripo_3d.py` & `dist/local_tripo_3d_addon.zip` — Blender 4.2+/5.3 extension (`__init__.py` + `blender_manifest.toml`).
- `server/http_bridge.py` & `server/studio_ui.html` — Offline Web Studio + async single-worker HTTP bridge on port `7865` (`com.noahdabney.local-tripo-3d` LaunchAgent).
- `server/local_3d_mcp.py` — Zero-dependency stdio MCP server for Claude Desktop, Claude Code, Codex, Cursor, and Gemini CLI.
- `clients/local_3d_client.py` & `clients/LocalTripo3DClient.swift` — Drop-in Python and Swift 6 clients for `HiveMind`, `HiveWorld`, and `Local.Video.Lab`.
- `scripts/capture_readme_shot.py` — Non-destructive read-only helper that serves `server/studio_ui.html` with an existing `.glb` (`exports/smoke_test_pyramid.glb`) on an ephemeral localhost port to regenerate `docs/media/studio-preview.png`.
- `tests/test_local_tripo_3d.py` — Pure-stdlib unit test suite (`python3 -m unittest discover -s tests -v`).
