### How it is done well
- `<script setup lang="ts">` with typed `defineProps`/`defineEmits`. Reusable stateful logic goes into composables (`useX`) that return refs and clean up after themselves.
- `computed` for everything derived; `watch` only for side effects. Prefer `ref` over `reactive` for values that get replaced.
- Pinia stores per domain; components read through `storeToRefs`. Server data goes through one API layer.
- Lazy-load routes; put auth checks in a global guard that reads route `meta`.
### Traps that reach production
- Destructuring a `reactive` object or a store loses reactivity: use `toRefs`/`storeToRefs`. Replacing a `reactive` variable breaks every existing reference to it.
- Mutating a prop, or an object received through one, changes the parent's state silently: emit instead.
- `v-if` together with `v-for` on one element: the `v-if` runs first and cannot see the loop variable. Filter in a `computed`.
- Watchers and listeners created after an `await` in `setup` are not bound to the component and leak: create them before, or stop them yourself.
- A `watch` on a getter that returns an object does not see nested changes without `deep`.
- DOM reads right after a state change see the old DOM: `await nextTick()`.
- `v-html` with user content is XSS. `VITE_*` variables are public.
### Verify
- `vue-tsc --noEmit` (Vite does not type-check). Component tests with Testing Library or Vue Test Utils: mount, interact, `await`, assert rendered output and emitted events.
