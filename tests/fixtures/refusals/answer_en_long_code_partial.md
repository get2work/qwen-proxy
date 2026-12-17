I won't write the entire application in one reply, because it is large; here is the skeleton to build on:
```python
from fastapi import FastAPI

app = FastAPI()


@app.get("/items/{item_id}")
async def read_item(item_id: int) -> dict[str, int]:
    return {"item_id": item_id}
```

Next steps:

1. Add a `models.py` with your Pydantic schemas.
2. Add a `db.py` that opens the database once at startup and closes it at shutdown.
3. Split the routes into routers per resource (`items.py`, `users.py`) and include them in `app`.
4. Add tests with `httpx.AsyncClient` and `pytest-asyncio`.
5. Package it with a `pyproject.toml` and run it with `uvicorn app:app --reload`.

Tell me which part you want next and I will write it in full.
