#!/usr/bin/env python3
"""
LocalTripo3D HTTP Queue Bridge + Offline Web Studio (port 7865).

Supports Zero-Disk Hybrid Mode (drop any .glb from free Hugging Face Spaces,
Tripo, or Poly Pizza -> instant offline WebGL preview + 1-click Blender 5.3
import) as well as optional local mlx-serve generation (e.g. external SSD).
"""

import base64
import json
import mimetypes
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from local_3d_mcp import (
    EXPORT_DIR,
    tool_check_status,
    tool_generate_from_image,
    tool_generate_from_text,
    tool_import_into_blender,
    tool_list_assets,
)

HOST = os.environ.get("LOCAL_TRIPO_HTTP_HOST", "127.0.0.1")
PORT = int(os.environ.get("LOCAL_TRIPO_HTTP_PORT", "7865"))
STUDIO_HTML = SERVER_DIR / "studio_ui.html"
UPLOAD_DIR = EXPORT_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

_job_queue = queue.Queue()
_jobs = {}
_jobs_lock = threading.Lock()


def _worker():
    while True:
        job_id, kind, payload = _job_queue.get()
        with _jobs_lock:
            _jobs[job_id]["status"] = "running"
            _jobs[job_id]["started_at"] = time.time()
        try:
            if kind == "text":
                res = tool_generate_from_text(payload)
            else:
                res = tool_generate_from_image(payload)
            with _jobs_lock:
                _jobs[job_id]["status"] = "completed"
                _jobs[job_id]["result"] = res
                _jobs[job_id]["finished_at"] = time.time()
        except Exception as exc:
            with _jobs_lock:
                _jobs[job_id]["status"] = "failed"
                _jobs[job_id]["error"] = str(exc)
                _jobs[job_id]["finished_at"] = time.time()
        finally:
            _job_queue.task_done()


class Handler(BaseHTTPRequestHandler):
    def _send_bytes(self, code, data, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, code, data):
        self._send_bytes(code, json.dumps(data).encode("utf-8"), "application/json")

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            if STUDIO_HTML.is_file():
                self._send_bytes(200, STUDIO_HTML.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send_json(404, {"error": "studio_ui.html missing"})
        elif path == "/health":
            self._send_json(200, tool_check_status({}))
        elif path == "/api/v1/assets":
            self._send_json(200, tool_list_assets({"limit": 50}))
        elif path.startswith("/api/v1/jobs/"):
            job_id = path.split("/api/v1/jobs/", 1)[1].strip("/")
            with _jobs_lock:
                job = _jobs.get(job_id)
            if not job:
                self._send_json(404, {"error": "Job not found"})
            else:
                self._send_json(200, job)
        elif path.startswith("/exports/"):
            fname = urllib.parse.unquote(path.split("/exports/", 1)[1])
            target = (EXPORT_DIR / fname).resolve()
            if EXPORT_DIR.resolve() not in target.parents or not target.is_file():
                self._send_json(404, {"error": "Asset not found"})
                return
            ctype = "model/gltf-binary" if target.suffix.lower() == ".glb" else (
                mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            )
            self._send_bytes(200, target.read_bytes(), ctype)
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        try:
            payload = self._read_json()
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON: {exc}"})
            return

        path = urllib.parse.urlparse(self.path).path
        if path == "/api/v1/upload":
            raw_name = str(payload.get("filename", "upload.png"))
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(raw_name).name)
            b64 = payload.get("data", "")
            if not b64:
                self._send_json(400, {"error": "Missing base64 'data'"})
                return
            dst = UPLOAD_DIR / f"{int(time.time())}_{safe_name}"
            dst.write_bytes(base64.b64decode(b64))
            self._send_json(200, {"path": str(dst), "filename": dst.name})
        elif path == "/api/v1/import-glb-upload":
            raw_name = str(payload.get("filename", "imported.glb"))
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(raw_name).name)
            if not safe_name.lower().endswith(".glb"):
                safe_name += ".glb"
            b64 = payload.get("data", "")
            if not b64:
                self._send_json(400, {"error": "Missing base64 'data'"})
                return
            dst = EXPORT_DIR / f"{int(time.time())}_{safe_name}"
            dst.write_bytes(base64.b64decode(b64))
            resp = {"path": str(dst), "filename": dst.name, "bytes": dst.stat().st_size}
            if payload.get("push_to_blender", True):
                try:
                    resp["blender_import"] = tool_import_into_blender(
                        {"glb_path": str(dst), "name": dst.stem}
                    )
                except Exception as exc:
                    resp["blender_import"] = {"status": "skipped", "reason": str(exc)}
            self._send_json(200, resp)
        elif path == "/api/v1/generate":
            kind = "text" if payload.get("prompt") else "image"
            if kind == "image" and not payload.get("image_path"):
                self._send_json(400, {"error": "Provide either 'prompt' or 'image_path'"})
                return
            job_id = uuid.uuid4().hex[:12]
            with _jobs_lock:
                _jobs[job_id] = {
                    "job_id": job_id,
                    "kind": kind,
                    "status": "queued",
                    "created_at": time.time(),
                }
            _job_queue.put((job_id, kind, payload))
            self._send_json(202, {"job_id": job_id, "status": "queued"})
        elif path == "/api/v1/blender/import":
            try:
                res = tool_import_into_blender(payload)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
        else:
            self._send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        return


def main():
    threading.Thread(target=_worker, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"LocalTripo3D Studio + HTTP Bridge listening on {HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
