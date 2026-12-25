### How it is done well
- App Router: components are Server Components by default. Add `'use client'` at the smallest leaf that needs state, effects or browser APIs; pass server-rendered children through it.
- Fetch data on the server next to where it is used, in parallel (`Promise.all`) when independent; stream slow parts with `<Suspense>` and `loading.tsx`.
- State every route's caching intent explicitly: static, revalidated (`revalidate`, tags) or dynamic. Defaults changed between major versions, so check the installed version in `package.json` and its docs before relying on one.
- Mutations: Server Actions or route handlers, followed by `revalidatePath`/`revalidateTag`. Validate input with a schema on the server.
- Use `next/image` with real dimensions and `sizes`, `next/font`, and `generateMetadata`. Shareable UI state (filters, tabs, page) belongs in the URL.
### Traps that reach production
- A Server Action is a public POST endpoint: authenticate and authorise inside every action, not only in the page or middleware.
- Anything passed from a Server to a Client Component is serialised into the HTML: never pass whole DB rows or secrets. Mark server modules with `import 'server-only'`.
- Only `NEXT_PUBLIC_*` variables reach the browser, and they are fixed at build time.
- `redirect()` and `notFound()` work by throwing: do not call them inside a `try` whose `catch` swallows them.
- `cookies()`, `headers()` and `searchParams` make a route dynamic; in recent versions they and `params` are async.
- Hydration mismatches come from `Date.now()`, `Math.random()`, locale formatting or `typeof window` branches in render.
- Module-level state on the server is shared by all users.
- Middleware runs on every matched request: keep it light, and never let it be the only authorisation check.
### Verify
- `next build` catches what dev mode hides (type errors, static/dynamic conflicts, missing Suspense around `useSearchParams`). Read the route table it prints.
