### How it is done well
- Routers per domain, thin path functions, logic in services. Dependencies (`Depends`, best as `Annotated` aliases) provide the session, current user and settings, and can be overridden in tests.
- Separate Pydantic models for create, update and response; always set `response_model` or a return type so internal fields cannot leak. Partial update: `model_dump(exclude_unset=True)`.
- Settings in one `pydantic-settings` class. Start-up and shutdown in `lifespan`.
- One DB session per request from a `yield` dependency; commit in one agreed place; roll back on error.
### Traps that reach production
- `async def` with a blocking call (sync DB driver, `requests`, heavy CPU) freezes the whole event loop. Use an async library, or a plain `def` endpoint, which runs in a thread pool.
- SQLAlchemy async: lazy loading raises `MissingGreenlet`. Load relations with `selectinload`/`joinedload` and set `expire_on_commit=False`.
- An `AsyncSession` must not be shared between tasks of `asyncio.gather`.
- `BackgroundTasks` die with the process: use a queue for work that must happen.
- Route order matters: `/users/me` before `/users/{id}`.
- Pydantic v1 and v2 differ (`dict`/`model_dump`, validators, `Config`/`model_config`): check the installed version.
- `allow_origins=["*"]` cannot be combined with credentials.
- Alembic autogenerate misses renames (it writes drop + add) and some type or constraint changes: read every migration.
### Verify
- `httpx.AsyncClient` with `ASGITransport` or `TestClient`, `dependency_overrides`, a real test database rolled back per test. Assert 401/403/404/422 as well as 200.
