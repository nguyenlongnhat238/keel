# Phase guide: docker

If docker files were detected, read the compose file(s) before asking: services, ports, volumes, `depends_on` and profiles. Never read `.env` files they reference.

When the answer is "yes", draft the command table for `DOCKER.md` and send it as `texts["docker.commands"]` (Markdown):
- **Life cycle**: up, down, restart one service, rebuild.
- **Observation**: ps, logs per service.
- **Shell**: `exec <service> sh` (or `bash`).
- **Database**: migrate, seed, open a DB shell, built from the backend stack (e.g. `pnpm prisma migrate deploy`, `php artisan migrate`, `python manage.py migrate`). Mark any command you are unsure about with `(verify)`.
- **Tests inside a container**.

Mark which commands change state. Claude only proposes those and the user runs them.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
