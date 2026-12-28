import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "server"))

from test_pipeline import write_test_pyramid_glb
import local_3d_mcp


class TestLocalTripo3D(unittest.TestCase):
    def test_glb_generator_writes_valid_gltf2_header(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pyramid.glb"
            write_test_pyramid_glb(out)
            data = out.read_bytes()
            self.assertEqual(data[:4], b"glTF")
            self.assertGreater(len(data), 100)

    def test_mcp_stdio_initialize_and_tools_list(self):
        payload = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
            + json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_generated_3d_assets", "arguments": {"limit": 5}},
            }) + "\n"
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "server" / "local_3d_mcp.py")],
            input=payload,
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
        )
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "local-tripo-3d")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("import_glb_into_blender", tool_names)
        self.assertIn("generate_3d_from_image", tool_names)
        self.assertNotIn("isError", lines[2]["result"])

    def test_studio_html_has_zero_disk_drop_and_spaces_links(self):
        html = (ROOT / "server" / "studio_ui.html").read_text(encoding="utf-8")
        self.assertIn("Zero-Disk Hybrid Mode", html)
        self.assertIn("/api/v1/import-glb-upload", html)
        self.assertIn("microsoft/TRELLIS.2", html)
        self.assertIn("tencent/Hunyuan3D-2.1", html)

    def test_extension_zip_contains_manifest_and_init(self):
        import zipfile
        zip_path = ROOT / "dist" / "local_tripo_3d_addon.zip"
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
        self.assertEqual(names, {"__init__.py", "blender_manifest.toml"})

    def test_http_bridge_loads_under_isolated_python(self):
        bridge_path = ROOT / "server" / "http_bridge.py"
        code = (
            "import importlib.util, sys; "
            f"spec = importlib.util.spec_from_file_location('http_bridge_iso_test', {str(bridge_path)!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "assert hasattr(mod, 'Handler')"
        )
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "LOCAL_TRIPO_EXPORT_DIR": td}
            proc = subprocess.run(
                [sys.executable, "-I", "-c", code],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_studio_ui_renders_asset_names_with_text_content(self):
        html = (ROOT / "server" / "studio_ui.html").read_text(encoding="utf-8")
        self.assertNotIn("${f.name}", html)
        self.assertIn("textContent = f.name", html)

    def test_capture_readme_shot_has_no_type_ignore(self):
        src = (ROOT / "scripts" / "capture_readme_shot.py").read_text(encoding="utf-8")
        self.assertNotIn("type: ignore", src)

    def test_capture_readme_shot_requires_render_ack_before_replacing_output(self):
        import importlib.util
        import threading

        script_path = ROOT / "scripts" / "capture_readme_shot.py"
        spec = importlib.util.spec_from_file_location("capture_readme_shot_test", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_browser = td_path / "fake_chrome.py"
            fake_browser.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "from pathlib import Path\n"
                "for arg in sys.argv[1:]:\n"
                "    if arg.startswith('--screenshot='):\n"
                "        Path(arg.split('=', 1)[1]).write_bytes(b'\\x89PNG\\r\\n\\x1a\\n' + b'0' * 1200)\n",
                encoding="utf-8",
            )
            fake_browser.chmod(0o755)
            out_path = td_path / "studio-preview.png"
            sentinel = b"EXISTING_GOOD_SCREENSHOT"
            out_path.write_bytes(sentinel)

            glb_served = threading.Event()
            glb_served.set()
            model_rendered = threading.Event()

            orig_find = mod.find_browser
            mod.find_browser = lambda: str(fake_browser)
            try:
                with self.assertRaises(RuntimeError):
                    mod.capture_screenshot(
                        "about:blank",
                        out_path,
                        1280,
                        820,
                        glb_served,
                        model_rendered,
                    )
                self.assertEqual(out_path.read_bytes(), sentinel)

                model_rendered.set()
                mod.capture_screenshot(
                    "about:blank",
                    out_path,
                    1280,
                    820,
                    glb_served,
                    model_rendered,
                )
                self.assertTrue(out_path.read_bytes().startswith(b"\x89PNG"))
            finally:
                mod.find_browser = orig_find


if __name__ == "__main__":
    unittest.main()
