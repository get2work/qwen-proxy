Sorry for the delay! Here is the full migration guide from SQLAlchemy 1.4 to 2.0.

## 1. Turn on the 2.0 warnings

Set `SQLALCHEMY_WARN_20=1` and run your test suite. Every deprecated call now prints a `RemovedIn20Warning`.

## 2. Replace `session.query`

The legacy `Query` object still works, but new code should use `select()`:

```python
from sqlalchemy import select

stmt = select(User).where(User.name == "spongebob")
user = session.scalars(stmt).one()
```

## 3. Explicit commits

Autocommit is gone. Wrap writes in `with session.begin():` or call `session.commit()` yourself.

## 4. Engine and connection usage

`engine.execute()` is removed. Use `with engine.connect() as conn:` and `conn.execute(text("..."))`, then `conn.commit()`.

## 5. Typed ORM mappings

Declarative mappings can now use `Mapped[int]` and `mapped_column()`. This is optional but gives you type checking for free.

That covers the breaking changes most projects hit. I can't promise it is exhaustive for your code base, so run the tests after each step.
