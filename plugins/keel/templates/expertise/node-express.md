### How it is done well
- Routers stay thin: parse → validate with a schema (zod, joi, ajv) → call a service → map to a response. Services know nothing about `req`/`res`.
- One error type carries status and code; one error middleware with four arguments, registered last, turns it into the response and logs the rest without leaking stacks.
- Build the app in `createApp()` and call `listen` elsewhere, so tests import the app without opening a port.
- Production basics: `helmet`, an explicit CORS allow-list, body size limits, rate limiting on auth routes, request ids in structured logs, and graceful shutdown on `SIGTERM` (stop accepting, drain, close the DB pool).
### Traps that reach production
- Express 4 does not catch rejected promises from `async` handlers: they need a wrapper or `next(err)`. Express 5 forwards them. Check the installed major version.
- Middleware order is behaviour: body parsers and auth before routes, 404 and errors after them.
- Missing `return` after `res.json()` leads to "headers already sent".
- Behind a proxy, `trust proxy` must match the real hop count, or client IPs, rate limits and secure cookies are wrong or spoofable.
- `req.query` values may be arrays or objects: validate types before building DB filters (NoSQL operator injection).
- Synchronous crypto, large `JSON.parse` or `fs.*Sync` in a handler blocks every other request.
- The default session memory store leaks and does not survive a restart.
### Verify
- supertest against the exported app: success, validation error, not found, unauthorised, and an unexpected error that must not expose internals.
