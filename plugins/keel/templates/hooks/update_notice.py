#!/usr/bin/env python3
"""SessionStart hook: tell the user, not Claude, when keel or a tool it uses is behind.

At most once a day, from what the last look found, so it adds no wait to the start. The look itself runs in the
background once a day: one GET for keel's public version file on GitHub. Nothing about you or the project is sent.
Turn it off with "update_notice": {"enabled": false} in keel-hooks.json; DISABLE_UPDATES and
CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC stop the network part as well.
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402

RAW = "https://raw.githubusercontent.com/nguyenlongnhat238/keel/stable/plugins/keel/"
DAY = 24 * 3600  # `stable` above is the last release: work on main is not announced
VERSION_RE = re.compile(r"^\d+(\.\d+){1,3}$")
NO_NETWORK = ("DISABLE_UPDATES", "DISABLE_AUTOUPDATER", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")


def ver(v):
    """Comparable version, () for anything that is not one."""
    return tuple(int(x) for x in v.split(".")) if isinstance(v, str) and VERSION_RE.match(v) else ()


def clean(text, n=120):
    """Text from the network, on its way to a terminal: one line, no control characters."""
    return re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(text))).strip()[:n]


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def get(url, limit=400000):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "keel-update-check"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read(limit).decode("utf-8", "replace")


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def installed_keel(project):
    """{version, id, scope} of the keel plugin this project uses, or {}: a teammate may have the setup without the plugin."""
    best = {}
    plugins = read_json(os.path.join(config_dir(), "plugins", "installed_plugins.json")).get("plugins")
    for pid, entries in (plugins if isinstance(plugins, dict) else {}).items():
        for e in entries if pid.startswith("keel@") and isinstance(entries, list) else []:
            here = e.get("scope") in ("user", "managed") or os.path.realpath(e.get("projectPath") or "/") == os.path.realpath(project)
            if here and ver(e.get("version")) > ver(best.get("version")):
                best = {"version": e["version"], "id": pid, "scope": e.get("scope") or "user"}
    return best or synced_keel()


def synced_keel():
    """keel from Anthropic's plugin directory: Claude Code copies it from the claude.ai account and keeps no install record.
    An own installation comes first, as it does in Claude Code."""
    top, best = os.path.join(os.path.expanduser("~"), ".claude", "plugins", "synced"), {}
    for root in {top, os.path.join(config_dir(), "plugins", "synced")}:
        for depth in ("*", "*/*", "*/*/*"):
            for p in glob.glob(os.path.join(glob.escape(root), depth, ".claude-plugin", "plugin.json")):
                m = read_json(p)
                if m.get("name") == "keel" and ver(m.get("version")) > ver(best.get("version")):
                    best = {"version": m["version"], "id": "keel@synced", "scope": "synced"}
    return best


def changelog(text, newer_than=()):
    """[{version, title, changes}] of `## 1.2.3: title` sections, newest first."""
    out = []
    for part in re.split(r"(?m)^## ", text)[1:]:
        head, _, body = part.partition("\n")
        v, _, title = head.partition(":")
        if ver(v.strip()) and ver(v.strip()) > newer_than:
            out.append({"version": v.strip(), "title": clean(title), "changes": [clean(x, 300) for x in re.findall(r"(?m)^- (.+)$", body)][:12]})
    return sorted(out, key=lambda x: ver(x["version"]), reverse=True)


def latest_keel():
    v = json.loads(get(RAW + ".claude-plugin/plugin.json")).get("version")
    if not ver(v):
        raise ValueError("no version")
    return v


def graphify(project):
    """(version this keel is tested with, how to run the installed one) when the project uses the code map."""
    try:
        with open(os.path.join(project, ".claude/keel/codemap/codemap.py"), encoding="utf-8") as f:
            m = re.search(r'(?m)^TESTED_GRAPHIFY = "([\d.]+)"', f.read())
    except OSError:
        return None, None
    import shutil
    exe = shutil.which("graphify") or os.path.expanduser("~/.local/bin/graphify" + (".exe" if os.name == "nt" else ""))
    return (m.group(1) if m else None), (exe if os.access(exe, os.X_OK) else None)


def graphify_version(exe):
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\d+(\.\d+){1,3}", out)
    return m.group(0) if m else None


def cache_file(project):
    return os.path.join(lib.cache_dir(project), "updates.json")


def write_cache(project, **changes):
    path = cache_file(project)
    data = dict(read_json(path), **changes)
    tmp = "%s.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def look(project):
    """The background part."""
    try:
        v = latest_keel()
    except Exception:  # offline, proxy, GitHub down: say nothing, try again in an hour
        return write_cache(project, checked=time.time() - DAY + 3600)
    title = ""
    if ver(v) > ver(installed_keel(project).get("version")):
        try:
            title = next((c["title"] for c in changelog(get(RAW + "CHANGELOG.md")) if c["version"] == v), "")
        except Exception:
            pass
    write_cache(project, checked=time.time(), keel=v, title=title)


def notices(cfg, project, cache):
    out = []
    mine = installed_keel(project).get("version")
    new = cache.get("keel")
    if mine and ver(new) > ver(mine):
        title = clean(cache.get("title") or "")
        out.append(lib.t(cfg, "up_keel", new=new, old=mine, title=": " + title if title else ""))
    setup = read_json(os.path.join(project, ".claude/keel/setup/state.json")).get("template_version")
    if mine and ver(setup) and ver(mine) > ver(setup):
        out.append(lib.t(cfg, "up_setup", old=setup, new=mine))
    elif mine and ver(setup) > ver(mine) and not out:
        out.append(lib.t(cfg, "up_behind", new=setup, old=mine))
    tested, exe = graphify(project)
    if tested and exe:
        have = graphify_version(exe)
        if ver(have) and ver(have) < ver(tested):
            out.append(lib.t(cfg, "up_graphify", old=have, new=tested))
    return out


def main():
    try:
        project = lib.project_dir()
        if "--look" in sys.argv:
            look(project)
            return 0
        cfg = lib.load_config(project)
        try:
            data = json.load(sys.stdin) or {}
        except ValueError:
            data = {}
        if not cfg["update_notice"].get("enabled", True) or data.get("source", "startup") != "startup":
            return 0
        lib.drop_forwarders(project)
        cache, today = read_json(cache_file(project)), time.strftime("%Y-%m-%d")
        if cache.get("shown") != today:
            lines = notices(cfg, project, cache)
            if lines:
                print(json.dumps({"systemMessage": "\n".join(["\033[1;33m⬆ keel\033[0m"] + ["  " + x for x in lines])}))
                write_cache(project, shown=today)
        checked = cache.get("checked")
        if not any(os.environ.get(k) for k in NO_NETWORK) and not (isinstance(checked, (int, float)) and 0 <= time.time() - checked < DAY):
            kw = {"creationflags": 0x00000008} if os.name == "nt" else {"start_new_session": True}
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "--look"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd=project, env=dict(os.environ, CLAUDE_PROJECT_DIR=project), **kw)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
