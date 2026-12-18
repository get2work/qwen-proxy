"""The real dashboard page (src/qwen_proxy/server/ui), not a stub.

* With Node on PATH, the page's own modules run under Node's test runner (tests/ui/*.test.mjs: markdown.js,
  highlight.js, chat.js and attachments.js on a small DOM stand-in, tests/ui/dom_stub.mjs).
* Always: the real app serves index.html and every asset it and the modules import, under the real routes and CSP,
  and no file in ui/assets is missing or unreferenced.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from qwen_proxy.server import dashboard
from test_dashboard_api import serve

ROOT = Path(__file__).resolve().parents[1]
UI_TESTS = Path(__file__).resolve().parent / "ui"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
# Static imports and re-exports (statements start a line), and dynamic imports with a literal specifier.
IMPORT = re.compile(r"""^[ \t]*(?:import|export)\b[^;]*?\bfrom\s*["']([^"']+)["']|^[ \t]*import\s*["']([^"']+)["']"""
                    r"""|\bimport\(\s*["']([^"']+)["']\s*\)""", re.M)
PAGE_REF = re.compile(r"""\b(?:href|src)="(/ui/assets/[^"]+)\"""")


def test_node_tests_of_the_page_modules_pass():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: tests/ui/*.test.mjs (markdown, highlight, chat, attachments) need Node 22+")
    files = sorted(str(p.relative_to(ROOT)) for p in UI_TESTS.glob("*.test.mjs"))
    assert files, "no tests/ui/*.test.mjs"
    env = {k: v for k, v in os.environ.items() if k != "QP_UI_ASSETS"}
    run = subprocess.run([node, "--test", "--test-reporter=spec", *files], cwd=ROOT, env=env, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=600)
    summary = "\n".join(line for line in run.stdout.splitlines() if line.startswith(("ℹ tests", "ℹ pass", "ℹ fail")))
    assert run.returncode == 0, f"{summary}\n{run.stdout[-6000:]}\n{run.stderr[-2000:]}"
    assert "ℹ fail 0" in run.stdout, summary


def specifiers(source: str) -> list[str]:
    return [next(group for group in match.groups() if group) for match in IMPORT.finditer(source)]


def test_the_real_page_and_every_asset_it_loads_are_served():
    assets = dashboard.UI_DIR / "assets"
    on_disk = {p.name for p in assets.iterdir() if p.is_file()}
    with serve() as http:
        page = http.get("/ui")
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert page.headers.get("content-security-policy") == CSP
        assert "<script" in page.text and "innerHTML" not in page.text
        todo = [ref.rsplit("/", 1)[1] for ref in PAGE_REF.findall(page.text)]
        assert "app.js" in todo and "theme-boot.js" in todo
        seen: set[str] = set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            response = http.get(f"/ui/assets/{name}")
            assert response.status_code == 200, f"{name}: {response.status_code}"
            assert response.headers["content-type"].startswith(TYPES[Path(name).suffix]), name
            assert response.headers.get("content-security-policy") == CSP, name
            if name.endswith(".js"):
                for spec in specifiers(response.text):
                    assert spec.startswith("./") and "/" not in spec[2:], f"{name} imports {spec}: assets are one flat folder"
                    todo.append(spec[2:])
    missing = seen - on_disk
    unreferenced = on_disk - seen
    assert not missing, f"referenced but not in ui/assets: {sorted(missing)}"
    assert not unreferenced, f"in ui/assets but nothing loads them: {sorted(unreferenced)}"


def test_the_import_scan_sees_every_import_form():
    source = 'import { a } from "./a.js";\nimport "./b.js";\nexport { c } from "./c.js";\nconst d = await import("./d.js");\n' \
             'import {\n  e,\n  f,\n} from "./e.js";\nstate.empty("Nothing to import", "x");\n// and import from Claude Code.'
    assert specifiers(source) == ["./a.js", "./b.js", "./c.js", "./d.js", "./e.js"]
