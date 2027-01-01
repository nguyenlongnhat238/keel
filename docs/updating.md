[← keel](../README.md)

# Updating keel

How to update the plugin, and then the projects that were set up with it.

```
/keel:update            # shows what is new and updates what you pick
/keel:update check      # only shows it
```

It covers keel itself, `graphify`, `gitleaks` and the skills you imported from other plugins, with what changed in each. An update of `graphify` is tried on a small sample first and goes back to the old version if the code map no longer works with it. The skills bundled with keel are updated by a new keel version.

Without the command (from a version before 0.13.1, which does not have it), run both lines in a shell, then `/reload-plugins` in an open session. The first line alone only refreshes the list of versions:

```bash
claude plugin marketplace update keel
claude plugin update keel@keel
```

If you installed keel from Anthropic's plugin directory, Claude Code updates it by itself when it starts; the directory can be some days behind the releases here.

After a new keel version, run `/keel:setup` in each project: it goes straight to the new questions and shows the changed files. A project set up with 0.12 or older also gets its keel folders moved into `.claude/keel/`; your own files stay where they are, and the whole step can be undone with `/keel:setup-reset --restore <timestamp>`. Teams that commit `.claude/` should update the plugin together: an older keel does not find the answers in the new place.

## Notice of a new version

If you keep *Update notice* in the hooks question, a line appears at the start of a session when a newer keel exists, with its headline, or when the project was set up with another version. You see it, Claude does not, so it costs no tokens. For this it reads two public files of this repository on GitHub, in the background and at most once a day; nothing about you or the project is sent. Turn it off with `"update_notice": {"enabled": false}` in `.claude/keel/hooks/keel-hooks.json`; `DISABLE_AUTOUPDATER` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` stop the download too.
