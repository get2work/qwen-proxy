"""The OpenAI-compatible FastAPI server (spec §3).

``server.app`` holds the app (``create_app`` and the module-level ``app``, run by
uvicorn as ``"qwen_proxy.server.app:app"``); ``server.errors`` maps exceptions to
OpenAI-style error bodies.
"""
