### How it is done well
- Constructor injection into `final` fields. Controllers map HTTP to DTOs (records) with `@Valid`; services own the transaction; repositories only query.
- `@Transactional` on the service use case, `readOnly = true` for reads. Errors go through `@RestControllerAdvice` with `ProblemDetail`.
- `@ConfigurationProperties` with validation instead of scattered `@Value`. Profiles choose configuration, not business logic.
- Schema changes through Flyway or Liquibase, with `ddl-auto` at `validate` or `none`. Never edit a migration that has been applied.
### Traps that reach production
- `@Transactional`, `@Async` and `@Cacheable` work through proxies: calls within the same class and private methods bypass them.
- Only unchecked exceptions roll back by default: set `rollbackFor` for checked ones. Catching inside a joined transaction still ends in `UnexpectedRollbackException`.
- N+1 and `LazyInitializationException`: fetch what the use case needs (`join fetch`, `@EntityGraph`, projections). Fetching a collection together with pagination paginates in memory.
- Do not return entities from controllers (lazy loads, cycles, leaked columns), and do not bind requests to them.
- Lombok `@Data` on entities breaks `equals`/`hashCode` and loads relations. `EnumType.ORDINAL` breaks when values are reordered.
- Singletons are shared by all threads: no mutable fields.
- A remote call inside a transaction holds a DB connection: move it out, or use an outbox.
- Security matchers are evaluated in order, and unmatched paths must end in deny or authenticated.
### Verify
- The narrowest slice that proves it: plain unit test → `@WebMvcTest`/`@DataJpaTest` → `@SpringBootTest`. Testcontainers with the real database engine rather than H2. Test 401 and 403.
