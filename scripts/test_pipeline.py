#!/usr/bin/env python3
"""
End-to-end smoke test for LocalTripo3D:
  --test-bridge            Generates a tiny valid .glb pyramid and pushes it live into Blender 5.3.1
  --image /path/to/img.png Runs Hunyuan3D-2.1 via the HTTP queue and imports the mesh into Blender
  --prompt "ceramic owl"   Runs FLUX -> Hunyuan3D-2.1 via the HTTP queue and imports into Blender
"""

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "clients"))

from local_3d_mcp import tool_check_status, tool_import_into_blender
from local_3d_client import LocalTripo3DClient


def write_test_pyramid_glb(out_path: Path):
    """Build a minimal valid glTF 2.0 binary (.glb) pyramid with zero dependencies."""
    # 5 vertices (base square + apex), 6 triangles
    positions = [
        -0.5, 0.0, -0.5,
         0.5, 0.0, -0.5,
         0.5, 0.0,  0.5,
        -0.5, 0.0,  0.5,
         0.0, 1.0,  0.0,
    ]
    indices = [
        0, 2, 1,  0, 3, 2,  # base
        0, 1, 4,  1, 2, 4,  2, 3, 4,  3, 0, 4,  # sides
    ]
    pos_bytes = struct.pack(f"<{len(positions)}f", *positions)
    idx_bytes = struct.pack(f"<{len(indices)}H", *indices)
    # Pad buffer chunks to 4-byte alignment
    while len(idx_bytes) % 4 != 0:
        idx_bytes += b"\x00"
    bin_blob = pos_bytes + idx_bytes

    gltf = {
        "asset": {"version": "2.0", "generator": "LocalTripo3D SmokeTest"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "LocalTripo3D_TestPyramid"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(indices) * 2, "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 5,
                "type": "VEC3",
                "min": [-0.5, 0.0, -0.5],
                "max": [0.5, 1.0, 0.5],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<III", 0x46546C67, 2, total_len)
    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + json_chunk + bin_chunk)
    return out_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-bridge", action="store_true")
    parser.add_argument("--image", type=str)
    parser.add_argument("--prompt", type=str)
    parser.add_argument("--no-texture", action="store_true")
    parser.add_argument("--octree", type=int, default=256)
    args = parser.parse_args()

    print("Status:", json.dumps(tool_check_status({}), indent=2))

    if args.test_bridge:
        glb = write_test_pyramid_glb(ROOT / "exports" / "smoke_test_pyramid.glb")
        res = tool_import_into_blender({"glb_path": str(glb), "name": "SmokeTest_Pyramid"})
        print("Blender Bridge Response:", json.dumps(res, indent=2))
        return

    client = LocalTripo3DClient()
    if args.image:
        res = client.generate(
            image_path=args.image,
            name="cli_img3d",
            texture=not args.no_texture,
            octree_resolution=args.octree,
            push_to_blender=True,
        )
        print("Result:", json.dumps(res, indent=2))
    elif args.prompt:
        res = client.generate(
            prompt=args.prompt,
            name="cli_text3d",
            texture=not args.no_texture,
            octree_resolution=args.octree,
            push_to_blender=True,
        )
        print("Result:", json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
