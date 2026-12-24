# Code map: tests/ui

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "tests/ui/accounts.test.mjs"
kind: "trap"
text: "Compare times with limits.js clockText, never with a bare HH:MM: it adds the day once the time is not today, so a test with \"in 3 hours\" fails after 21:00."
evidence: "`const clock = (value) => clockText(value); // with the day once it is not today: these tests also run near midnight`"
hash: "content:f4d918eee515f4b7"
quote: "quote:298a43319ab44874"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---
