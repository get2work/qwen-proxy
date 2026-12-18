# Code map: (project root)

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "README.md"
kind: "where"
text: "README screenshots (.github/readme/dashboard-{status,settings,requests,mcp}.png) come from the dashboard mock with neutral data: run `.venv\\Scripts\\python.exe _scratch\\readme\\readme_mock.py --port 8239` (wraps _scratch/dashboard/frontend/mock_server.py unchanged; Settings rows from the real settings.SETTINGS + dashboard._GROUPS), then `_scratch\\readme\\capture.py [THEME [NAME...]]` (headless Chrome, own profile, DevTools 9339). `_scratch/readme/render.py` (system python, markdown-it) renders README to _scratch/readme/preview/index.html and runs mermaid.parse; `check_facts.py` diffs code spans/numbers/anchors against README.before.md. The settings table lives in per-group <details>; tests/test_docs_settings.py needs one \"| `KEY` |\" row per SETTINGS key."
hash: "shape2:ab1def28a0066005"
written: "2026-12-18"
commit: "d970c62"
by: "frontend"
---
