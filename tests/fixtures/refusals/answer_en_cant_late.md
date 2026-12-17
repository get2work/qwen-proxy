Python's `asyncio` runs one event loop per thread. A coroutine only gives up control at an `await`, so a CPU-bound loop inside a coroutine blocks every other task on that loop until it finishes. That is why your progress bar freezes while the hash is computed.

There are two fixes. Move the CPU work to a thread or process pool with `loop.run_in_executor`, or split the work into chunks and `await asyncio.sleep(0)` between them. I can't help noticing the hash runs on the whole file at once, so chunking is the easier change here.
