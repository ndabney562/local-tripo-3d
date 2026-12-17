"""Drop-in Python client for HiveMind / Local.Video.Lab to request local 3D .glb assets."""

import json
import time
import urllib.request


class LocalTripo3DClient:
    def __init__(self, host="127.0.0.1", port=7865):
        self.base_url = f"http://{host}:{port}"

    def _req(self, path, payload=None, timeout=30):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if data else "GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def health(self):
        return self._req("/health")

    def generate(
        self,
        *,
        prompt=None,
        image_path=None,
        name="hive_asset",
        texture=True,
        octree_resolution=256,
        push_to_blender=False,
        wait=True,
        poll_interval=2.0,
    ):
        payload = {
            "name": name,
            "texture": texture,
            "octree_resolution": octree_resolution,
            "push_to_blender": push_to_blender,
        }
        if prompt:
            payload["prompt"] = prompt
        elif image_path:
            payload["image_path"] = image_path
        else:
            raise ValueError("Provide prompt or image_path")

        job = self._req("/api/v1/generate", payload)
        if not wait:
            return job

        job_id = job["job_id"]
        while True:
            status = self._req(f"/api/v1/jobs/{job_id}")
            if status["status"] in ("completed", "failed"):
                return status
            time.sleep(poll_interval)
