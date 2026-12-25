### How it is done well
- Derive during render; do not copy props or query results into state. `useEffect` is only for synchronising with something outside React.
- Server state belongs to the repo's data library (TanStack Query, SWR, RTK Query): stable query keys that contain every parameter, invalidation after mutations. Client state stays local, lifted only as far as needed.
- Put state next to its use and pass `children` through before reaching for `memo`/`useMemo`; optimise from a Profiler recording, not by habit.
- Forms: one schema for validation and types; show errors next to the field; disable double submit.
- Semantic elements first (`button`, `a`, `label`), then ARIA. Every interactive element works from the keyboard and has a visible focus.
- Split code by route with `lazy` and a `Suspense` boundary; put an error boundary around each independent area.
### Traps that reach production
- Missing dependencies give stale closures; objects and functions created in render re-run effects every time. Fix the design, do not silence the lint rule.
- Requests in effects race: abort or ignore outdated responses in the cleanup. StrictMode runs effects twice in dev on purpose.
- Index keys corrupt state in lists that reorder, insert or delete.
- `{count && <X/>}` prints `0`.
- A context value created inline re-renders every consumer.
- `VITE_*` variables are public and are fixed at build time.
- `dangerouslySetInnerHTML` and `href={userInput}` (`javascript:` URLs) are XSS holes.
### Verify
- Testing Library: query by role and name, use `user-event`, assert what the user sees; mock at the network (MSW), not the component's own hooks. Run the type check: Vite does not type-check during build.
