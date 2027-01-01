[← keel](../README.md)

# Windows and macOS

keel is tested on every change on Linux, macOS and Windows: the setup, every hook, the history and the git hooks. On Windows this covers the scripts, not a whole Claude Code session, so treat **Windows as experimental** and please [report](https://github.com/nguyenlongnhat238/keel/issues) what does not work.

## What you need on Windows

- **Git for Windows.** Claude Code runs hooks in Git Bash, and keel's hooks are written for it. Without Git Bash, Claude Code starts them in PowerShell, where they fail. Claude Code can then stop every command that the env guard and the secret scan should have checked, so you notice at once.
- **Python 3.8 or later**, from python.org or `winget install Python.Python.3.12`. The name does not matter: keel tries `python3`, `python` and `py -3`, and skips the placeholder that only opens the Microsoft Store.

WSL counts as Linux and needs nothing special.

## What is different on Windows

- Claude can use two shells, Bash and PowerShell. The env guard and the secret scan look at both. For PowerShell the guard knows the usual ways to read a file (`Get-Content`, `gc`, `type`, `cat`, `Select-String`, .NET `ReadAllText`…); it understands less of the language than it does for Bash.
- JSON values in `env` of `settings.local.json` become variables in Bash only.
- `git push`, `gh` and `glab` ask first in PowerShell too.

## macOS

File names there do not depend on upper and lower case, so `.ENV` is guarded like `.env` on every system.

If `python3` opens a window about developer tools, run `xcode-select --install` once, or install Python with Homebrew.
