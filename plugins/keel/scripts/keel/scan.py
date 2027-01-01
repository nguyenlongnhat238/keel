"""Read-only project scan: repos, stacks, docker, CI, remotes, env files, existing Claude config."""
import configparser
import functools
import glob
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import docsrc, gitdetect, legacy
from .state import load_answers, setup_dir
from .util import TEMPLATES, read_json, read_text, rel_path, slug_id

SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", ".venv", "venv", "__pycache__", "target",
             ".claude", ".idea", ".vscode", ".next", ".nuxt", "coverage", ".cache", ".gradle", "bin", "obj",
             ".dart_tool", ".pytest_cache", ".mypy_cache", ".tox", "Pods"}
MAX_DEPTH = 3
WORKSPACE_MARKERS = ["pnpm-workspace.yaml", "nx.json", "turbo.json", "lerna.json", "go.work", "rush.json"]
CI_MARKERS = {".github/workflows": "github-actions", ".gitlab-ci.yml": "gitlab-ci", "Jenkinsfile": "jenkins",
              "bitbucket-pipelines.yml": "bitbucket", "azure-pipelines.yml": "azure", ".circleci": "circleci"}
DOCKER_GLOBS = ["Dockerfile", "Dockerfile.*", "*.Dockerfile", "docker-compose*.yml", "docker-compose*.yaml",
                "compose.yml", "compose.yaml", "compose.*.yml", "compose.*.yaml"]
TOOLS = ["git", "gh", "glab", "gitleaks", "docker", "node", "npx", "pnpm", "yarn", "bun", "uv", "go",
         "java", "dotnet", "composer", "flutter", "python3", "py"]


@functools.lru_cache(maxsize=None)
def load_stacks():
    """The stack files, read once. They are shared: do not change them."""
    return tuple(read_json(f) for f in sorted((TEMPLATES / "stacks").glob("*.json")))


def _git(path, *args):
    if not shutil.which("git"):
        return None
    try:
        r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _host_kind(url):
    if not url:
        return None, None
    m = re.match(r"^(?:[\w+]+://)?(?:[^@/]+@)?([^:/]+)[:/]", url)
    host = m.group(1).lower() if m else None
    if not host:
        return None, None
    if "github" in host:
        return host, "github"
    if "gitlab" in host:
        return host, "gitlab"
    if "bitbucket" in host:
        return host, "bitbucket"
    if "azure" in host or "visualstudio" in host:
        return host, "azure"
    return host, "other"


def _first_glob(base, pattern):
    hits = sorted(glob.glob(str(base / pattern)))
    return hits[0] if hits else None


def _pkg_deps(repo):
    data = read_json_safe(repo / "package.json")
    if not isinstance(data, dict):
        return set(), {}
    deps = set((data.get("dependencies") or {}).keys()) | set((data.get("devDependencies") or {}).keys())
    return deps, data.get("scripts") or {}


def read_json_safe(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def detect_stacks(repo, stacks):
    deps, _ = _pkg_deps(repo)
    matched = []
    for st in stacks:
        d = st.get("detect", {})
        if not any(_first_glob(repo, p) for p in d.get("files_any", [])):
            continue
        if d.get("package_deps_any") and not deps.intersection(d["package_deps_any"]):
            continue
        fca = d.get("file_contains_any")
        if fca:
            ok = False
            for rule in fca:
                for hit in sorted(glob.glob(str(repo / rule["file"]))):
                    txt = (read_text(hit) or "").lower()
                    if any(s.lower() in txt for s in rule["any"]):
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                continue
        matched.append(st)
    matched.sort(key=lambda s: -s.get("priority", 0))
    return matched


GENERIC = 10  # priority of the stacks that only name a language ("Python (generic)", "Node.js")
NOT_CODE_DIRS = SKIP_DIRS | {"docs", "doc", "documentation", "env", "vendors", "third_party"}


def find_code(repo, stacks):
    """(folders with the code, stacks matched there, candidates when sub-folders hold different stacks).

    The repo root decides. Without a match there, or with nothing but Python requirements, one level of folders is searched."""
    root = detect_stacks(repo, stacks)
    generic_python = root and root[0]["language"] == "python" and root[0].get("priority", 0) <= GENERIC
    if root and not generic_python:
        return ["."], root, []
    found = []
    for e in sorted(os.scandir(repo), key=lambda e: e.name):
        if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in NOT_CODE_DIRS and not (Path(e.path) / ".git").exists():
            hits = detect_stacks(Path(e.path), stacks)
            if hits:
                found.append((e.name, hits))
    exact = {h[0]["language"] for _, h in found if h[0].get("priority", 0) > GENERIC}
    found = [(d, h) for d, h in found if h[0].get("priority", 0) > GENERIC or h[0]["language"] not in exact]
    if generic_python:
        found = [(d, h) for d, h in found if h[0]["language"] == "python" and h[0].get("priority", 0) > GENERIC]
    ids = list(dict.fromkeys(h[0]["id"] for _, h in found))
    if len(ids) == 1:
        return [d for d, _ in found], found[0][1], []
    if generic_python:
        return ["."], root, []
    return ["."], [], [{"stack": h[0]["id"], "dir": d} for d, h in found]


def declared_stack(text, stacks):
    """The stack a user named by id or name; None for "none" and for one keel has no profile of."""
    t = str(text).strip().lower()
    return next((s for s in stacks if t in (s["id"], s["name"].lower())), None)


SOURCE_EXT = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".vue": "typescript", ".go": "go", ".java": "java",
              ".kt": "java", ".cs": "csharp", ".php": "php", ".dart": "dart"}


def _main_language(repo):
    count = {}
    for dp, dns, fns in os.walk(repo):
        deep = len(Path(dp).relative_to(repo).parts) >= 3
        dns[:] = [] if deep else [d for d in dns if d not in NOT_CODE_DIRS and not d.startswith(".")]
        for f in fns:
            lang = SOURCE_EXT.get(os.path.splitext(f)[1].lower())
            count[lang] = count.get(lang, 0) + 1 if lang else 0
    count.pop(None, None)
    return max(count, key=count.get) if count else None


def stack_choices(repo, candidates, stacks):
    """What to offer when no stack was recognised: the candidates, else the stacks of the main source language."""
    if candidates:
        return candidates[:3]
    lang = _main_language(repo)
    same = sorted((s for s in stacks if s["language"] == lang), key=lambda s: -s.get("priority", 0)) if lang else []
    return [{"stack": s["id"], "dir": "."} for s in same[:3]]


def _requirements(folder):
    names = sorted(folder.glob("requirements*.txt"), key=lambda p: (p.name != "requirements.txt", p.name))
    names += sorted((folder / "requirements").glob("*.txt"), key=lambda p: (p.stem not in ("dev", "local"), p.name))
    return names


def detect_pm(repo, stack):
    for pm in stack.get("package_managers", []):
        lf = pm.get("lockfile")
        if lf and _first_glob(repo, lf):
            return pm["id"]
    if stack.get("language") == "python":
        pyproject = read_text(repo / "pyproject.toml")
        if "[tool.poetry]" in (pyproject or ""):
            return "poetry"
        return "pip" if _requirements(repo) else "uv" if pyproject is not None else None
    pms = stack.get("package_managers") or []
    return pms[0]["id"] if pms else None


def pmx(pm):
    return {"pnpm": "pnpm dlx", "yarn": "yarn dlx", "bun": "bunx"}.get(pm, "npx")


def fill(cmd, pm):
    if cmd is None:
        return None
    return cmd.replace("{{pm}}", pm or "").replace("{{pmx}}", pmx(pm))


# the default test script of `npm init`: it runs nothing, and with `exit 0` it even looks like a passing test
PLACEHOLDER = re.compile(r"""^\s*echo\s+[\\"']*[^"'&|;]*\bno tests? specified\b[^"'&|;]*[\\"']*\s*(?:(?:&&|;)\s*exit\s+\d+)?\s*$""", re.I)


def package_scripts(repo):
    return {k: v for k, v in _pkg_deps(repo)[1].items() if not PLACEHOLDER.match(str(v))}


def in_dir(folder, cmd):
    return f"cd {shlex.quote(folder)} && {cmd}" if cmd and folder != "." else cmd


def python_commands(repo, sub, stack):
    """(package manager, commands) from what is really there: no `uv run` without uv, no pytest or ruff that nobody
    installed. The requirements may be next to the code in `sub`, or at the repo root."""
    from .facts import _deps  # late: facts imports this module
    home = sub if (repo / sub / "pyproject.toml").is_file() or _requirements(repo / sub) else "."
    pm, places = detect_pm(repo / home, stack), [repo / d for d in dict.fromkeys([sub, "."])]
    deps = set().union(*map(_deps, places))
    conf = {f: "\n".join(read_text(p / f) or "" for p in places)
            for f in ("pyproject.toml", "setup.cfg", "tox.ini", ".pre-commit-config.yaml")}

    def has(tool, *files):
        return (tool in deps or any(d.startswith(tool + "-") for d in deps) or f"[tool.{tool}" in conf["pyproject.toml"]
                or any((p / f).is_file() for p in places for f in files))
    run = {"uv": "uv run ", "poetry": "poetry run "}.get(pm, "")
    req = _requirements(repo / home)
    pytest = has("pytest", "pytest.ini", "conftest.py") or "[tool:pytest]" in conf["setup.cfg"] or "[pytest]" in conf["tox.ini"]
    ruff = has("ruff", "ruff.toml", ".ruff.toml") or "ruff" in conf[".pre-commit-config.yaml"]
    dev = (stack.get("commands") or {}).get("dev")
    install = {"uv": "uv sync", "poetry": "poetry install"}.get(pm) or (
        f"pip install -r {req[0].relative_to(repo / home).as_posix()}" if req else None)
    cmds = {"dev": dev and dev.replace("uv run ", run, 1),
            "build": f"{pm} build" if pm in ("uv", "poetry") and "[build-system]" in conf["pyproject.toml"] and stack["id"] == "python" else None,
            "test": run + "pytest" if pytest else run + "python manage.py test" if stack["id"] == "django" else None,
            "lint": run + "ruff check ." if ruff else run + "flake8" if has("flake8", ".flake8") else None,
            "format": run + "ruff format ." if ruff else run + "black ." if has("black") else None}
    cmds = {"install": in_dir(home, install), **{k: in_dir(sub, v) for k, v in cmds.items()}}
    return pm, {k: v for k, v in cmds.items() if v}


def repo_commands(repo, stack, pm):
    cmds = {}
    if stack:
        for k, v in (stack.get("commands") or {}).items():
            cmds[k] = fill(v, pm)
    scripts = package_scripts(repo)
    if _pkg_deps(repo)[1]:
        runner = pm or "npm"
        for k in ("dev", "build", "test", "lint", "format"):
            if k in scripts:
                cmds[k] = f"{runner} test" if k == "test" else f"{runner} run {k}"
            else:
                cmds[k] = None  # package.json is the source of truth for JS scripts
    return {k: v for k, v in cmds.items() if v}


def _remote(repo):
    url = _git(repo, "remote", "get-url", "origin")
    if url is None:
        cfg = repo / ".git" / "config"
        if cfg.is_file():
            cp = configparser.ConfigParser(strict=False)
            try:
                cp.read(cfg, encoding="utf-8")
                url = cp.get('remote "origin"', "url", fallback=None)
            except configparser.Error:
                url = None
    # never leak credentials embedded in URLs
    if url:
        url = re.sub(r"//[^@/]+@", "//", url)
    return url


def remote_branches(repo):
    """{branch: ["origin/branch", ...]} as of the last fetch; origin first. A remote's name may itself contain a slash."""
    names = sorted((_git(repo, "remote") or "").split(), key=lambda r: (r != "origin", r))
    refs = (_git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes") or "").split()
    out = {}
    for name in names:
        head = f"refs/remotes/{name}/"
        for ref in refs:
            if ref.startswith(head) and ref != head + "HEAD":
                out.setdefault(ref[len(head):], []).append(f"{name}/{ref[len(head):]}")
    return out


NOT_CODE = re.compile(r"^(readme|license|licence|changelog|contributing|code_of_conduct|security|notice|authors)(\..*)?$"
                      r"|^\.(git|gitignore|gitattributes|gitmodules|editorconfig|github|gitlab|gitlab-ci\.yml|vscode|idea"
                      r"|claude|DS_Store|mcp\.json)$|^(docs?|\.claude(\.bk.*)?|CLAUDE(\.local)?\.md|AGENTS\.md)$", re.I)


def has_code(path):
    """False for a repo that holds only README/LICENSE/docs/CI files: there is nothing to derive conventions from."""
    try:
        return any(not NOT_CODE.match(e.name) for e in os.scandir(path))
    except OSError:
        return False


def stack_info(path, stacks, declared=None, code_dir=None):
    """Everything that follows from the stack. `declared` and `code_dir` are the user's own words and win over detection."""
    dirs, matched, candidates = find_code(path, stacks)
    found = matched[0] if matched else None
    choices = [] if found else stack_choices(path, candidates, stacks)
    label = None
    if declared:
        st = declared_stack(declared, stacks)
        if not st and str(declared).strip().lower() != "none":
            label = str(declared).strip()  # no profile for it: shown in the documents, nothing is derived from it
        if not st or not found or st["id"] != found["id"]:
            dirs = [c["dir"] for c in candidates if st and c["stack"] == st["id"]] or ["."]
        matched = [st] if st else []
    if code_dir and (path / code_dir).is_dir() and not rel_path((path / code_dir).resolve(), path.resolve()).startswith(".."):
        dirs = [Path(os.path.normpath(code_dir)).as_posix()]
    primary, lint = matched[0] if matched else None, []
    if primary and primary["language"] == "python":
        pm, cmds = python_commands(path, dirs[0], primary)
    else:
        pm = detect_pm(path / dirs[0], primary) if primary else None
        cmds = {k: in_dir(dirs[0], v) for k, v in repo_commands(path / dirs[0], primary, pm).items()}
    if len(dirs) > 1:  # several folders with the same stack: which one a command is for cannot be told
        cmds = {}
    for g in primary.get("lint_configs", []) if primary else []:
        for d in dict.fromkeys([".", *dirs]):
            lint += [os.path.basename(h) for h in glob.glob(str(path / d / g))]
    return {
        "stack": primary["id"] if primary else None,
        "stack_name": primary["name"] if primary else label,
        "language": primary.get("language") if primary else None,
        "role_hint": primary.get("role") if primary else None,
        "stacks_matched": [s["id"] for s in matched],
        "code_dir": dirs[0] if len(dirs) == 1 else ".",
        "code_dirs": dirs,
        "stack_candidates": candidates,
        "stack_choices": choices,
        "has_code": bool(primary) or has_code(path),
        "package_manager": pm,
        "commands": cmds,
        "lint_configs": sorted(set(lint)),
    }


def scan_repo(root, path, stacks, kind):
    rel = rel_path(path, root)
    name = Path(path).name if rel != "." else Path(root).name
    url = _remote(path)
    host, host_kind = _host_kind(url)
    branches = (_git(path, "branch", "--format=%(refname:short)") or "").split()
    return {
        "id": slug_id(name if rel != "." else "root"),
        "name": name,
        "path": rel,
        "git_kind": kind,
        **stack_info(path, stacks),
        "workspace": [m for m in WORKSPACE_MARKERS if (path / m).exists()],
        "remote_url": url,
        "remote_host": host,
        "remote_kind": host_kind,
        "branches": branches,
        "remote_branches": remote_branches(path),
        "current_branch": _git(path, "rev-parse", "--abbrev-ref", "HEAD"),
        "has_commits": _git(path, "rev-parse", "--verify", "HEAD") is not None,
        "git_user_local": bool(_git(path, "config", "--local", "user.email")),
        "has_readme": any((path / n).exists() for n in ("README.md", "README", "readme.md", "README.rst")),
        "submodules": _submodules(path),
        "git_conventions": gitdetect.detect_repo(_git, path),
    }


def _submodules(path):
    gm = path / ".gitmodules"
    if not gm.is_file():
        return []
    return re.findall(r"^\s*path\s*=\s*(.+?)\s*$", read_text(gm) or "", re.M)


def find_repos(root):
    """Return list of (path, kind). kind: dir (normal) | file (worktree/submodule)."""
    root = Path(root)
    root_is_repo = (root / ".git").exists()
    repos, nested = [], []
    if root_is_repo:
        repos.append((root, "dir" if (root / ".git").is_dir() else "file"))

    def walk(d, depth):
        if depth > MAX_DEPTH:
            return
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if not e.is_dir(follow_symlinks=False) or e.name in SKIP_DIRS:
                continue
            p = Path(e.path)
            git = p / ".git"
            if git.exists():
                item = (p, "dir" if git.is_dir() else "file")
                # root is a repo -> inner repos are nested/submodules, reported separately
                (nested if root_is_repo else repos).append(item)
                continue  # never descend into a repo
            walk(p, depth + 1)

    walk(root, 1)
    return repos, nested


def _docker(root, repo_paths):
    files = []
    for base in [Path(root)] + [Path(root) / p for p in repo_paths if p != "."]:
        for g in DOCKER_GLOBS:
            for h in glob.glob(str(base / g)):
                files.append(rel_path(h, root))
    files = sorted(set(files))
    services = []
    for f in files:
        if "compose" in os.path.basename(f):
            txt = read_text(Path(root) / f) or ""
            m = re.search(r"^services:\s*\n((?:[ \t]+.*\n?|\s*\n)*)", txt, re.M)
            if m:
                services += re.findall(r"^[ ]{2}([A-Za-z0-9_.-]+):", m.group(1), re.M)
    return {"present": bool(files), "files": files, "services": sorted(set(services))}


def _ci(root, repo_paths):
    out = []
    for base in ["."] + [p for p in repo_paths if p != "."]:
        for marker, kind in CI_MARKERS.items():
            if (Path(root) / base / marker).exists():
                out.append({"repo": base, "kind": kind})
    return out


def _env_files(root):
    out = []
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = rel_path(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS] if depth < 4 else []
        for fn in filenames:
            if fn == ".env" or fn.startswith(".env.") or fn.endswith(".env"):
                out.append(os.path.normpath(os.path.join(rel, fn)))
    return sorted(out)


def _existing(root):
    root = Path(root)
    c = root / ".claude"

    def names(sub, pattern):
        d = c / sub
        if not d.is_dir():
            return []
        return sorted(p.stem if p.is_file() else p.name for p in d.glob(pattern))

    return {
        "claude_dir": c.is_dir(),
        "claude_md": (root / "CLAUDE.md").is_file(),
        "settings": (c / "settings.json").is_file(),
        "settings_local": (c / "settings.local.json").is_file(),
        "mcp_json": (root / ".mcp.json").is_file(),
        "agents": names("agents", "*.md"),
        "skills": names("skills", "*"),
        "commands": names("commands", "*.md"),
        "setup_state": (setup_dir(root) / "state.json").is_file(),
    }


def _legacy(root, repos):
    state = read_json(setup_dir(root) / "state.json") or {}
    answers = read_json(setup_dir(root) / "answers.json") or {}
    extra = (answers.get("values") or {}).get("legacy.paths") or ""
    extra = [x.strip() for x in re.split(r"[\n,;]+", extra) if x.strip()] if isinstance(extra, str) else extra
    sources = legacy.find_sources(root, repos, extra, (state.get("files") or {}).keys())
    sm = legacy.summary(None, sources)
    return {"legacy_found": sm["found"], "legacy": dict(sm, sources=sources)}


def _docs(root, repos):
    items = docsrc.inventory(root, repos)
    sm = docsrc.summary(items, root)
    return {"docs_found": sm["found"], "docs_outside": bool(sm["outside_repo_dirs"]), "docs": dict(sm, items=items)}


def python_cmd():
    """The command that starts Python here. On Windows `python3` can be a link to the Microsoft Store that runs nothing."""
    if platform.system() == "Windows":
        for c in ("python3", "python", "py -3"):
            try:
                if shutil.which(c.split()[0]) and subprocess.run(c.split() + ["-c", ""], capture_output=True, timeout=20).returncode == 0:
                    return c
            except (OSError, subprocess.SubprocessError):
                pass
    return "python3"


def _locale_lang():
    """Two-letter language of the user's locale (only used to pre-select the setup language)."""
    for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = os.environ.get(k, "")
        m = re.match(r"^([a-z]{2})(?:[_.@:-]|$)", v.lower())
        if m and v not in ("C", "POSIX"):
            return m.group(1)
    return "en"


def scan(root):
    root = Path(root).resolve()
    stacks = load_stacks()
    repos_raw, nested = find_repos(root)
    repos = [scan_repo(root, p, stacks, k) for p, k in repos_raw]
    # de-duplicate ids
    seen = {}
    for r in repos:
        if r["id"] in seen:
            seen[r["id"]] += 1
            r["id"] = f'{r["id"]}_{seen[r["id"]]}'
        else:
            seen[r["id"]] = 1
    said = load_answers(root)["values"]  # a stack the user declared wins, for everything that reads the scan
    for r in repos:
        stack, code_dir = said.get(f"repos.{r['id']}.stack"), said.get(f"repos.{r['id']}.code_dir")
        if stack or code_dir:
            r.update(stack_info(root / r["path"], stacks, stack, code_dir))
    nested_info = [rel_path(p, root) for p, _ in nested]
    entries = [e for e in os.listdir(root) if not e.startswith(".")] if root.is_dir() else []
    has_code = any(r["stack"] for r in repos) or any(
        (root / m).exists() for m in ("package.json", "go.mod", "pyproject.toml", "pom.xml", "composer.json"))
    from .experts import has_database  # late: facts imports this module
    from .facts import has_api_spec
    docker = _docker(root, [r["path"] for r in repos])
    remote_kinds = sorted({r["remote_kind"] for r in repos if r["remote_kind"]})
    return {
        "root": str(root),
        "root_name": root.name,
        "root_is_git": (root / ".git").exists(),
        "locale_lang": _locale_lang(),
        "empty": len([e for e in entries if e not in ("docs", "CLAUDE.md")]) == 0,
        "has_code": has_code,
        "has_readme": any((root / n).exists() for n in ("README.md", "README")) or any(r["has_readme"] for r in repos),
        "repos": repos,
        "repo_count": len(repos),
        "code_repo_count": sum(1 for r in repos if r.get("has_code")),
        "nested_repos": nested_info,
        "docker": docker,
        "has_database": has_database(root, repos, docker["files"]),
        "has_api_spec": has_api_spec(root, repos),
        "ci": _ci(root, [r["path"] for r in repos]),
        "env_files": _env_files(root),
        "remote_kinds": remote_kinds,
        "git_detected": gitdetect.aggregate({r["id"]: r.get("git_conventions") or {} for r in repos}),
        "existing": _existing(root),
        **_legacy(root, repos),
        **_docs(root, repos),
        "tools": {t: bool(shutil.which(t)) for t in TOOLS},
        "platform": platform.system(),
        "python_cmd": python_cmd(),
        "windows": platform.system() == "Windows",
    }
