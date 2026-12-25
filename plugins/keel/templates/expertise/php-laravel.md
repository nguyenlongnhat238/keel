### How it is done well
- Form Requests for validation and authorisation, API Resources for output, thin controllers, logic in actions/services, Policies for access. Use the framework feature before writing your own.
- Eloquent: explicit `$fillable`, casts (enums, dates), scopes for reusable filters. Turn on `Model::shouldBeStrict()` outside production.
- Slow work goes to queued jobs that are idempotent and define `tries`, `backoff` and `failed()`.
- Read `env()` only in config files; everywhere else use `config()`.
### Traps that reach production
- After `config:cache`, `env()` outside config files returns null.
- N+1: `with()`/`load()`; `withCount` instead of loading a relation to count it.
- `$request->all()` into `create()` with an open `$guarded` is mass assignment: use `$request->validated()`.
- Route model binding finds any record: authorise it or scope it to the owner (IDOR).
- Jobs dispatched inside a transaction may run before commit: use `afterCommit()`. Workers keep old code in memory: `queue:restart` on deploy.
- Mass `update()`/`delete()` on a query fires no model events.
- `DB::raw`, `whereRaw` and `orderBy($request->…)` with input are injection: bind values and allow-list columns. `{!! !!}` is XSS.
- `get()` on a large table exhausts memory: `lazyById` or `chunkById`. Offset `chunk` skips rows when the loop changes the filtered column.
### Verify
- Feature tests with `RefreshDatabase` and factories; `Queue::fake()`, `Http::fake()`, `Event::fake()`; assert status, JSON structure, database state, and 403 for another user. Run Pint and Larastan if configured.
