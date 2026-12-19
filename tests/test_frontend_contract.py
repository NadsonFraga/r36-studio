"""Contract & integrity tests between the modular ES frontend (web/js/) and FastAPI backend."""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from r36studio.api.server import create_app
from r36studio.config import DEFAULT_CONFIG

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
JS_DIR = WEB_DIR / "js"
API_JS = JS_DIR / "api.js"
JS_UNIT_TEST = REPO_ROOT / "tests" / "frontend" / "frontend_logic.test.mjs"


def _load_api_contract() -> dict[str, dict[str, Any]]:
    """Parse API_CONTRACT from web/js/api.js (via Node if available, or regex fallback)."""
    node = shutil.which("node")
    if node:
        script = (
            f"import {{ API_CONTRACT }} from {json.dumps(API_JS.as_uri())};"
            "console.log(JSON.stringify(API_CONTRACT));"
        )
        proc = subprocess.run(
            [node, "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        return json.loads(proc.stdout)

    # Pure-Python fallback parser if Node is not installed
    src = API_JS.read_text(encoding="utf-8")
    m = re.search(r"export const API_CONTRACT\s*=\s*Object\.freeze\((\{[\s\S]*?\n\})\);", src)
    assert m, "API_CONTRACT block not found in web/js/api.js"
    body = m.group(1)
    # Convert JS object literal keys to JSON
    body_json = re.sub(r"(?m)^(\s*)([A-Za-z0-9_]+)\s*:", r'\1"\2":', body)
    body_json = re.sub(r",(\s*[}\]])", r"\1", body_json)
    return json.loads(body_json)


def _get_fastapi_api_routes() -> dict[tuple[str, str], APIRoute]:
    app = create_app()
    routes: dict[tuple[str, str], APIRoute] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        for method in route.methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            routes[(method.upper(), route.path)] = route
    return routes


def _extract_exports(js_path: Path) -> set[str]:
    src = js_path.read_text(encoding="utf-8")
    exports: set[str] = set()
    for m in re.finditer(
        r"(?m)^export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)",
        src,
    ):
        exports.add(m.group(1))
    for m in re.finditer(r"export\s*\{([^}]+)\}", src):
        for item in m.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            parts = re.split(r"\s+as\s+", item)
            exports.add(parts[-1].strip())
    return exports


def test_index_html_and_es_modules_served_with_js_mime() -> None:
    app = create_app()
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    assert '<script type="module" src="/js/main.js"></script>' in resp.text
    assert "/app.js" not in resp.text
    assert not (WEB_DIR / "app.js").exists(), "Legacy monolithic web/app.js should be removed"

    js_files = sorted(JS_DIR.rglob("*.js"))
    assert len(js_files) >= 10, "Expected modular JS files under web/js/"

    for js_file in js_files:
        rel = js_file.relative_to(WEB_DIR).as_posix()
        r = client.get(f"/{rel}")
        assert r.status_code == 200, f"Failed to serve /{rel}"
        ctype = (r.headers.get("content-type") or "").lower()
        assert "javascript" in ctype, f"Invalid ES module MIME type for /{rel}: {ctype}"


def test_es_module_imports_and_exports_integrity() -> None:
    js_files = sorted(JS_DIR.rglob("*.js"))
    assert js_files, "No JS modules found in web/js/"

    exports_cache = {p.resolve(): _extract_exports(p) for p in js_files}
    import_re = re.compile(
        r"import\s+(?:(?:\{([^}]+)\})|([A-Za-z_$][A-Za-z0-9_$]*))\s+from\s+[\"']([^\"']+)[\"']\s*;"
    )

    for js_file in js_files:
        src = js_file.read_text(encoding="utf-8")
        for match in import_re.finditer(src):
            named_block, _default_imp, spec = match.groups()
            assert spec.startswith("./") or spec.startswith("../"), (
                f"{js_file}: bare/non-relative import '{spec}' breaks zero-bundler browser ESM"
            )
            assert spec.endswith(".js"), (
                f"{js_file}: import '{spec}' must include explicit .js extension for browser ESM"
            )
            target = (js_file.parent / spec).resolve()
            assert target.is_file(), f"{js_file}: broken import target '{spec}' -> {target}"

            if named_block:
                target_exports = exports_cache.get(target, set())
                for raw_sym in named_block.split(","):
                    raw_sym = raw_sym.strip()
                    if not raw_sym:
                        continue
                    imported_name = re.split(r"\s+as\s+", raw_sym)[0].strip()
                    assert imported_name in target_exports, (
                        f"{js_file}: imports '{imported_name}' from '{spec}', "
                        f"but '{target.name}' does not export it"
                    )


def _strip_js_comments(src: str) -> str:
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    src = re.sub(r"(?m)//.*$", "", src)
    return src


def test_no_raw_api_paths_leaked_outside_api_js() -> None:
    """All /api/... route paths must live centrally in web/js/api.js."""
    for js_file in sorted(JS_DIR.rglob("*.js")):
        if js_file.resolve() == API_JS.resolve():
            continue
        src = _strip_js_comments(js_file.read_text(encoding="utf-8"))
        raw_hits = re.findall(r"[\"'](/api/[^\"']+)[\"']|`(/api/[^`]+)`", src)
        assert not raw_hits, f"{js_file.relative_to(REPO_ROOT)} contains raw /api/ paths outside api.js: {raw_hits}"


def test_frontend_api_contract_matches_fastapi_routes_and_schemas() -> None:
    contract = _load_api_contract()
    backend_routes = _get_fastapi_api_routes()
    assert contract, "API_CONTRACT is empty"

    for name, entry in contract.items():
        method = entry["method"].upper()
        path = entry["path"]
        key = (method, path)
        assert key in backend_routes, f"API_CONTRACT.{name} references missing FastAPI route: {method} {path}"

        route = backend_routes[key]
        dependant = route.dependant

        # Validate JSON request body Pydantic model fields
        body_fields = entry.get("bodyFields")
        if body_fields is not None:
            body_params = dependant.body_params
            assert body_params, f"API_CONTRACT.{name} declares bodyFields, but {method} {path} has no body model"
            model_type = body_params[0].field_info.annotation
            assert inspect.isclass(model_type) and issubclass(model_type, BaseModel), (
                f"{method} {path} body param is not a Pydantic BaseModel: {model_type}"
            )
            model_fields = model_type.model_fields
            required_fields = {fname for fname, finfo in model_fields.items() if finfo.is_required()}
            declared = set(body_fields)

            missing_required = required_fields - declared
            assert not missing_required, (
                f"API_CONTRACT.{name} ({method} {path}) missing required Pydantic fields: {sorted(missing_required)}"
            )
            unknown_fields = declared - set(model_fields.keys())
            assert not unknown_fields, (
                f"API_CONTRACT.{name} ({method} {path}) declares unknown Pydantic fields: {sorted(unknown_fields)}"
            )

        # Validate query params when declared
        query_params = entry.get("queryParams")
        if query_params is not None:
            backend_query_names = {p.name for p in dependant.query_params}
            backend_required_query = {p.name for p in dependant.query_params if p.field_info.is_required()}
            declared_q = set(query_params)

            missing_req_q = backend_required_query - declared_q
            assert not missing_req_q, (
                f"API_CONTRACT.{name} ({method} {path}) missing required query params: {sorted(missing_req_q)}"
            )
            unknown_q = declared_q - backend_query_names
            assert not unknown_q, (
                f"API_CONTRACT.{name} ({method} {path}) declares unknown query params: {sorted(unknown_q)}"
            )


def test_every_api_call_inside_api_js_matches_backend_route() -> None:
    """Verify every literal /api/... path inside apiClient in web/js/api.js maps to a real route."""
    backend_routes = _get_fastapi_api_routes()
    backend_paths = {path for _, path in backend_routes}
    src = API_JS.read_text(encoding="utf-8")

    # Normalize template interpolations like ${encodeURIComponent(jobId)} -> {param}
    raw_paths = re.findall(r"[\"'](/api/[^\"'?]+)[\"']|`(/api/[^`?]+)`", src)
    found = [a or b for a, b in raw_paths]
    assert found, "No /api/ paths found in web/js/api.js"

    def _matches_any(call_path: str) -> bool:
        cleaned = re.sub(r"\$\{buildQuery\([^)]*\)\}$", "", call_path)
        normalized = re.sub(r"\$\{[^}]+\}", "{param}", cleaned)
        for bpath in backend_paths:
            pattern = "^" + re.sub(r"\{[^}]+\}", r"[^/]+", bpath) + "$"
            if re.match(pattern, normalized):
                return True
        return False

    unmatched = [p for p in found if not _matches_any(p)]
    assert not unmatched, f"web/js/api.js calls paths not registered in FastAPI: {unmatched}"


def test_critical_phase1a_to_phase4_contract_fields_present() -> None:
    """Guardrail ensuring Phase 1A-4 safety fields are never silently dropped from frontend contract."""
    contract = _load_api_contract()

    assert {"expected_disk_fingerprint", "expected_part_offset", "expected_part_size"}.issubset(
        set(contract["unlockSdDoctorPartition"]["bodyFields"])
    )
    assert {"expected_disk_fingerprint", "confirm_risky_disk", "confirmation_phrase"}.issubset(
        set(contract["cleanSdDoctorDisk"]["bodyFields"])
    )
    assert "expected_disk_fingerprint" in contract["startOsSnapshot"]["bodyFields"]
    assert {"hardware_family", "hardware_class"}.issubset(set(contract["startBackup"]["bodyFields"]))
    assert {
        "target_hardware_family",
        "target_os_family",
        "expected_rom_media_token",
        "expected_boot_media_token",
        "resume",
    }.issubset(set(contract["restoreBackup"]["bodyFields"]))
    assert contract["cancelBackupJob"] == {"method": "POST", "path": "/api/backup/jobs/{job_id}/cancel"}
    assert contract["cancelOsJob"] == {"method": "POST", "path": "/api/os/jobs/{job_id}/cancel"}


def test_modular_css_files_served_with_css_mime() -> None:
    app = create_app()
    client = TestClient(app)

    for rel in ("css/tokens.css", "css/base.css", "css/components.css"):
        assert (WEB_DIR / rel).is_file(), f"Missing modular CSS file: web/{rel}"
        r = client.get(f"/{rel}")
        assert r.status_code == 200, f"Failed to serve /{rel}"
        ctype = (r.headers.get("content-type") or "").lower()
        assert "text/css" in ctype, f"Invalid CSS MIME type for /{rel}: {ctype}"


def test_pixel_loader_manifest_and_14_sprites_served() -> None:
    app = create_app()
    client = TestClient(app)

    manifest_resp = client.get("/assets/loaders/pixel/manifest.json")
    assert manifest_resp.status_code == 200
    data = manifest_resp.json()
    characters = data.get("characters", [])
    assert len(characters) == 14, f"Expected 14 approved pixel characters, got {len(characters)}"

    expected_ids = {
        "mario-world",
        "sonic-waiting",
        "hollow-knight",
        "kirby-parasol",
        "pikachu-run",
        "snorlax-sleep",
        "sans-sleep",
        "link-idle",
        "mario-nes",
        "kirby-dance",
        "bowser-walk",
        "clefairy-hop",
        "crash-run",
        "frisk-walk",
    }
    found_ids = {c.get("id") for c in characters}
    assert found_ids == expected_ids

    for char in characters:
        sprite = char.get("sprite")
        assert sprite and sprite.endswith(".png")
        sprite_path = WEB_DIR / "assets" / "loaders" / "pixel" / sprite
        assert sprite_path.is_file(), f"Missing pixel sprite file: {sprite_path}"
        r = client.get(f"/assets/loaders/pixel/{sprite}")
        assert r.status_code == 200, f"Failed to serve pixel sprite /{sprite}"
        ctype = (r.headers.get("content-type") or "").lower()
        assert "image/png" in ctype, f"Invalid PNG MIME type for {sprite}: {ctype}"


def test_no_native_window_dialogs_in_frontend_js() -> None:
    """Guardrail prohibiting window.confirm(), window.prompt() and window.alert() in web/js/."""
    dialog_re = re.compile(r"\bwindow\.(confirm|prompt|alert)\s*\(")
    for js_file in sorted(JS_DIR.rglob("*.js")):
        src = _strip_js_comments(js_file.read_text(encoding="utf-8"))
        hits = dialog_re.findall(src)
        assert not hits, (
            f"{js_file.relative_to(REPO_ROOT)} uses forbidden native browser dialog(s): {hits}"
        )


def test_design_system_config_defaults_present() -> None:
    assert DEFAULT_CONFIG["ui_accent"] == "purple"
    assert DEFAULT_CONFIG["loader_style"] == "pixel"
    assert DEFAULT_CONFIG["abxy_colors"] == "accent"


def test_frontend_js_unit_suite_via_node() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed in environment; skipping node --test JS suite")
    proc = subprocess.run(
        [node, "--test", str(JS_UNIT_TEST)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"node --test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
