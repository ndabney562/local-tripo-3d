bl_info = {
    "name": "Local Tripo 3D (MLX-Serve)",
    "author": "LocalTripo3D",
    "version": (1, 1, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > Local 3D AI",
    "description": "100% free local Text/Image/Viewport-to-3D via mlx-serve (Hunyuan3D-2.1) + Cleanup/Studio Prep + AI tool bridge",
    "category": "3D View",
}

import base64
import json
import math
import os
import queue
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import bpy
from mathutils import Vector

# ---------------------------------------------------------------------------
# Globals for async jobs and live MCP/HTTP -> Blender import bridge
# ---------------------------------------------------------------------------
_job_lock = threading.Lock()
_active_job = {
    "running": False,
    "stage": "Idle",
    "error": "",
    "result_glb": "",
    "result_png": "",
    "started_at": 0.0,
}

_bridge_queue = queue.Queue()
_bridge_server_socket = None
_bridge_thread = None
_bridge_running = False


def _default_export_dir():
    preferred = os.path.expanduser("~/AI.Stuff/Apps/LocalTripo3D/exports")
    os.makedirs(preferred, exist_ok=True)
    return preferred


def _http_json(url, payload=None, timeout=900):
    headers = {"Content-Type": "application/json"}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _find_model_by_capability(base_url, capability):
    try:
        data = _http_json(f"{base_url.rstrip('/')}/v1/models", timeout=10)
        for item in data.get("data", []):
            caps = item.get("capabilities", [])
            if capability in caps:
                return item.get("id", "")
    except Exception:
        pass
    return ""


def _unload_model_safe(base_url, model_id):
    if not model_id:
        return
    try:
        _http_json(f"{base_url.rstrip('/')}/v1/unload-model", {"model": model_id}, timeout=30)
    except Exception:
        pass


def _extract_b64_image(resp):
    if isinstance(resp, dict):
        if "data" in resp and isinstance(resp["data"], list) and resp["data"]:
            first = resp["data"][0]
            if isinstance(first, dict) and first.get("b64_json"):
                return first["b64_json"]
            if isinstance(first, dict) and first.get("data"):
                return first["data"]
        if isinstance(resp.get("data"), str):
            return resp["data"]
        if isinstance(resp.get("image"), str):
            return resp["image"]
    raise RuntimeError("Could not find base64 image in /v1/images/generations response.")


def _extract_b64_glb(resp):
    if isinstance(resp, dict) and isinstance(resp.get("data"), str):
        return resp["data"]
    raise RuntimeError("Could not find base64 GLB in /v1/3d/generations response.")


# ---------------------------------------------------------------------------
# Mesh import + post-processing helpers (always run on Blender main thread)
# ---------------------------------------------------------------------------
def _import_glb_into_scene(glb_path, name_prefix="Local3D", center_on_floor=True, decimate_ratio=1.0):
    if not os.path.isfile(glb_path):
        raise FileNotFoundError(f"GLB file not found: {glb_path}")

    col_name = "LocalTripo3D"
    col = bpy.data.collections.get(col_name)
    if col is None:
        col = bpy.data.collections.new(col_name)
        bpy.context.scene.collection.children.link(col)

    before_objs = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=glb_path)
    new_objs = [obj for obj in bpy.data.objects if obj not in before_objs]

    meshes = [obj for obj in new_objs if obj.type == "MESH"]
    for idx, obj in enumerate(new_objs):
        for old_col in list(obj.users_collection):
            old_col.objects.unlink(obj)
        col.objects.link(obj)
        if obj.type == "MESH":
            obj.name = f"{name_prefix}_{idx}" if len(meshes) > 1 else name_prefix

    if meshes and center_on_floor:
        bpy.ops.object.select_all(action="DESELECT")
        for m in meshes:
            m.select_set(True)
        bpy.context.view_layer.objects.active = meshes[0]
        bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")

        min_z = float("inf")
        avg_xy = Vector((0.0, 0.0, 0.0))
        for m in meshes:
            corners = [m.matrix_world @ Vector(c) for c in m.bound_box]
            min_z = min(min_z, min(c.z for c in corners))
            avg_xy += Vector((m.location.x, m.location.y, 0.0))
        avg_xy /= len(meshes)

        for m in meshes:
            m.location.x -= avg_xy.x
            m.location.y -= avg_xy.y
            m.location.z -= min_z

    if meshes and 0.02 <= decimate_ratio < 0.99:
        for m in meshes:
            mod = m.modifiers.new(name="Local3D_Decimate", type="DECIMATE")
            mod.ratio = decimate_ratio

    return meshes


# ---------------------------------------------------------------------------
# Background worker thread for mlx-serve generation
# ---------------------------------------------------------------------------
def _run_generation_worker(config):
    global _active_job
    base_url = config["server_url"].rstrip("/")
    export_dir = config["export_dir"]
    os.makedirs(export_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    try:
        image_b64 = ""
        saved_png = ""

        if config["mode"] == "TEXT":
            with _job_lock:
                _active_job["stage"] = "1/2 Generating concept image (FLUX/Krea)..."

            styled_prompt = config["prompt"].strip()
            if config["studio_wrap"]:
                styled_prompt = (
                    f"{styled_prompt}, single centered 3D object, three-quarter view, "
                    "clean neutral studio lighting, solid white background, no text, no watermark"
                )

            img_payload = {
                "prompt": styled_prompt,
                "size": "1024x1024",
            }
            if config["image_model"]:
                img_payload["model"] = config["image_model"]
            if config["seed"] >= 0:
                img_payload["seed"] = config["seed"]

            img_resp = _http_json(f"{base_url}/v1/images/generations", img_payload, timeout=600)
            image_b64 = _extract_b64_image(img_resp)
            saved_png = os.path.join(export_dir, f"concept_{stamp}.png")
            with open(saved_png, "wb") as f:
                f.write(base64.b64decode(image_b64))

            if config["unload_between_stages"]:
                with _job_lock:
                    _active_job["stage"] = "Freeing 16 GB RAM before 3D stage..."
                img_model_id = config["image_model"] or _find_model_by_capability(base_url, "image")
                _unload_model_safe(base_url, img_model_id)

        else:
            src_path = config["image_path"]
            if not os.path.isfile(src_path):
                raise FileNotFoundError(f"Source image not found: {src_path}")
            with open(src_path, "rb") as f:
                image_b64 = base64.b64encode(f.read()).decode("ascii")
            saved_png = src_path

        with _job_lock:
            _active_job["stage"] = (
                "Generating 3D mesh + PBR texture..." if config["texture"] else "Generating 3D mesh (shape only)..."
            )

        payload_3d = {
            "image": image_b64,
            "texture": bool(config["texture"]),
            "octree_resolution": int(config["octree_resolution"]),
            "steps": int(config["steps"]),
            "guidance_scale": float(config["guidance_scale"]),
        }
        if config["seed"] >= 0:
            payload_3d["seed"] = int(config["seed"])

        resp_3d = _http_json(f"{base_url}/v1/3d/generations", payload_3d, timeout=1800)
        glb_b64 = _extract_b64_glb(resp_3d)
        glb_path = os.path.join(export_dir, f"asset_{stamp}.glb")
        with open(glb_path, "wb") as f:
            f.write(base64.b64decode(glb_b64))

        with _job_lock:
            _active_job["result_glb"] = glb_path
            _active_job["result_png"] = saved_png
            _active_job["stage"] = "Importing into Blender..."
            _active_job["running"] = False

    except urllib.error.URLError as exc:
        with _job_lock:
            _active_job["error"] = f"Cannot reach mlx-serve at {base_url}: {exc.reason}"
            _active_job["stage"] = "Error"
            _active_job["running"] = False
    except Exception as exc:
        with _job_lock:
            _active_job["error"] = str(exc)
            _active_job["stage"] = "Error"
            _active_job["running"] = False


# ---------------------------------------------------------------------------
# Live localhost TCP bridge (port 9877) so Claude/HiveMind/WebUI can push GLBs
# ---------------------------------------------------------------------------
def _bridge_listener_loop(port):
    global _bridge_server_socket, _bridge_running
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", port))
        srv.listen(4)
        srv.settimeout(1.0)
        _bridge_server_socket = srv
    except Exception:
        _bridge_running = False
        return

    while _bridge_running:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break

        with conn:
            conn.settimeout(5.0)
            chunks = []
            while True:
                try:
                    data = conn.recv(65536)
                except socket.timeout:
                    break
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            try:
                cmd = json.loads(raw)
                _bridge_queue.put(cmd)
                conn.sendall(json.dumps({"status": "queued", "action": cmd.get("action")}).encode("utf-8"))
            except Exception as exc:
                conn.sendall(json.dumps({"status": "error", "error": str(exc)}).encode("utf-8"))

    try:
        srv.close()
    except Exception:
        pass


def _process_bridge_queue():
    while not _bridge_queue.empty():
        try:
            cmd = _bridge_queue.get_nowait()
        except queue.Empty:
            break

        action = cmd.get("action")
        if action == "import_glb":
            glb_path = cmd.get("filepath", "")
            name = cmd.get("name", "AI_Asset")
            decimate = float(cmd.get("decimate_ratio", 1.0))
            try:
                _import_glb_into_scene(glb_path, name_prefix=name, center_on_floor=True, decimate_ratio=decimate)
            except Exception as exc:
                print(f"[LocalTripo3D Bridge] Import failed: {exc}")

    return 0.5 if _bridge_running else None


def _start_bridge(port=9877):
    global _bridge_thread, _bridge_running
    if _bridge_running:
        return
    _bridge_running = True
    _bridge_thread = threading.Thread(target=_bridge_listener_loop, args=(port,), daemon=True)
    _bridge_thread.start()
    if not bpy.app.timers.is_registered(_process_bridge_queue):
        bpy.app.timers.register(_process_bridge_queue, first_interval=0.5)


def _stop_bridge():
    global _bridge_running, _bridge_server_socket
    _bridge_running = False
    if _bridge_server_socket is not None:
        try:
            _bridge_server_socket.close()
        except Exception:
            pass
        _bridge_server_socket = None


# ---------------------------------------------------------------------------
# Scene properties
# ---------------------------------------------------------------------------
class LocalTripo3DProperties(bpy.types.PropertyGroup):
    server_url: bpy.props.StringProperty(
        name="Server URL",
        default="http://localhost:11234",
        description="mlx-serve base URL (default http://localhost:11234)",
    )
    export_dir: bpy.props.StringProperty(
        name="Export Dir",
        subtype="DIR_PATH",
        default=_default_export_dir(),
        description="Directory where generated PNGs, GLBs, and USDZs are saved",
    )
    mode: bpy.props.EnumProperty(
        name="Mode",
        items=[
            ("IMAGE", "Image -> 3D", "Generate 3D mesh from a local image file"),
            ("TEXT", "Text -> 3D", "Generate concept image via local FLUX/Krea, then lift to 3D"),
            ("VIEWPORT", "Viewport -> 3D", "Render current camera view and convert to 3D"),
        ],
        default="IMAGE",
    )
    image_path: bpy.props.StringProperty(
        name="Image",
        subtype="FILE_PATH",
        default="",
        description="Source PNG/JPG image (transparent cutout or clear single object)",
    )
    prompt: bpy.props.StringProperty(
        name="Prompt",
        default="stylized low-poly ceramic owl figurine",
        description="Object prompt for Text -> 3D",
    )
    studio_wrap: bpy.props.BoolProperty(
        name="Auto Studio Prompt",
        default=True,
        description="Append clean 3/4 view white-background framing for better 3D geometry",
    )
    image_model: bpy.props.StringProperty(
        name="Image Model",
        default="",
        description="Optional mlx-serve image model ID (blank = server default)",
    )
    texture: bpy.props.BoolProperty(
        name="PBR Texture (Paint)",
        default=True,
        description="Run multiview PBR paint stage (albedo + metallic/roughness 2K atlas)",
    )
    octree_resolution: bpy.props.IntProperty(
        name="Octree Res",
        default=256,
        min=64,
        max=512,
        description="Mesh resolution (128=draft, 256=balanced for 16GB, 384-512=high detail)",
    )
    steps: bpy.props.IntProperty(
        name="Steps",
        default=30,
        min=5,
        max=60,
        description="Diffusion steps (default 30)",
    )
    guidance_scale: bpy.props.FloatProperty(
        name="Guidance",
        default=5.0,
        min=0.0,
        max=20.0,
    )
    seed: bpy.props.IntProperty(
        name="Seed",
        default=-1,
        min=-1,
        max=2147483647,
        description="-1 for random seed",
    )
    unload_between_stages: bpy.props.BoolProperty(
        name="16 GB RAM Guard",
        default=True,
        description="Unload image model before 3D generation to avoid macOS swap",
    )
    center_on_floor: bpy.props.BoolProperty(
        name="Center & Drop to Z=0",
        default=True,
    )
    decimate_ratio: bpy.props.FloatProperty(
        name="Decimate Ratio",
        default=1.0,
        min=0.05,
        max=1.0,
        description="1.0 = original mesh, 0.25 = quarter faces (non-destructive modifier)",
    )
    remesh_faces: bpy.props.IntProperty(
        name="QuadriFlow Faces",
        default=8000,
        min=500,
        max=100000,
        description="Target quad face count for 1-click QuadriFlow retopology",
    )
    bridge_port: bpy.props.IntProperty(
        name="AI Bridge Port",
        default=9877,
        min=1024,
        max=65535,
    )
    status_text: bpy.props.StringProperty(
        name="Status",
        default="Ready",
    )


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------
class LOCALTRIPO_OT_CheckHealth(bpy.types.Operator):
    bl_idname = "local_tripo.check_health"
    bl_label = "Check mlx-serve"

    def execute(self, context):
        props = context.scene.local_tripo
        url = props.server_url.rstrip("/")
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=5) as resp:
                if resp.status == 200:
                    models = _http_json(f"{url}/v1/models", timeout=5).get("data", [])
                    has_3d = any("3d" in m.get("capabilities", []) for m in models)
                    has_img = any("image" in m.get("capabilities", []) for m in models)
                    props.status_text = f"Online | 3D: {'Yes' if has_3d else 'No'} | Img: {'Yes' if has_img else 'No'}"
                    self.report({"INFO"}, props.status_text)
                    return {"FINISHED"}
        except Exception as exc:
            props.status_text = f"Offline ({exc})"
            self.report({"WARNING"}, f"mlx-serve not reachable at {url}. Start it with: mlx-serve serve")
        return {"FINISHED"}


class LOCALTRIPO_OT_Generate(bpy.types.Operator):
    bl_idname = "local_tripo.generate"
    bl_label = "Generate 3D Model"

    _timer = None

    def execute(self, context):
        props = context.scene.local_tripo
        with _job_lock:
            if _active_job["running"]:
                self.report({"WARNING"}, "A 3D generation job is already running.")
                return {"CANCELLED"}

        image_path = bpy.path.abspath(props.image_path) if props.image_path else ""
        if props.mode == "VIEWPORT":
            tmp_png = os.path.join(tempfile.gettempdir(), f"blender_vp_{int(time.time())}.png")
            scene = context.scene
            prev_path = scene.render.filepath
            prev_fmt = scene.render.image_settings.file_format
            try:
                scene.render.filepath = tmp_png
                scene.render.image_settings.file_format = "PNG"
                bpy.ops.render.opengl(write_still=True)
            finally:
                scene.render.filepath = prev_path
                scene.render.image_settings.file_format = prev_fmt
            image_path = tmp_png

        if props.mode in ("IMAGE", "VIEWPORT") and not os.path.isfile(image_path):
            self.report({"ERROR"}, "Select a valid image file first.")
            return {"CANCELLED"}

        if props.mode == "TEXT" and not props.prompt.strip():
            self.report({"ERROR"}, "Enter a text prompt first.")
            return {"CANCELLED"}

        config = {
            "server_url": props.server_url,
            "export_dir": bpy.path.abspath(props.export_dir) or _default_export_dir(),
            "mode": props.mode,
            "image_path": image_path,
            "prompt": props.prompt,
            "studio_wrap": props.studio_wrap,
            "image_model": props.image_model.strip(),
            "texture": props.texture,
            "octree_resolution": props.octree_resolution,
            "steps": props.steps,
            "guidance_scale": props.guidance_scale,
            "seed": props.seed,
            "unload_between_stages": props.unload_between_stages,
        }

        with _job_lock:
            _active_job.update(
                {
                    "running": True,
                    "stage": "Starting local generation...",
                    "error": "",
                    "result_glb": "",
                    "result_png": "",
                    "started_at": time.time(),
                }
            )

        threading.Thread(target=_run_generation_worker, args=(config,), daemon=True).start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.5, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type != "TIMER":
            return {"PASS_THROUGH"}

        props = context.scene.local_tripo
        with _job_lock:
            running = _active_job["running"]
            stage = _active_job["stage"]
            error = _active_job["error"]
            glb = _active_job["result_glb"]
            elapsed = int(time.time() - _active_job["started_at"])

        props.status_text = f"{stage} ({elapsed}s)" if running else stage
        for area in context.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()

        if running:
            return {"PASS_THROUGH"}

        context.window_manager.event_timer_remove(self._timer)

        if error:
            props.status_text = f"Error: {error[:60]}"
            self.report({"ERROR"}, error)
            return {"CANCELLED"}

        if glb:
            try:
                _import_glb_into_scene(
                    glb,
                    name_prefix="Local3D",
                    center_on_floor=props.center_on_floor,
                    decimate_ratio=props.decimate_ratio,
                )
                props.status_text = f"Done ({elapsed}s) -> {os.path.basename(glb)}"
                self.report({"INFO"}, f"Imported {glb}")
            except Exception as exc:
                props.status_text = f"Import error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}

        return {"FINISHED"}


class LOCALTRIPO_OT_PrepMesh(bpy.types.Operator):
    bl_idname = "local_tripo.prep_mesh"
    bl_label = "Clean, Smooth & Floor"
    bl_description = "Apply scale/rotation, shade smooth, center origin, and drop selected meshes to Z=0"

    def execute(self, context):
        selected = [o for o in context.selected_objects if o.type == "MESH"]
        if not selected:
            self.report({"WARNING"}, "Select a mesh first.")
            return {"CANCELLED"}

        bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
        bpy.ops.object.shade_smooth()
        bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")

        min_z = float("inf")
        avg_xy = Vector((0.0, 0.0, 0.0))
        for m in selected:
            corners = [m.matrix_world @ Vector(c) for c in m.bound_box]
            min_z = min(min_z, min(c.z for c in corners))
            avg_xy += Vector((m.location.x, m.location.y, 0.0))
        avg_xy /= len(selected)

        for m in selected:
            m.location.x -= avg_xy.x
            m.location.y -= avg_xy.y
            m.location.z -= min_z

        context.scene.local_tripo.status_text = f"Cleaned {len(selected)} mesh(es)"
        return {"FINISHED"}


class LOCALTRIPO_OT_QuadriFlowRemesh(bpy.types.Operator):
    bl_idname = "local_tripo.quadriflow_remesh"
    bl_label = "QuadriFlow Retopo"
    bl_description = "Remesh active object into clean animation-friendly quads (Note: clears UVs; re-bake or shade after)"

    def execute(self, context):
        obj = context.active_object
        if not obj or obj.type != "MESH":
            self.report({"WARNING"}, "Select an active mesh first.")
            return {"CANCELLED"}
        faces = context.scene.local_tripo.remesh_faces
        try:
            bpy.ops.object.quadriflow_remesh(
                use_mesh_symmetry=False,
                use_preserve_sharp=True,
                use_preserve_boundary=True,
                target_faces=faces,
            )
            context.scene.local_tripo.status_text = f"QuadriFlow -> ~{faces} quads"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, f"QuadriFlow failed: {exc}")
            return {"CANCELLED"}


class LOCALTRIPO_OT_AddStudioRig(bpy.types.Operator):
    bl_idname = "local_tripo.add_studio_rig"
    bl_label = "Add 3-Point Studio Rig"
    bl_description = "Create a clean 3-point area lighting rig + framing camera in a LocalTripo3D_Studio collection"

    def execute(self, context):
        col_name = "LocalTripo3D_Studio"
        col = bpy.data.collections.get(col_name)
        if col is None:
            col = bpy.data.collections.new(col_name)
            context.scene.collection.children.link(col)

        for obj in list(col.objects):
            bpy.data.objects.remove(obj, do_unlink=True)

        lights = [
            ("Studio_Key", (3.2, -3.0, 3.6), 280.0, 2.5, (1.0, 0.96, 0.92)),
            ("Studio_Fill", (-3.5, -2.2, 2.2), 110.0, 3.5, (0.88, 0.94, 1.0)),
            ("Studio_Rim", (0.0, 3.6, 3.0), 180.0, 2.0, (0.95, 0.97, 1.0)),
        ]
        target = Vector((0.0, 0.0, 0.75))
        for name, loc, energy, size, color in lights:
            ldata = bpy.data.lights.new(name=name, type="AREA")
            ldata.energy = energy
            ldata.size = size
            ldata.color = color
            lobj = bpy.data.objects.new(name=name, object_data=ldata)
            lobj.location = loc
            direction = target - lobj.location
            lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
            col.objects.link(lobj)

        cdata = bpy.data.cameras.new(name="Studio_Cam")
        cdata.lens = 50.0
        cobj = bpy.data.objects.new(name="Studio_Cam", object_data=cdata)
        cobj.location = (0.0, -3.2, 1.35)
        cobj.rotation_euler = (target - cobj.location).to_track_quat("-Z", "Y").to_euler()
        col.objects.link(cobj)
        context.scene.camera = cobj

        context.scene.local_tripo.status_text = "Added 3-point studio rig"
        return {"FINISHED"}


class LOCALTRIPO_OT_ExportBundle(bpy.types.Operator):
    bl_idname = "local_tripo.export_bundle"
    bl_label = "Export Selected (.glb + .usdz)"

    def execute(self, context):
        props = context.scene.local_tripo
        selected = [o for o in context.selected_objects if o.type == "MESH"]
        if not selected:
            self.report({"WARNING"}, "Select at least one mesh object to export.")
            return {"CANCELLED"}

        export_dir = bpy.path.abspath(props.export_dir) or _default_export_dir()
        os.makedirs(export_dir, exist_ok=True)
        base_name = f"{selected[0].name}_{datetime.now().strftime('%H%M%S')}"
        glb_out = os.path.join(export_dir, f"{base_name}.glb")
        usdz_out = os.path.join(export_dir, f"{base_name}.usdz")

        bpy.ops.export_scene.gltf(filepath=glb_out, use_selection=True, export_format="GLB")
        if hasattr(bpy.ops.wm, "usd_export"):
            bpy.ops.wm.usd_export(filepath=usdz_out, selected_objects_only=True)
            props.status_text = f"Exported GLB + USDZ ({base_name})"
        else:
            props.status_text = f"Exported GLB ({base_name})"

        self.report({"INFO"}, props.status_text)
        return {"FINISHED"}


class LOCALTRIPO_OT_ToggleBridge(bpy.types.Operator):
    bl_idname = "local_tripo.toggle_bridge"
    bl_label = "Toggle AI Tool Bridge"

    def execute(self, context):
        props = context.scene.local_tripo
        if _bridge_running:
            _stop_bridge()
            props.status_text = "AI Bridge stopped"
        else:
            _start_bridge(props.bridge_port)
            props.status_text = f"AI Bridge listening on port {props.bridge_port}"
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Sidebar Panel (View3D -> N -> Local 3D AI)
# ---------------------------------------------------------------------------
class LOCALTRIPO_PT_MainPanel(bpy.types.Panel):
    bl_label = "Local Tripo 3D (MLX)"
    bl_idname = "LOCALTRIPO_PT_main_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Local 3D AI"

    def draw(self, context):
        layout = self.layout
        props = context.scene.local_tripo

        box = layout.box()
        box.prop(props, "server_url")
        row = box.row(align=True)
        row.operator("local_tripo.check_health", icon="FILE_REFRESH")
        row.operator(
            "local_tripo.toggle_bridge",
            text="Stop Bridge" if _bridge_running else "Start AI Bridge",
            icon="LINKED" if _bridge_running else "UNLINKED",
        )
        box.label(text=props.status_text, icon="INFO")

        layout.separator()
        layout.prop(props, "mode", expand=True)

        if props.mode == "IMAGE":
            layout.prop(props, "image_path")
        elif props.mode == "TEXT":
            layout.prop(props, "prompt")
            layout.prop(props, "studio_wrap")
            layout.prop(props, "image_model")
            layout.prop(props, "unload_between_stages")
        else:
            layout.label(text="Renders active viewport -> 3D mesh", icon="RENDER_STILL")

        col = layout.box()
        col.label(text="Hunyuan3D-2.1 Settings", icon="MOD_REMESH")
        col.prop(props, "texture")
        col.prop(props, "octree_resolution")
        col.prop(props, "steps")
        col.prop(props, "guidance_scale")
        col.prop(props, "seed")

        run_row = layout.row()
        run_row.scale_y = 1.5
        run_row.operator("local_tripo.generate", icon="MESH_ICOSPHERE")

        prep = layout.box()
        prep.label(text="Cleanup & Studio Prep", icon="TOOL_SETTINGS")
        row_p = prep.row(align=True)
        row_p.operator("local_tripo.prep_mesh", icon="MOD_SMOOTH")
        row_p.operator("local_tripo.add_studio_rig", icon="LIGHT_AREA")
        prep.prop(props, "remesh_faces")
        prep.operator("local_tripo.quadriflow_remesh", icon="MOD_REMESH")

        post = layout.box()
        post.label(text="Import & Export", icon="EXPORT")
        post.prop(props, "center_on_floor")
        post.prop(props, "decimate_ratio")
        post.prop(props, "export_dir")
        post.operator("local_tripo.export_bundle", icon="FILE_3D")


CLASSES = (
    LocalTripo3DProperties,
    LOCALTRIPO_OT_CheckHealth,
    LOCALTRIPO_OT_Generate,
    LOCALTRIPO_OT_PrepMesh,
    LOCALTRIPO_OT_QuadriFlowRemesh,
    LOCALTRIPO_OT_AddStudioRig,
    LOCALTRIPO_OT_ExportBundle,
    LOCALTRIPO_OT_ToggleBridge,
    LOCALTRIPO_PT_MainPanel,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.local_tripo = bpy.props.PointerProperty(type=LocalTripo3DProperties)
    _start_bridge(9877)


def unregister():
    _stop_bridge()
    del bpy.types.Scene.local_tripo
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
