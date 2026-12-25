### How it is done well
- Application factory `create_app(config)`; extensions created at module level and bound with `init_app`; a blueprint per domain; logic in services, not in views.
- Validate input with a schema (marshmallow, pydantic) before using it. Register JSON error handlers once for the app.
- Config classes read from the environment; tests pass their own config to the factory.
### Traps that reach production
- `current_app`, `g` and `request` exist only inside a context: pass values to threads and background jobs, and use `with app.app_context()` in workers and scripts.
- Module-level mutable state differs per worker process and is shared between threads.
- Circular imports usually mean the app is imported instead of `current_app`, or models import views.
- `request.json` fails on a wrong content type: handle that error and use `.get()` with validation, not direct indexing.
- Session cookies are signed, not encrypted: no secrets in them. Set `Secure`, `HttpOnly` and `SameSite`.
- Form posts need CSRF protection. `render_template_string` with user input is remote code execution; `|safe` and `Markup` are XSS.
- SQLAlchemy sessions must be removed at the end of the context; after a failed flush, roll back before using the session again.
- `app.run()` and debug mode are for development: production needs a WSGI server.
### Verify
- `app.test_client()` built from the factory, a separate test database, and one test per error path. Check that migrations apply on an empty database.
