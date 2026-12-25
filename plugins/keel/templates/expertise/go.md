### How it is done well
- Accept interfaces, return structs; define small interfaces where they are consumed. No interface before a second implementation or a test needs it.
- `context.Context` is the first parameter of everything that does I/O; pass it on, never store it in a struct.
- Wrap errors with what was being done, `fmt.Errorf("load user %d: %w", id, err)`; check with `errors.Is`/`errors.As`. Handle or return an error, not both.
- `cmd/<app>` wires dependencies explicitly; packages are named after what they provide, not `utils`.
- `http.Server` with timeouts and `Shutdown(ctx)`; a custom `http.Client` with a timeout (the default has none).
### Traps that reach production
- Every goroutine needs an owner and a way to stop. A send on an unbuffered channel nobody reads leaks it: use `errgroup` and `ctx.Done()`.
- Maps are not safe for concurrent writes. `WaitGroup.Add` goes before `go`. Do not copy structs that contain a mutex.
- A nil pointer inside an interface value is not `== nil`.
- `append` may write into the caller's backing array: copy or use a full slice expression before keeping it.
- `defer` in a loop runs at function end: move the body into a function. `defer resp.Body.Close()` only after checking `err`.
- `rows.Close()` and `rows.Err()` are both required; long transactions hold pool connections.
- Loop variables are per-iteration only from Go 1.22 with a matching `go` line in go.mod.
- Unexported fields are skipped by `encoding/json`; `omitempty` drops real zero values.
### Verify
- `gofmt`, `go vet`, the repo's linter, `go test -race ./...`. Table tests with `t.Run`, `httptest` for HTTP, `t.Cleanup` for resources.
