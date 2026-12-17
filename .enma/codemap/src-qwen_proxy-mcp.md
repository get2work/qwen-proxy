# Code map: src/qwen_proxy/mcp

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/mcp/config.py"
symbol: "unmask_args"
ordinal: 0
kind: "how"
text: "Masking and unmasking share one walker: _map_arg/_map_url call fn(piece, secret, slot) for every piece that can hold a secret (slot = (\"user\",), (\"path\", i), (\"query\", key), (\"fragment\",), (\"value\", KEY), (\"arg\",)). mask_* pass _masker; unmask_* collect the stored pieces into _Secrets (by mask and by slot) and resolve each is_mask() piece: same slot first, else the only stored piece with that mask, else ValueError -> dashboard 400 're-enter the secret value'. unmask_args first matches whole masked args: after the same flag, else same index, else unique. A value equal to a stored arg is always kept. Change mask_* and unmask_* together or masks get saved as values."
hash: "span2:02a83c0dfaa08c69"
written: "2026-12-17"
commit: "acef810"
by: "coder"
---
