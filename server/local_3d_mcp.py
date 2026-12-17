#!/usr/bin/env python3
"""
LocalTripo3D MCP Server (zero external dependencies, pure Python stdlib).

Connects Claude Desktop, Claude Code, Codex, Cursor, Gemini CLI, or HiveMind
to local mlx-serve (Hunyuan3D-2.1 + FLUX.2/Krea-2) and pushes generated .glb
assets directly into Blender via the LocalTripo3D Blender add-on bridge.
"""

import base64
import fcntl
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
EXPORT_DIR = Path(os.environ.get("LOCAL_TRIPO_EXPORT_DIR", str(BASE_DIR / "exports")))
EXPORT_DIR.mkdir(parents=True, exist_ok=True)
LOCK_FILE = Path(os.environ.get("LOCAL_TRIPO_LOCK_FILE", "/tmp/local_tripo_3d_gpu.lock"))
MLX_URL = os.environ.get("MLX_SERVE_URL", "http://localhost:11234").rstrip("/")
BLENDER_BRIDGE_PORT = int(os.environ.get("BLENDER_BRIDGE_PORT", "9877"))


def _http_json(url, payload=None, timeout=1800):
    headers = {"Content-Type": "application/json"}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _find_model_by_capability(capability):
    try:
        data = _http_json(f"{MLX_URL}/v1/models", timeout=10)
        for m in data.get("data", []):
            if capability in m.get("capabilities", []):
                return m.get("id", "")
    except Exception:
        pass
    return ""


def _unload_model(model_id):
    if not model_id:
        return
    try:
        _http_json(f"{MLX_URL}/v1/unload-model", {"model": model_id}, timeout=30)
    except Exception:
        pass


def _push_to_blender(glb_path, name="AI_Asset", decimate_ratio=1.0):
    payload = {
        "action": "import_glb",
        "filepath": str(Path(glb_path).resolve()),
        "name": name,
        "decimate_ratio": float(decimate_ratio),
    }
    with socket.create_connection(("127.0.0.1", BLENDER_BRIDGE_PORT), timeout=5) as sock:
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        raw = sock.recv(65536).decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {"status": "sent"}


def _with_gpu_lock(fn):
    """Single-slot lock so concurrent AI calls never collide on 16 GB RAM."""
    with open(LOCK_FILE, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            return fn()
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def tool_check_status(_args):
    status = {
        "mlx_serve_url": MLX_URL,
        "mlx_serve_online": False,
        "models_3d": [],
        "models_image": [],
        "blender_bridge_online": False,
    }
    try:
        with urllib.request.urlopen(f"{MLX_URL}/health", timeout=5) as resp:
            status["mlx_serve_online"] = resp.status == 200
        models = _http_json(f"{MLX_URL}/v1/models", timeout=10).get("data", [])
        status["models_3d"] = [m["id"] for m in models if "3d" in m.get("capabilities", [])]
        status["models_image"] = [m["id"] for m in models if "image" in m.get("capabilities", [])]
    except Exception as exc:
        status["mlx_serve_error"] = str(exc)

    try:
        with socket.create_connection(("127.0.0.1", BLENDER_BRIDGE_PORT), timeout=1):
            status["blender_bridge_online"] = True
    except Exception:
        pass

    return status


def tool_generate_from_image(args):
    image_path = Path(args["image_path"]).expanduser().resolve()
    if not image_path.is_file():
        raise FileNotFoundError(f"Image not found: {image_path}")

    texture = bool(args.get("texture", True))
    octree = int(args.get("octree_resolution", 256))
    steps = int(args.get("steps", 30))
    guidance = float(args.get("guidance_scale", 5.0))
    seed = args.get("seed")
    push_blender = bool(args.get("push_to_blender", True))
    name = str(args.get("name", image_path.stem))
    decimate_ratio = float(args.get("decimate_ratio", 1.0))

    def _run():
        img_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "image": img_b64,
            "texture": texture,
            "octree_resolution": octree,
            "steps": steps,
            "guidance_scale": guidance,
        }
        if seed is not None and int(seed) >= 0:
            payload["seed"] = int(seed)

        resp = _http_json(f"{MLX_URL}/v1/3d/generations", payload, timeout=1800)
        glb_bytes = base64.b64decode(resp["data"])
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = EXPORT_DIR / f"{name}_{stamp}.glb"
        out_path.write_bytes(glb_bytes)

        result = {
            "glb_path": str(out_path),
            "bytes": len(glb_bytes),
            "texture": texture,
            "octree_resolution": octree,
        }
        if push_blender:
            try:
                result["blender_import"] = _push_to_blender(out_path, name=name, decimate_ratio=decimate_ratio)
            except Exception as exc:
                result["blender_import"] = {"status": "skipped", "reason": str(exc)}
        return result

    return _with_gpu_lock(_run)


def tool_generate_from_text(args):
    prompt = str(args["prompt"]).strip()
    if not prompt:
        raise ValueError("prompt is required")

    studio_wrap = bool(args.get("studio_wrap", True))
    full_prompt = (
        f"{prompt}, single centered 3D object, three-quarter view, clean studio lighting, solid white background, no text"
        if studio_wrap
        else prompt
    )
    name = str(args.get("name", "text3d"))
    texture = bool(args.get("texture", True))
    octree = int(args.get("octree_resolution", 256))
    steps = int(args.get("steps", 30))
    seed = args.get("seed")
    push_blender = bool(args.get("push_to_blender", True))
    decimate_ratio = float(args.get("decimate_ratio", 1.0))

    def _run():
        img_payload = {"prompt": full_prompt, "size": "1024x1024"}
        if args.get("image_model"):
            img_payload["model"] = args["image_model"]
        if seed is not None and int(seed) >= 0:
            img_payload["seed"] = int(seed)

        img_resp = _http_json(f"{MLX_URL}/v1/images/generations", img_payload, timeout=600)
        if isinstance(img_resp.get("data"), list) and img_resp["data"]:
            img_b64 = img_resp["data"][0].get("b64_json") or img_resp["data"][0].get("data")
        else:
            img_b64 = img_resp.get("data") or img_resp.get("image")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        png_path = EXPORT_DIR / f"{name}_{stamp}_concept.png"
        png_path.write_bytes(base64.b64decode(img_b64))

        # 16 GB RAM safeguard: unload image model before loading 3D model
        _unload_model(args.get("image_model") or _find_model_by_capability("image"))

        payload_3d = {
            "image": img_b64,
            "texture": texture,
            "octree_resolution": octree,
            "steps": steps,
            "guidance_scale": float(args.get("guidance_scale", 5.0)),
        }
        if seed is not None and int(seed) >= 0:
            payload_3d["seed"] = int(seed)

        resp_3d = _http_json(f"{MLX_URL}/v1/3d/generations", payload_3d, timeout=1800)
        glb_bytes = base64.b64decode(resp_3d["data"])
        glb_path = EXPORT_DIR / f"{name}_{stamp}.glb"
        glb_path.write_bytes(glb_bytes)

        result = {
            "concept_png_path": str(png_path),
            "glb_path": str(glb_path),
            "bytes": len(glb_bytes),
            "texture": texture,
        }
        if push_blender:
            try:
                result["blender_import"] = _push_to_blender(glb_path, name=name, decimate_ratio=decimate_ratio)
            except Exception as exc:
                result["blender_import"] = {"status": "skipped", "reason": str(exc)}
        return result

    return _with_gpu_lock(_run)


def tool_import_into_blender(args):
    glb_path = Path(args["glb_path"]).expanduser().resolve()
    if not glb_path.is_file():
        raise FileNotFoundError(f"GLB not found: {glb_path}")
    return _push_to_blender(
        glb_path,
        name=str(args.get("name", glb_path.stem)),
        decimate_ratio=float(args.get("decimate_ratio", 1.0)),
    )


def tool_list_assets(args):
    limit = int(args.get("limit", 20))
    files = sorted(EXPORT_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "export_dir": str(EXPORT_DIR),
        "files": [
            {"name": p.name, "path": str(p), "bytes": p.stat().st_size}
            for p in files[:limit]
            if p.is_file()
        ],
    }


TOOLS = [
    {
        "name": "check_local_3d_status",
        "description": "Check whether local mlx-serve (3D/image models) and the Blender add-on bridge are online.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "generate_3d_from_image",
        "description": "Generate a local PBR-textured 3D .glb model from an image using mlx-serve Hunyuan3D-2.1, optionally importing it straight into Blender.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Absolute path to PNG/JPG image"},
                "name": {"type": "string", "description": "Short output asset name"},
                "texture": {"type": "boolean", "default": True},
                "octree_resolution": {"type": "integer", "default": 256, "minimum": 64, "maximum": 512},
                "steps": {"type": "integer", "default": 30},
                "guidance_scale": {"type": "number", "default": 5.0},
                "seed": {"type": "integer"},
                "push_to_blender": {"type": "boolean", "default": True},
                "decimate_ratio": {"type": "number", "default": 1.0},
            },
            "required": ["image_path"],
        },
    },
    {
        "name": "generate_3d_from_text",
        "description": "Generate a local 3D .glb model from a text prompt (chains local FLUX/Krea image gen -> unloads image model for 16 GB RAM -> Hunyuan3D-2.1 -> optional Blender import).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Description of the 3D object to create"},
                "name": {"type": "string", "default": "text3d"},
                "studio_wrap": {"type": "boolean", "default": True},
                "image_model": {"type": "string"},
                "texture": {"type": "boolean", "default": True},
                "octree_resolution": {"type": "integer", "default": 256},
                "steps": {"type": "integer", "default": 30},
                "seed": {"type": "integer"},
                "push_to_blender": {"type": "boolean", "default": True},
                "decimate_ratio": {"type": "number", "default": 1.0},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "import_glb_into_blender",
        "description": "Import an existing local .glb file into the open Blender scene via the LocalTripo3D add-on bridge.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "glb_path": {"type": "string"},
                "name": {"type": "string"},
                "decimate_ratio": {"type": "number", "default": 1.0},
            },
            "required": ["glb_path"],
        },
    },
    {
        "name": "list_generated_3d_assets",
        "description": "List recently generated local .glb, .usdz, and concept .png files.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
]

HANDLERS = {
    "check_local_3d_status": tool_check_status,
    "generate_3d_from_image": tool_generate_from_image,
    "generate_3d_from_text": tool_generate_from_text,
    "import_glb_into_blender": tool_import_into_blender,
    "list_generated_3d_assets": tool_list_assets,
}


def _send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if method == "initialize":
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "local-tripo-3d", "version": "1.0.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            handler = HANDLERS.get(name)
            if not handler:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]},
                    }
                )
                continue
            try:
                out = handler(args)
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
                    }
                )
            except Exception as exc:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"isError": True, "content": [{"type": "text", "text": f"Error: {exc}"}]},
                    }
                )
        elif req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    main()
