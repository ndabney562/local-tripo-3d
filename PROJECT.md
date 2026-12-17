# LocalTripo3D

- **Type:** Zero-Disk Hybrid 3D studio & Blender 5.3.1 pipeline (Free HF ZeroGPU Spaces `.glb` import, offline WebGL turntable Studio on port 7865, Blender 5.3.1 extension on port 9877, stdio MCP server; optional external-SSD `mlx-serve` backend)
- **Status:** v1.1.0 live in `~/AI.Stuff/Apps/LocalTripo3D` (0 GB local model weights to protect internal SSD headroom)

## Milestones
- [x] Zero-Disk Hybrid Mode: 1-click TRELLIS.2 / Hunyuan3D-2.1 Spaces links + drag-and-drop `.glb` upload (`POST /api/v1/import-glb-upload`) + offline WebGL turntable viewer
- [x] Blender 5.3.1 extension (`dist/local_tripo_3d_addon.zip`) + Cleanup / QuadriFlow Retopo / 3-Point Studio Rig / `.glb`+`.usdz` export
- [x] Offline Web Studio UI (port 7865, `com.noahdabney.local-tripo-3d` LaunchAgent) + stdio MCP server + Python/Swift clients
- [x] Automated stdlib unit test suite (`tests/test_local_tripo_3d.py`) + local git repository
