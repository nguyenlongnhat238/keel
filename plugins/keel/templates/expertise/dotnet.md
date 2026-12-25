### How it is done well
- Follow the project's style (Minimal APIs or controllers). Endpoints validate, call a service or handler, and return typed results; errors go through one exception handler with `ProblemDetails`.
- Nullable reference types on: treat warnings as bugs, and do not silence them with `!`.
- `async` all the way down, passing `CancellationToken` through to EF Core and `HttpClient`.
- Options pattern with `ValidateOnStart`. `HttpClient` through `IHttpClientFactory`.
- EF Core: `AsNoTracking` and projections (`Select` into DTOs) for reads; configure the model with `IEntityTypeConfiguration`; review the generated migration SQL.
### Traps that reach production
- `.Result` and `.Wait()` deadlock or starve the thread pool. `async void` exceptions crash the process.
- A singleton that captures a scoped service (e.g. `DbContext`) holds it forever: create a scope with `IServiceScopeFactory` in background services.
- `DbContext` is not thread-safe: no parallel queries on one instance.
- N+1 through lazy loading or loops; several collection `Include`s multiply rows: `AsSplitQuery` or projection.
- `IEnumerable` too early pulls the filter into memory; enumerating it twice runs the query twice.
- `DateTime.Now` in stored data: use `DateTimeOffset.UtcNow` or `TimeProvider`.
- Binding requests to entities allows over-posting. `FromSqlRaw` with interpolated input is injection: use `FromSql`/`FromSqlInterpolated`.
- Middleware order: exception handler, routing, CORS, authentication, authorisation, endpoints.
### Verify
- `dotnet build -warnaserror` if the repo allows it; xUnit with `WebApplicationFactory`; the real database engine in Testcontainers, not the EF in-memory provider.
