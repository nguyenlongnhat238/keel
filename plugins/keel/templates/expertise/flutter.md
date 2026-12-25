### How it is done well
- Follow the repo's state management (Bloc, Riverpod, Provider) and its layers: widgets → state holder → repository → data source. Widgets hold no business logic and call no API.
- Small widgets as classes with `const` constructors, not helper methods that return widgets. Long lists use `ListView.builder` or slivers.
- Model every screen's states explicitly: loading, data, empty, error (sealed classes with an exhaustive `switch`).
- Theme and text come from `Theme.of(context)` and the localisation files; layouts survive large text, small screens and the keyboard.
- Generated code (`build_runner`): regenerate after changing annotated classes and commit it only if the repo does.
### Traps that reach production
- Using `context` after an `await` needs `if (!context.mounted) return;`; `setState` after dispose throws.
- Controllers, focus nodes, subscriptions, timers and animations must be disposed.
- Creating a `Future` or `Stream` inside `build` restarts it on every rebuild: create it in state.
- "Unbounded height" comes from a scrollable inside a `Column`: use `Expanded`. `shrinkWrap: true` on long lists defeats lazy building.
- Heavy parsing on the UI isolate drops frames: `compute` or an isolate.
- Missing or unstable keys mix up state when list items move.
- Secrets in Dart code or assets can be extracted from the app; store tokens in secure storage, not SharedPreferences.
- Platform work is part of the change: iOS usage strings, Android permissions, minimum SDK versions.
### Verify
- `dart format`, `flutter analyze`, unit tests for state holders, and widget tests with `pumpWidget`/`pump`, faking the repository. `pumpAndSettle` never ends with an infinite animation.
