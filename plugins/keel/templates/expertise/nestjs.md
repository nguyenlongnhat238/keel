### How it is done well
- Controller: HTTP only (routing, DTO, status). Service: use cases. Data access behind the repository/ORM layer the repo already uses. Cross-cutting work goes to guards, interceptors, pipes and filters, in Nest's order: middleware → guards → interceptors → pipes → handler → interceptors → filters.
- Every input is a DTO class with `class-validator` decorators (or the repo's zod pipe), validated by a global `ValidationPipe` with `whitelist: true` and `transform: true`. Interfaces and `import type` DTOs vanish at runtime, so nothing gets validated.
- Nested DTOs need both `@ValidateNested()` and `@Type(() => Child)`. Partial updates use `PartialType` from the same package as the docs decorators (`@nestjs/swagger` when Swagger is used).
- Import the module that exports a provider; do not re-declare the provider in a second module (that creates a second instance).
- Config through `ConfigService` with a validated schema, not `process.env` in services.
### Traps that reach production
- Request-scoped providers make every consumer request-scoped: slower, and lifecycle hooks and some libraries stop working. Prefer `AsyncLocalStorage`.
- `forwardRef` hides a design cycle: extract the shared part or use events.
- Unawaited promises in handlers and event listeners become unhandled rejections; errors thrown in `@OnEvent` or queue processors never reach HTTP filters.
- Returning ORM entities leaks columns (password hashes, internal flags): map to a response DTO or use `ClassSerializerInterceptor` with `@Exclude`.
- Multi-step writes need one transaction, and every query inside must use the transactional client/manager, not the injected repository.
- Guards run before pipes: a guard sees the raw, unvalidated body.
### Verify
- Unit: `Test.createTestingModule` with overridden providers. HTTP: supertest against an app that has the same global pipes/filters as `main.ts` (put that setup in a shared function).
