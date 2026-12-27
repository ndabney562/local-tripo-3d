# Read-Only Isolated Audit: `dist/local_tripo_3d_addon.zip` & `server/local_3d_mcp.py` (`GQ-2026-12-26-92`)

- **Date:** 2026-12-27
- **Target:** `Apps/LocalTripo3D`
- **Mode:** Read-only code audit (no code or test edits in this PR)
- **Baseline commit:** `origin/main` (`27f2632`)

---

## 1. MCP Stdio Server Isolation (`server/local_3d_mcp.py` under `python3 -I`)

### Verified Behavior
- **Live probe:** `python3 -I server/local_3d_mcp.py` exited `0` with empty `stderr` and returned valid JSON-RPC 2.0 responses to both `initialize` (`serverInfo.name == "local-tripo-3d"`) and `tools/list` (5 tools).
- **Dependency footprint:** 100% Python stdlib (`base64`, `fcntl`, `json`, `os`, `socket`, `sys`, `urllib.error`, `urllib.request`, `datetime`, `pathlib`). No third-party packages or sibling module imports are required, so isolated mode (`-I`) works out of the box without `sys.path` manipulation.

### Isolation & Hygiene Findings
1. **Import-time filesystem side effect (`server/local_3d_mcp.py:21-22`):**
   - `EXPORT_DIR.mkdir(parents=True, exist_ok=True)` runs at module import time against `BASE_DIR / "exports"` unless `LOCAL_TRIPO_EXPORT_DIR` is set. Importing `local_3d_mcp` in read-only or sandboxed probes creates directories unexpectedly.
   - *Recommendation:* Defer `mkdir` into a helper (`_ensure_export_dir()`) called only by write paths (`tool_generate_from_image`, `tool_generate_from_text`).
2. **Import-time `BLENDER_BRIDGE_PORT` parse (`server/local_3d_mcp.py:25`):**
   - `int(os.environ.get("BLENDER_BRIDGE_PORT", "9877"))` raises `ValueError` at import time if the env var is empty or non-numeric.
3. **Single-chunk `sock.recv(65536)` without framing (`server/local_3d_mcp.py:59-64`):**
   - `_push_to_blender` reads once (`sock.recv(65536)`) and passes `raw` straight to `json.loads(raw)`. A fragmented TCP reply or non-JSON error banner raises `json.JSONDecodeError` rather than a descriptive bridge error.
4. **Silent drop of malformed JSON on stdin (`server/local_3d_mcp.py:296-299`):**
   - `main()` catches `json.JSONDecodeError` and `continue`s silently instead of emitting a JSON-RPC `-32700` Parse Error response (or logging to `stderr`).
5. **GPU lock file in shared `/tmp` (`server/local_3d_mcp.py:23, 67-74`):**
   - `LOCK_FILE` defaults to `/tmp/local_tripo_3d_gpu.lock` and opens with mode `"w"` (truncating on each open). Prefer `"a+"` with `0o600` permissions (or a user-scoped cache/state directory).

---

## 2. Archive & Blender Bridge Audit (`dist/local_tripo_3d_addon.zip`, Port `9877`)

### Archive Verification
- **File:** `dist/local_tripo_3d_addon.zip` (8,734 bytes)
- **Entries:**
  - `blender_manifest.toml` (502 bytes): valid Blender 4.2+ extension manifest (`schema_version = "1.0.0"`, `id = "local_tripo_3d"`, `version = "1.1.0"`, `type = "add-on"`, `blender_version_min = "4.2.0"`, declares localhost `11234` and `9877` network permissions).
  - `__init__.py` (30,140 bytes, 831 lines): self-contained Blender add-on + localhost TCP bridge (`_bridge_listener_loop`, `_process_bridge_queue`, `_start_bridge`, `_stop_bridge`, lines `249-339`).

### Port `9877` Timeout & Error-Handling Findings
1. **P1 — Uncaught `BrokenPipeError` / `OSError` on `conn.sendall()` can kill the bridge listener thread (`__init__.py:289-291`):**
   - In `_bridge_listener_loop`:
     ```python
     try:
         cmd = json.loads(raw)
         _bridge_queue.put(cmd)
         conn.sendall(json.dumps({"status": "queued", "action": cmd.get("action")}).encode("utf-8"))
     except Exception as exc:
         conn.sendall(json.dumps({"status": "error", "error": str(exc)}).encode("utf-8"))
     ```
   - `tool_check_status()` in `server/local_3d_mcp.py:92-96` probes port `9877` by opening a TCP connection (`timeout=1`) and immediately closing it without sending bytes.
   - On the bridge side, `conn.recv()` returns `b""`, `raw` is `""`, `json.loads("")` raises `JSONDecodeError`, and the `except` handler calls `conn.sendall(...)` **without a nested `try/except OSError`**. If the client already closed the socket, `BrokenPipeError` escapes `with conn:` and terminates `_bridge_listener_loop` while `_bridge_running` remains `True` — silently taking the bridge offline until Blender restarts.
   - *Fix:* Ignore empty probes (`if not raw: continue`) and wrap `conn.sendall(...)` in `try ... except OSError: pass`.
2. **P2 — `_process_bridge_queue` parses `decimate_ratio` outside `try/except` (`__init__.py:306-314`):**
   - `decimate = float(cmd.get("decimate_ratio", 1.0))` executes before the `try:` block at line `311`. A malformed payload (`"decimate_ratio": "bad"` or `None`) or non-dict JSON (`[]`, `"ping"`) raises inside Blender's timer callback, which unregisters `_process_bridge_queue` and stalls all future imports.
   - *Fix:* Validate `isinstance(cmd, dict)` in `_bridge_listener_loop` before enqueuing, and move `float(...)` parsing inside the `try/except` block in `_process_bridge_queue`.
3. **P2 — Unbounded recv buffer if client omits newline (`__init__.py:274-284`):**
   - The `while True` loop appends `conn.recv(65536)` chunks until `b"\n"` or the 5.0 s socket timeout, with no total-byte cap. Cap total payload size (e.g., `65536` bytes) to prevent runaway memory growth on malformed local clients.
4. **P3 — Socket leak & silent bind failure (`__init__.py:255-262, 319-327`):**
   - If `srv.bind(("127.0.0.1", port))` fails (e.g., port `9877` already bound), `srv.close()` is not called in the `except Exception:` branch, and `_start_bridge` has already scheduled `_process_bridge_queue` with `first_interval=0.5`. Close `srv` on bind failure and log the error to console.
5. **Timeout alignment (`local_3d_mcp.py:61` vs. `__init__.py:273`):**
   - Client `_push_to_blender` uses `timeout=5` (connect + recv); server `conn.settimeout(5.0)` matches, and `srv.settimeout(1.0)` keeps `_stop_bridge()` responsive within 1 s. Because the bridge replies immediately with `{"status": "queued"}` before Blender imports the GLB on the main thread, 5 s is sufficient for the handshake, though `_push_to_blender` should clearly report `socket.timeout` and `ConnectionRefusedError` as bridge-offline/busy errors.

---

## 3. Recommended Unit Tests (`tests/test_local_tripo_3d.py`)

Add the following offline, deterministic tests (using ephemeral localhost sockets and `python3 -I`, zero Blender dependency):

1. **`test_mcp_stdio_runs_under_python_isolated_flag`:** Run `[sys.executable, "-I", "server/local_3d_mcp.py"]` with `LOCAL_TRIPO_EXPORT_DIR` pointed at a `TemporaryDirectory` and verify `initialize`, `tools/list`, `tools/call` (`list_generated_3d_assets`), unknown tool (`isError: True`), and unknown method (`error.code == -32601`).
2. **`test_mcp_import_respects_export_dir_override`:** Import `local_3d_mcp` under `python3 -I` with `LOCAL_TRIPO_EXPORT_DIR` set and verify `BASE_DIR / "exports"` is not touched.
3. **`test_push_to_blender_roundtrip_and_newline_framing`:** Bind an ephemeral local TCP server, override `BLENDER_BRIDGE_PORT`, send via `_push_to_blender`, assert valid JSON payload + trailing `\n` and parsed response dict.
4. **`test_push_to_blender_timeout_raises_cleanly`:** Bind a local TCP server that accepts and sleeps > client timeout (monkeypatched to `0.2s`), assert `TimeoutError` / `socket.timeout` is raised and caught as `{"status": "skipped", "reason": ...}` by `tool_generate_from_image`.
5. **`test_push_to_blender_connection_refused`:** Point `BLENDER_BRIDGE_PORT` to an unbound port, assert `ConnectionRefusedError` in `tool_import_into_blender` and `blender_import.status == "skipped"` when `push_to_blender=True`.
6. **`test_check_status_probe_does_not_crash_bridge_listener`:** Extract/load `_bridge_listener_loop` with a stubbed `bpy`, run `tool_check_status` (connect + immediate close), then send a valid `import_glb` command to confirm the listener thread stays alive and still accepts connections.
7. **`test_bridge_rejects_non_dict_json_and_oversized_payload`:** Send `[]\n` and `>64 KiB` without `\n` to `_bridge_listener_loop`, assert structured `{"status": "error", ...}` reply and listener survival.
8. **`test_extension_zip_manifest_and_bridge_port_consistency`:** Parse `blender_manifest.toml` from `dist/local_tripo_3d_addon.zip` and verify `id == "local_tripo_3d"`, `blender_version_min >= "4.2.0"`, and `9877` is declared in `[permissions].network`.
