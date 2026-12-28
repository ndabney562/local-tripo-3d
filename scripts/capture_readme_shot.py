#!/usr/bin/env python3
"""Non-destructive README screenshot capture for LocalTripo3D Studio.

Serves server/studio_ui.html and an existing .glb (default: exports/smoke_test_pyramid.glb,
or a temporary pyramid fixture generated in memory/tempdir if exports/ is empty in a clean
checkout) from a temporary read-only localhost HTTP server (ephemeral port, never mutates
exports/ or touches port 7865 / Blender), then renders a populated turntable preview PNG.
"""
from __future__ import annotations

import argparse
import contextlib
import http.server
import importlib.util
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_GLB = ROOT / "exports" / "smoke_test_pyramid.glb"
DEFAULT_OUT = ROOT / "docs" / "media" / "studio-preview.png"
STUDIO_HTML = ROOT / "server" / "studio_ui.html"
LOCAL_HOST = "127.0.0.1"


def _load_write_test_pyramid_glb() -> Callable[[Path], None]:
    helper_path = SCRIPTS_DIR / "test_pipeline.py"
    spec = importlib.util.spec_from_file_location("local_tripo_test_pipeline", helper_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load fixture generator from {helper_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, "write_test_pyramid_glb", None)
    if not callable(fn):
        raise RuntimeError(f"write_test_pyramid_glb not found in {helper_path}")
    return fn


def make_handler(glb_path: Path, glb_served: threading.Event, model_rendered: threading.Event):
    glb_bytes = glb_path.read_bytes()
    if len(glb_bytes) < 12 or glb_bytes[:4] != b"glTF":
        raise ValueError(f"Invalid GLB header in {glb_path}")
    glb_name = glb_path.name
    html_bytes = STUDIO_HTML.read_bytes()

    class ReadOnlyStudioHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", html_bytes)
            elif path == "/health":
                payload = json.dumps({
                    "blender_bridge_online": True,
                    "mlx_serve_online": False,
                    "models_3d": [],
                }).encode("utf-8")
                self._send(200, "application/json", payload)
            elif path == "/api/v1/assets":
                payload = json.dumps({
                    "files": [
                        {
                            "name": glb_name,
                            "bytes": len(glb_bytes),
                            "path": f"exports/{glb_name}",
                        }
                    ]
                }).encode("utf-8")
                self._send(200, "application/json", payload)
            elif path == f"/exports/{glb_name}":
                self._send(200, "model/gltf-binary", glb_bytes)
                glb_served.set()
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not found")

        def do_POST(self) -> None:
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path == "/_capture_rendered":
                model_rendered.set()
                self._send(204, "text/plain; charset=utf-8", b"")
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not found")

    return ReadOnlyStudioHandler


def find_browser() -> str | None:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def capture_screenshot(
    url: str,
    out_path: Path,
    width: int,
    height: int,
    glb_served: threading.Event,
    model_rendered: threading.Event,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    if not browser:
        raise RuntimeError("No Chrome/Chromium binary found for headless screenshot capture.")
    tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.tmp.png"
    try:
        if tmp_path.exists():
            tmp_path.unlink()
        cmd = [
            browser,
            "--headless=new",
            f"--window-size={width},{height}",
            "--hide-scrollbars",
            "--disable-crash-reporter",
            "--use-gl=angle",
            "--use-angle=swiftshader",
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--virtual-time-budget=2500",
            f"--screenshot={tmp_path}",
            url,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        png_ok = tmp_path.is_file() and tmp_path.stat().st_size > 1000 and tmp_path.read_bytes()[:4] == b"\x89PNG"
        if not png_ok:
            raise RuntimeError(f"Browser screenshot failed (rc={res.returncode}): {res.stderr.strip()}")
        if not glb_served.is_set():
            raise RuntimeError("Browser never fetched the GLB fixture; leaving existing screenshot untouched.")
        if not model_rendered.is_set():
            raise RuntimeError("Viewer did not confirm model render; leaving existing screenshot untouched.")
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


@contextlib.contextmanager
def resolve_glb(requested_glb: Path | None):
    if requested_glb is not None:
        yield requested_glb
        return
    if DEFAULT_GLB.is_file():
        yield DEFAULT_GLB
        return
    write_test_pyramid_glb = _load_write_test_pyramid_glb()

    with tempfile.TemporaryDirectory(prefix="local_tripo_shot_") as tmp_dir:
        tmp_glb = Path(tmp_dir) / "smoke_test_pyramid.glb"
        write_test_pyramid_glb(tmp_glb)
        yield tmp_glb


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture populated LocalTripo3D Studio turntable screenshot.")
    parser.add_argument("--glb", type=Path, default=None, help="Path to existing .glb fixture (defaults to exports/smoke_test_pyramid.glb or a temp pyramid fixture)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Destination PNG path")
    parser.add_argument("--width", type=int, default=1280, help="Viewport width")
    parser.add_argument("--height", type=int, default=820, help="Viewport height")
    args = parser.parse_args()

    if not STUDIO_HTML.is_file():
        print(f"ERROR: Studio HTML not found: {STUDIO_HTML}", file=sys.stderr)
        return 1

    with resolve_glb(args.glb) as glb_path:
        if not glb_path.is_file():
            print(f"ERROR: GLB file not found: {glb_path}", file=sys.stderr)
            return 1
        if glb_path.resolve() == args.out.resolve():
            print("ERROR: --glb and --out must not point to the same path.", file=sys.stderr)
            return 1

        glb_served = threading.Event()
        model_rendered = threading.Event()
        handler = make_handler(glb_path, glb_served, model_rendered)
        with socketserver.TCPServer((LOCAL_HOST, 0), handler) as httpd:
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                capture_url = f"http://{LOCAL_HOST}:{port}/?capture_ack=1"
                capture_screenshot(capture_url, args.out, args.width, args.height, glb_served, model_rendered)
            finally:
                httpd.shutdown()

        print(f"Captured {args.out} ({args.out.stat().st_size} bytes) using {glb_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
