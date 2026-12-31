"""answers.json / state.json persistence."""
from pathlib import Path

from .util import SETUP_DIR, iso, plugin_version, read_json, write_json


OLD_SETUP_DIR = ".claude/setup"  # up to 0.12; `apply` moves it
SETUP_FILES = ("answers.json", "state.json")


def setup_dir(root):
    new, old = Path(root) / SETUP_DIR, Path(root) / OLD_SETUP_DIR

    def used(d):
        return any((d / n).is_file() for n in SETUP_FILES)

    return old if used(old) and not used(new) else new


def load_answers(root):
    data = read_json(setup_dir(root) / "answers.json", None) or {}
    data.setdefault("schema_version", 1)
    data.setdefault("lang", None)
    data.setdefault("values", {})
    data.setdefault("asked", {})
    data.setdefault("offered", {})
    data.setdefault("answered_with", {})
    data.setdefault("custom", {})
    data.setdefault("notes", {})
    data.setdefault("defaults_used", [])
    return data


def save_answers(root, data):
    data["updated_at"] = iso()
    write_json(setup_dir(root) / "answers.json", data)


def load_state(root):
    data = read_json(setup_dir(root) / "state.json", None) or {}
    data.setdefault("keel_version", plugin_version())
    data.setdefault("template_version", None)
    data.setdefault("created_at", iso())
    data.setdefault("phases", {})
    data.setdefault("files", {})
    data.setdefault("contributions", {})
    data.setdefault("generated", {})  # JSON files as last generated: what is missing now was removed by the user
    data.setdefault("git_config", [])
    data.setdefault("backups", [])
    return data


def save_state(root, data):
    data["updated_at"] = iso()
    write_json(setup_dir(root) / "state.json", data)


def was_applied(root):
    """Has keel written its files here? Answers alone (state_exists) do not count: `.claude/` is still the user's own."""
    st = load_state(root)
    return bool(st["files"] or st.get("last_apply"))


def state_exists(root):
    return (setup_dir(root) / "state.json").is_file()
