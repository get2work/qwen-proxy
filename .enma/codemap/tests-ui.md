# Code map: tests/ui

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "tests/ui/accounts.test.mjs"
kind: "trap"
text: "Compare times with limits.js clockText, never with a bare HH:MM: it adds the day once the time is not today, so a test with \"in 3 hours\" fails after 21:00."
evidence: "`const clock = (value) => clockText(value); // with the day once it is not today: these tests also run near midnight`"
hash: "content:62c95857ddee5384"
quote: "quote:298a43319ab44874"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "tests/ui/press_restart.mjs"
kind: "where"
text: "Helper launched by restart_fresh.test.mjs in a new Node process per hash. Builds the real index.html in dom_stub, loads app.js, clicks Restart now and simulates a new server id. Catches reads from tabs never opened, unlike tests that visit multiple tabs in one page. Optional second argument makes a field throw when read."
hash: "shape:c0da869614dec516"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
---
