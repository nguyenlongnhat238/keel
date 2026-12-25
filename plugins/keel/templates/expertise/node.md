### How it is done well
- Check `"type"` in package.json and `module`/`moduleResolution` in tsconfig before writing imports: ESM needs file extensions in Node, and CommonJS consumers may not be able to `require` an ESM-only package.
- `strict` TypeScript: parse unknown input into types at the edges (a schema), then trust the types inside. Prefer discriminated unions to optional-field bags; no `any`, and an `as` cast only with a stated reason.
- Libraries: keep the public surface in `exports`, ship types, put frameworks in `peerDependencies`, avoid side effects at import time.
- Use `AbortSignal` and timeouts on every outgoing call; bounded concurrency for batches.
### Traps that reach production
- `array.forEach(async …)` does not wait. `Promise.all` rejects on the first failure while the others keep running: use `allSettled` when partial results matter.
- A floating promise is an unhandled rejection, which ends the process.
- Streams: use `pipeline`; `.pipe()` neither forwards errors nor cleans up.
- An `EventEmitter` `error` event without a listener throws. Listeners added per request leak.
- `JSON.parse` returns `any`, dates arrive as strings, and integers above 2^53 lose precision.
- Merging untrusted objects can pollute prototypes.
- The lockfile is part of the change: use the repo's package manager and never mix them.
### Verify
- Run the type check, lint and tests with the repo's scripts; for packages, also import the built output the way a consumer would.
