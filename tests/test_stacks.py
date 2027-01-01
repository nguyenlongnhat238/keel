"""Every file in templates/stacks/ is complete and works. The messages are meant for someone adding their first stack."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/keel"
sys.path.insert(0, str(PLUGIN / "scripts"))
from keel.scan import detect_stacks, load_stacks  # noqa: E402

STACKS = PLUGIN / "templates/stacks"
TEXT, LIST, DICT = (str,), (list,), (dict,)
FIELDS = {"id": TEXT, "name": TEXT, "language": TEXT, "role": TEXT, "priority": (int,), "detect": DICT, "package_managers": LIST, "commands": DICT,
          "permissions": DICT, "lint_configs": LIST, "convention_hints": LIST, "lsp_plugin": (str, type(None)), "docs_hint": TEXT, "scaffold": DICT}
ROLES = ("backend", "web", "mobile", "any")
DETECT = {"files_any", "file_contains_any", "package_deps_any"}
COMMANDS = {"install", "dev", "build", "test", "lint", "format"}
BROAD = {"Bash(*)", "Bash", "Bash(sudo *)", "Bash(rm *)", "Bash(sh *)", "Bash(bash *)", "Bash(npx *)", "Bash(python *)", "Bash(python3 *)", "Bash(node *)"}


def problems(name, s):
    """What is wrong with one stack, in words. [] = fine."""
    out = [f'the field "{k}" is missing' for k in FIELDS if k not in s]
    out += [f'the field "{k}" is not known; known are {", ".join(FIELDS)}' for k in s if k not in FIELDS]
    out += [f'"{k}" should be {" or ".join(t.__name__ for t in FIELDS[k])}, not {type(v).__name__}' for k, v in s.items()
            if k in FIELDS and not isinstance(v, FIELDS[k])]
    if out:
        return out
    if s["id"] != name or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        out.append(f'"id" is "{s["id"]}" and the file is {name}.json: use the same name for both, in small letters with dashes')
    if s["role"] not in ROLES:
        out.append(f'"role" is "{s["role"]}"; use one of {", ".join(ROLES)}')
    if not 1 <= s["priority"] <= 100:
        out.append('"priority" goes from 1 to 100: 10 for a plain language, 60 to 90 for a framework. The highest match wins')
    if not s["detect"].get("files_any"):
        out.append('"detect" needs "files_any", the files that show this stack is there, e.g. ["Cargo.toml"]')
    out += [f'"detect" has "{k}"; known are {", ".join(sorted(DETECT))}' for k in s["detect"] if k not in DETECT]
    out += ['each entry of "file_contains_any" needs "file" and a list "any"' for r in s["detect"].get("file_contains_any", [])
            if not r.get("file") or not isinstance(r.get("any"), list)]
    out += [f'"commands" has "{k}"; known are {", ".join(sorted(COMMANDS))}' for k in s["commands"] if k not in COMMANDS]
    out += [f'"commands" needs "{k}"' for k in ("install", "test") if not s["commands"].get(k)]
    out += ['each entry of "package_managers" needs an "id"' for p in s["package_managers"] if not p.get("id")]
    for group in ("allow", "ask"):
        for rule in s["permissions"].get(group, []):
            if not re.fullmatch(r"Bash\(.+\)", rule):
                out.append(f'permission "{rule}" should look like Bash(cargo test *)')
            elif group == "allow" and rule in BROAD:
                out.append(f'permission "{rule}" allows nearly everything without asking')
    if len(s["convention_hints"]) < 3:
        out.append('"convention_hints" needs at least three things Claude should look up in such a project')
    if not s["docs_hint"].startswith("https://"):
        out.append('"docs_hint" is the address of the official documentation, with https://')
    if not (s["scaffold"].get("generator") or s["scaffold"].get("generators")):
        out.append('"scaffold" needs "generator" or "generators": the official command that creates a new project')
    return out


class StackFilesTest(unittest.TestCase):
    def test_every_file_is_complete(self):
        found = []
        for f in sorted(STACKS.glob("*.json")):
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
            except ValueError as e:
                found.append(f"{f.name}: not valid JSON: {e}")
                continue
            found += [f"{f.name}: {p}" for p in problems(f.stem, s)]
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_ids_are_different_and_every_stack_can_be_detected(self):
        stacks = load_stacks()
        self.assertEqual(len({s["id"] for s in stacks}), len(stacks))
        for s in stacks:
            with tempfile.TemporaryDirectory() as tmp:
                d, files = s["detect"], {}
                for p in [d["files_any"][0]] + [r["file"] for r in d.get("file_contains_any", [])[:1]]:
                    files.setdefault(p.replace("**/", "").replace("*", "x"), "")
                for r in d.get("file_contains_any", [])[:1]:
                    files[r["file"].replace("**/", "").replace("*", "x")] = r["any"][0] + "\n"
                if d.get("package_deps_any"):
                    files["package.json"] = '{"dependencies": {"%s": "1"}, "also": [%s]}' % (d["package_deps_any"][0], files.get("package.json", ""))
                for name, text in files.items():
                    p = Path(tmp) / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text or "{}", encoding="utf-8")
                self.assertIn(s["id"], [m["id"] for m in detect_stacks(Path(tmp), stacks)],
                              f'{s["id"]}: a project with {", ".join(files)} is not recognised; look at "detect"')

    def test_mistakes_are_named(self):
        good = json.loads((STACKS / "go.json").read_text(encoding="utf-8"))
        self.assertEqual(problems("go", good), [])
        for change, word in (({"role": "server"}, "use one of"), ({"detect": {"file_any": ["x"]}}, "files_any"), ({"commands": {"install": "x"}}, '"test"'),
                             ({"permissions": {"allow": ["Bash(npx *)"]}}, "without asking"), ({"priority": "80"}, "should be int"), ({"color": "red"}, "not known")):
            self.assertIn(word, " ".join(problems("go", dict(good, **change))))
        self.assertIn("same name", problems("rust", good)[0])


if __name__ == "__main__":
    unittest.main()
