### How it is done well
- Follow the project's place for business logic (services, model methods or managers) and keep views and serializers thin. Reusable filters go into `QuerySet` classes.
- Enforce rules in the database: `UniqueConstraint`, `CheckConstraint`, `on_delete` chosen on purpose, indexes for real query patterns.
- DRF: explicit `fields` (never `__all__` on writable or sensitive models), permissions per view, `get_queryset()` filtered by the current user, pagination on every list.
- Settings split by environment with secrets from the environment. Reference users through `settings.AUTH_USER_MODEL` / `get_user_model()`.
### Traps that reach production
- N+1 queries: `select_related` for foreign keys, `prefetch_related` for many relations. `.filter()` on a prefetched relation queries again: use `Prefetch(queryset=…)`.
- `QuerySet.update()` and `bulk_create()` skip `save()` and its signals; `QuerySet.delete()` skips the model's own `delete()` method.
- Read-modify-write races: use `F()` expressions, or `select_for_update()` inside `atomic()`.
- Queue jobs with `transaction.on_commit`, or the worker may run before the row exists. Pass ids, not model instances.
- Catching a database error inside `atomic()` leaves a broken transaction: wrap the risky part in its own `atomic()`.
- Migrations: use `apps.get_model` in data migrations, separate schema and data steps, add a column as nullable → backfill → constrain, and build indexes concurrently on large PostgreSQL tables.
- Use `timezone.now()`, never `datetime.now()`. `null=True` on text fields gives two empty values.
- `mark_safe`, `|safe` and SQL built with f-strings in `raw()`/`extra()` are holes.
### Verify
- `manage.py makemigrations --check --dry-run`, `manage.py check --deploy` for settings changes, `assertNumQueries` on list endpoints, and permission tests as another user.
