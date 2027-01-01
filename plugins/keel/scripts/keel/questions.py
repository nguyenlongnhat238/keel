"""Question bank: expansion, readiness, AskUserQuestion payloads, answer mapping, phase status."""
import copy
import functools
import re

from .experts import options as agent_options
from .experts import project_roles
from .scan import load_stacks
from .state import load_answers, load_state, save_answers, save_state
from .util import QUESTIONS, L, eval_when, iso, plugin_version, read_json, unflatten

HEADER_MAX = 12
OPT_MAX = 4
BATCH_MAX = 4
ROLE_NAMES = {"backend": "backend", "web": "frontend", "mobile": "mobile", "shared": "shared"}


class SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


@functools.lru_cache(maxsize=None)
def load_bank():
    """The question bank, read once. It is shared: do not change it."""
    return read_json(QUESTIONS / "bank.json")


def phase_ids(bank=None):
    bank = bank or load_bank()
    return [p["id"] for p in bank["phases"]]


def get_phase(bank, pid):
    for p in bank["phases"]:
        if p["id"] == pid:
            return p
    raise SystemExit(f"unknown phase {pid}; valid: {', '.join(phase_ids(bank))}")


def ctx_for(scan, answers, item=None):
    vals = answers["values"]
    ctx = {"scan": scan, "_flat": vals, "a": unflatten(vals), "stacks": {s["id"]: s for s in load_stacks()}}
    if item is not None:
        ctx["item"] = item
    return ctx


def _subst(obj, mapping):
    if isinstance(obj, str):
        for k, v in mapping.items():
            obj = obj.replace("{" + k + "}", str(v))
        return obj
    if isinstance(obj, list):
        return [_subst(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: _subst(v, mapping) for k, v in obj.items()}
    return obj


def _commands_str(cmds):
    if not cmds:
        return "—"
    return " · ".join(f"{k}: `{v}`" for k, v in cmds.items() if k in ("build", "test", "lint", "format"))


def expand(phase, scan, answers):
    """Yield (question, item) with per-item substitution applied."""
    out = []
    for q in phase["questions"]:
        if q.get("first_run") and not answers["asked"].get(q["id"]) and set(answers["asked"]) - {"Q1"}:
            continue  # about how to do the first setup: too late once other answers are in
        per = q.get("per")
        if not per:
            out.append((copy.deepcopy(q), None))
            continue
        items = []
        if per == "repo":
            items = scan.get("repos", [])
        elif per == "scaffold_role":
            short = {"backend": "BE", "web": "FE", "mobile": "Mob", "shared": "Lib"}
            for role in answers["values"].get("scaffold.roles") or []:
                items.append({"id": role, "name": role, "role": role, "path": role, "short": short.get(role, role[:4])})
        for it in items:
            qq = _subst(copy.deepcopy(q), {"id": it["id"]})
            qq["id"] = f'{q["id"]}@{it["id"]}'
            qq["_item"] = it
            out.append((qq, it))
    return out


def _referenced_answer_keys(when):
    keys = []
    for c in when or []:
        if isinstance(c, dict) and "any" in c:
            continue  # handled in is_ready: an any-block waits only while it is still false
        if isinstance(c, list) and isinstance(c[0], str) and c[0].startswith("a."):
            keys.append(c[0][2:])
    return keys


def is_ready(q, ctx, answers):
    for k in _referenced_answer_keys(q.get("when")):
        if k not in answers["values"]:
            return False
    rest = []
    for c in q.get("when") or []:
        if isinstance(c, dict) and "any" in c:
            # a clause on an unanswered question is unknown, not true/false:
            # the block is ready once a known clause holds, or once nothing is unknown
            known = [x for x in c["any"] if all(k in answers["values"] for k in _referenced_answer_keys([x]))]
            if known and eval_when(ctx, [{"any": known}]):
                continue
            return False  # either false for good, or waiting on an unanswered question
        rest.append(c)
    return eval_when(ctx, rest)


# ------------------------------------------------------------------ options
LANGS = [  # display order; the first four are shown, the rest are typed under Other
    ("python", "Python", ["python", "py", "django", "fastapi", "flask"]),
    ("typescript", "Node.js (TypeScript)", ["node", "nodejs", "node.js", "javascript", "js", "ts", "typescript", "express", "nestjs"]),
    ("java", "Java / Kotlin", ["java", "kotlin", "spring", "spring boot"]),
    ("go", "Go", ["go", "golang"]),
    ("csharp", ".NET (C#)", [".net", "dotnet", "c#", "csharp", "asp.net"]),
    ("php", "PHP", ["php", "laravel"]),
    ("dart", "Dart", ["dart", "flutter"]),
]


def _role_pool(ctx, role):
    stacks = list(ctx["stacks"].values())
    pool = [s for s in stacks if s.get("role") in (role, "any") and s.get("priority", 0) > 10]
    if role == "shared":
        pool = [s for s in stacks if s.get("role") == "any"]
    return sorted(pool, key=lambda s: -s.get("priority", 0))


def _lang_options(ctx, item):
    have = {s.get("language") for s in _role_pool(ctx, item.get("role"))}
    out = []
    for lid, label, aliases in LANGS:
        if lid in have:
            names = ", ".join(s["name"] for s in _role_pool(ctx, item.get("role")) if s.get("language") == lid)
            out.append({"value": lid, "label": label, "desc": names, "aliases": aliases})
    return out


def _stack_options(ctx, item, lang):
    pool = _role_pool(ctx, item.get("role"))
    chosen = ctx["_flat"].get(f'scaffold.{item.get("id")}.lang')
    if chosen and any(s.get("language") == chosen for s in pool):
        pool = [s for s in pool if s.get("language") == chosen]
    return [{"value": s["id"], "label": s["name"], "aliases": [s["id"], s["name"].lower()],
             "desc": f'{s["language"]} · ' + (s["scaffold"].get("notes") or "")} for s in pool]


def _stack_field(ctx, q, item, field):
    stack_id = ctx["_flat"].get(f'scaffold.{item["id"]}.stack')
    st = ctx["stacks"].get(stack_id)
    if not st:
        return []
    cur = st
    for part in field.split("."):
        cur = cur.get(part, []) if isinstance(cur, dict) else []
    opts = []
    for v in cur:
        if isinstance(v, dict):
            opts.append({"value": v["id"], "label": v.get("label") or v["id"], "desc": v.get("desc") or v.get("lockfile") or "",
                         "default": bool(v.get("default"))})
        else:
            clean = re.sub(r"\s*\(Recommended\)\s*$", "", v)
            opts.append({"value": clean, "label": clean, "desc": ""})
    return opts


def _plugin_options(ctx, lang):
    scan = ctx["scan"]
    lsp = set()
    for r in scan.get("repos", []):
        p = ctx["stacks"].get(r.get("stack"), {}).get("lsp_plugin")
        if p:
            lsp.add(p)
    for k, v in ctx["_flat"].items():
        if k.startswith("scaffold.") and k.endswith(".stack"):
            p = ctx["stacks"].get(v, {}).get("lsp_plugin")
            if p:
                lsp.add(p)
    opts = [
        {"value": "superpowers", "label": "superpowers",
         "desc": {"vi": "6 skill chọn lọc của obra/superpowers (MIT), chép vào .claude/skills: verification, yêu cầu và nhận review code, chạy agent song song, debug, TDD",
                  "en": "6 curated obra/superpowers skills (MIT), copied into .claude/skills: verification, requesting and receiving code review, parallel agents, debugging, TDD"}},
    ]
    roles = [r.get("role_hint") for r in scan.get("repos", [])] + list(ctx["_flat"].get("scaffold.roles") or [])
    if "web" in roles:
        opts.append({"value": "frontend-design", "label": "frontend-design",
                     "desc": {"vi": "Skill thiết kế UI của Anthropic (Apache-2.0), chép vào .claude/skills",
                              "en": "Anthropic's UI design skill (Apache-2.0), copied into .claude/skills"}})
    if lsp:
        opts.append({"value": "lsp", "label": "LSP: " + ", ".join(sorted(lsp))[:40],
                     "desc": {"vi": "Plugin: code intelligence theo stack, chỉ bật ở dự án này (cần binary language server)",
                              "en": "Plugin: code intelligence for the stack, enabled for this project only (needs the language server binary)"},
                     "_plugins": sorted(lsp), "recommend": True})
    opts.append({"value": "review_security", "label": "code-review + security-guidance",
                 "desc": {"vi": "Plugin chính thức (command + hook), chỉ bật ở dự án này", "en": "Official plugins (command + hooks), enabled for this project only"}})
    return opts[:OPT_MAX]


def _ticket_default(scan):
    kinds = scan.get("remote_kinds") or []
    # recommend only what the git remotes prove; no remote -> nothing pre-selected
    return [k for k in ("gitlab", "github") if k in kinds]


def build_options(q, ctx, lang):
    item = q.get("_item") or {}
    src = q.get("options_from")
    if src == "stacks_for_role":
        opts = _stack_options(ctx, item, lang)
    elif src == "stack_langs":
        opts = _lang_options(ctx, item)
    elif src == "repo_stack":
        opts = [{"value": c["stack"], "label": ctx["stacks"][c["stack"]]["name"] + (f" ({c['dir']}/)" if c["dir"] != "." else ""),
                 "aliases": [c["stack"], ctx["stacks"][c["stack"]]["name"].lower()],
                 "desc": {"vi": "Lệnh, phiên bản và agent tính theo stack này", "en": "Commands, versions and agents follow this stack"}}
                for c in item.get("stack_choices") or []]
        opts.append({"value": "none", "label": {"vi": "Không có stack", "en": "No stack"}, "aliases": ["none"],
                     "desc": {"vi": "Repo tài liệu, script lẻ, hoặc không muốn khai", "en": "Documents, loose scripts, or leave it out"}})
    elif src == "scaffold_name":
        base = ROLE_NAMES.get(item.get("role"), item.get("id"))
        empty = [r for r in ctx["scan"].get("repos", []) if not r.get("has_code") and r.get("path") != "."]
        opts = [{"value": r["path"], "label": r["path"][:40], "desc": {"vi": "Repo có sẵn nhưng chưa có code: sinh code vào đây",
                                                                      "en": "Existing repo without code: generate into it"}}
                for r in empty]
        opts += [{"value": base, "label": base, "desc": {"vi": "Tên mặc định", "en": "Default name"}},
                {"value": f'{ctx["scan"]["root_name"]}-{base}', "label": f'{ctx["scan"]["root_name"]}-{base}'[:40],
                 "desc": {"vi": "Có tiền tố tên dự án", "en": "Prefixed with project name"}}]
    elif src and src.startswith("stack_field:"):
        opts = _stack_field(ctx, q, item, src.split(":", 1)[1])
    elif src == "plugins":
        opts = _plugin_options(ctx, lang)
    elif src == "web_only":  # nothing to choose in a project without a web part: the question is not asked
        opts = q["options"] if "web" in project_roles(ctx["scan"], ctx["_flat"]).values() else []
    elif src and src.startswith("agents:"):
        opts = agent_options(ctx["scan"], ctx["_flat"], ctx["stacks"], src.split(":", 1)[1])
    else:
        opts = [o for o in q.get("options", []) if eval_when(ctx, o.get("when"))]
    det = _detected(q, ctx)
    if det:
        opts = _with_detected(opts, det)
    if q.get("_only"):  # asked before: offer just what was added since
        opts = [o for o in opts if o["value"] in q["_only"]]
    return opts


def _ver(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:3])


def is_revised(q, answers, applied):
    """Answered with an older keel, and its choices have really changed since (`revised` in the bank): ask once more,
    with the old answer as the recommendation."""
    if not q.get("revised") or not answers["asked"].get(q["id"]):
        return False
    return _ver(answers["answered_with"].get(q["id"]) or applied or plugin_version()) < _ver(q["revised"])


def new_options(q, ctx, answers, lang):
    """Options that did not exist when this (opt-in) question was answered: a newer keel, or the project has grown."""
    seen = answers["offered"].get(q["id"])
    if not q.get("opt_in") or seen is None or not is_ready(q, ctx, answers):
        return []
    return [o["value"] for o in build_options(q, ctx, lang) if o["value"] not in seen]


DETECTED_PREFIX = {"vi": "Phát hiện từ source: ", "en": "Detected in the source: "}


def _detected(q, ctx):
    """Convention inferred from the existing repos (scan.git_detected), if this question has one."""
    key = q.get("detect")
    return (ctx["scan"].get("git_detected") or {}).get(key) if key else None


def _with_detected(opts, det):
    """Put what the source already does first; reuse a matching option, else add it as a new one."""
    ev = det["evidence"]
    for o in opts:
        if o["value"] == det["value"]:
            desc = o.get("desc") or {}
            o = dict(o, desc={lg: DETECTED_PREFIX[lg] + ev[lg] + (f" · {L(desc, lg)}" if desc else "")
                              for lg in ("vi", "en")})
            return [o] + [x for x in opts if x["value"] != det["value"]]
    label = det.get("label") or det["value"]
    label = re.sub(r"\s*\(merge: squash\)$", "", label)
    new = {"value": det["value"], "label": {"vi": label, "en": label},
           "desc": {lg: DETECTED_PREFIX[lg] + ev[lg] for lg in ("vi", "en")}}
    return ([new] + opts)[:OPT_MAX]


def resolve_default(q, ctx, opts):
    key = q["key"]
    vals = ctx["_flat"]
    if q.get("_only"):
        return []
    if key in vals:  # previous answer / preset becomes the recommendation
        return vals[key]
    if q.get("multiSelect") and q.get("options_from", "").startswith("stack_field:"):
        return [o["value"] for o in opts if o.get("default")]
    if q.get("options_from", "").startswith("stack_field:") or q.get("options_from") in ("stacks_for_role", "scaffold_name",
                                                                                          "stack_langs"):
        return opts[0]["value"] if opts else None
    if q.get("options_from") == "plugins":
        return [o["value"] for o in opts if o["value"] == "lsp"]  # third-party skills only when the user picks them
    det = _detected(q, ctx)
    if det:  # what the team already does beats any generic recommendation
        return det["value"]
    df = q.get("default_from")
    if df:
        if df.get("provider") == "ticket_default":
            return _ticket_default(ctx["scan"])
        from .util import get_path
        v = get_path(ctx, df["path"])
        sv = str(v).lower() if isinstance(v, bool) else str(v)
        if isinstance(v, (list, dict)):
            sv = "true" if v else "false"
        return df.get("map", {}).get(sv, df.get("else"))
    return q.get("default")


def _fmt_vars(scan, item):
    d = {
        "env_files": ", ".join(scan.get("env_files", [])[:8]) or "—",
        "docker_files": ", ".join(scan.get("docker", {}).get("files", [])[:6]) or "—",
        "root": scan.get("root_name", ""),
        "legacy_list": (scan.get("legacy") or {}).get("list") or "—",
        "docs_count": (scan.get("docs") or {}).get("count", 0),
        "docs_list": (scan.get("docs") or {}).get("list") or "—",
        "docs_outside": (scan.get("docs") or {}).get("outside_list") or "docs/",
    }
    if item:
        d.update({
            "name": item.get("name", ""),
            "short": item.get("short", item.get("name", "")),
            "path": item.get("path", ""),
            "stack_label": item.get("stack_name") or "?",
            "commands": _commands_str(item.get("commands")),
        })
    return SafeDict(d)


def build_ask(q, ctx, lang, bank):
    item = q.get("_item")
    lang_q = "vi" if q.get("bilingual") else lang
    fmt = _fmt_vars(ctx["scan"], item)
    opts = build_options(q, ctx, lang_q)
    if not opts or len(opts) < q.get("min_options", 1):
        return None, None  # nothing to choose (e.g. a stack with a single supported version)
    default = resolve_default(q, ctx, opts)
    defaults = default if isinstance(default, list) else [default]
    marked = [o["value"] for o in opts if o.get("recommend")] if q.get("opt_in") else defaults
    if q.get("neutral") and q["key"] not in ctx["_flat"]:
        marked = []  # a real either/or: the explanation says when each fits, nothing is pre-recommended
    opts.sort(key=lambda o: 0 if o["value"] in marked else 1)
    suffix = L(bank["recommended_suffix"], "en" if q.get("bilingual") else lang)
    ask_opts = []
    for o in opts[:OPT_MAX]:
        label = L(o["label"], lang_q).format_map(fmt)
        if o["value"] in marked:
            label += suffix
        desc = (L(o.get("desc"), lang_q) or "").format_map(fmt)
        if q.get("opt_in") and q["key"] in ctx["_flat"] and o["value"] in (defaults if default else []):
            desc = {"vi": "Đang bật. ", "en": "Currently on. "}[lang] + desc
        ask_opts.append({"label": label, "description": desc[:200] or label})
    if len(ask_opts) < 2 and q.get("opt_in"):
        ask_opts.append({"label": {"vi": "Không bật", "en": "None"}[lang], "description": {"vi": "Không thêm gì", "en": "Add nothing"}[lang]})
    if len(ask_opts) < 2:
        ask_opts.append({"label": {"vi": "Bỏ qua", "en": "Skip"}[lang], "description": {"vi": "Dùng mặc định", "en": "Use default"}[lang]})
    header = L(q["header"], lang_q).format_map(fmt)[:HEADER_MAX]
    ask = {
        "question": ({"vi": "Có lựa chọn mới. ", "en": "New options. "}[lang] if q.get("_only") else "") + L(q["question"], lang_q).format_map(fmt),
        "header": header,
        "multiSelect": bool(q.get("multiSelect")),
        "options": ask_opts,
    }
    return ask, default


def _strip_label(s, bank):
    s = s.strip()
    for suf in bank["recommended_suffix"].values():
        if s.endswith(suf.strip()):
            s = s[: -len(suf.strip())].strip()
    return s


def map_answer(q, raw, ctx, lang, bank):
    """Return (value, custom_text_or_None)."""
    opts = build_options(q, ctx, "vi" if q.get("bilingual") else lang)
    labels = {}
    for o in opts:
        for alias in o.get("aliases", []):
            labels[alias.lower()] = o["value"]
        for lg in ("vi", "en"):
            labels[L(o["label"], lg).strip().lower()] = o["value"]
    fmt = _fmt_vars(ctx["scan"], q.get("_item"))
    labels = {k.format_map(fmt): v for k, v in labels.items()}
    if q.get("opt_in"):
        words = [_strip_label(str(x), bank).lower() for x in (raw if isinstance(raw, list) else [raw])]
        if any(w in ("all", "tất cả") for w in words):
            return [o["value"] for o in opts], None
        if all(w in ("", "none", "no", "không", "không bật", "skip", "bỏ qua") for w in words):
            return [], None
    if q.get("multiSelect"):
        parts = raw if isinstance(raw, list) else None
        if parts is None:
            text = str(raw)
            found, rest = [], text
            for lab in sorted(labels, key=len, reverse=True):
                pat = re.compile(re.escape(lab) + r"(\s*\((recommended|khuyến nghị)\))?", re.I)
                if pat.search(rest):
                    found.append(labels[lab])
                    rest = pat.sub("", rest)
            rest = re.sub(r"^[\s,;]+|[\s,;]+$", "", re.sub(r"(\s*,\s*)+", ", ", rest))
            return list(dict.fromkeys(found)), (rest or None)
        vals, custom = [], []
        for p in parts:
            v = labels.get(_strip_label(str(p), bank).lower())
            (vals.append(v) if v else custom.append(str(p)))
        return vals, ("\n".join(custom) or None)
    s = _strip_label(str(raw), bank).lower()
    if s in labels:
        return labels[s], None
    if s in ("bỏ qua", "skip"):
        return None, None
    return str(raw).strip(), str(raw).strip()


# ------------------------------------------------------------------ phase driving
def _needs_text_missing(q, answers):
    nt = q.get("needs_text")
    if not nt:
        return []
    val = answers["values"].get(q["key"])
    if val not in nt.get("on", []):
        return []
    missing = []
    if "key" in nt and nt["key"] not in answers["values"]:
        missing.append(nt["key"])
    return missing


def per_repo_text_missing(q, answers, scan):
    nt = q.get("needs_text") or {}
    if "key_per_repo" not in nt or answers["values"].get(q["key"]) not in nt.get("on", []):
        return []
    out = []
    for r in scan.get("repos", []):
        k = nt["key_per_repo"].replace("{id}", r["id"])
        if k not in answers["values"]:
            out.append(k)
    return out


def saved_other(q, answers):
    """The text typed under Other last time, which a new answer replaces. A key that is also filled in chat (needs_text)
    counts only when it really came from Other."""
    typed, to = answers["custom"].get(q["id"]), q.get("custom_to")
    if not to or to == (q.get("needs_text") or {}).get("key"):
        return typed
    return answers["values"].get(to) or typed


def next_batch(root, scan, pid, lang=None):
    bank = load_bank()
    answers = load_answers(root)
    lang = lang or answers.get("lang") or "vi"
    phase = get_phase(bank, pid)
    batch, pending_texts = [], []
    used_keys = set()
    applied = load_state(root).get("template_version")
    for q, item in expand(phase, scan, answers):
        ctx = ctx_for(scan, answers, item)
        if answers["asked"].get(q["id"]) and not is_revised(q, answers, applied):
            for k in _needs_text_missing(q, answers) + per_repo_text_missing(q, answers, scan):
                pending_texts.append({"question": q["id"], "key": k, "guide": (q.get("needs_text") or {}).get("guide")})
            fresh = new_options(q, ctx, answers, lang)
            if not fresh:
                continue
            q["_only"] = fresh
        if not is_ready(q, ctx, answers) or len(batch) >= BATCH_MAX:
            continue
        if batch and (batch[0].get("solo") or q.get("solo")):
            continue  # solo questions (e.g. language choice) are asked alone
        # do not batch a question whose condition depends on another question in the same batch
        if any(k in used_keys for k in _referenced_answer_keys(q.get("when"))):
            continue
        ask, default = build_ask(q, ctx, lang, bank)
        if ask is None:
            continue
        used_keys.add(q["key"])
        entry = {"id": q["id"], "key": q["key"], "default": default, "ask": ask}
        other, note = (None, None) if q.get("_only") else (saved_other(q, answers), answers["notes"].get(q["id"]))
        if other:
            entry["saved_other"] = other
            short = other if len(other) <= 200 else other[:200] + "…"
            ask["question"] += {"vi": f" (Other đang lưu: \"{short}\". Muốn giữ thì nhập lại ở Other.)",
                                "en": f" (Saved under Other: \"{short}\". Type it again under Other to keep it.)"}[lang]
        if note:
            entry["saved_note"] = note
        if q.get("solo"):
            entry["solo"] = True
        if q.get("needs_text"):
            entry["needs_text"] = q["needs_text"]
        if q.get("explain"):
            entry["explain"] = L(q["explain"], lang)
        batch.append(entry)
    remaining_ready = len(batch)
    return {
        "phase": pid,
        "title": L(phase["title"], lang),
        "lang": lang,
        "batch": batch,
        "pending_texts": pending_texts,
        "done": remaining_ready == 0 and not pending_texts,
    }


def _find_question(phase, scan, answers, qid):
    for q, item in expand(phase, scan, answers):
        if q["id"] == qid:
            return q, item
    return None, None


def _offer(q, ctx, answers, lang):
    """Remember which options an opt-in question has shown. Returns what stays selected when only new options were asked."""
    if not q.get("opt_in"):
        return []
    fresh = new_options(q, ctx, answers, lang) if answers["asked"].get(q["id"]) else []
    shown = [o["value"] for o in build_options(q, ctx, lang)]
    answers["offered"][q["id"]] = sorted(set(answers["offered"].get(q["id"]) or []) | set(shown))
    if not fresh:
        return []
    q["_only"] = fresh
    return list(answers["values"].get(q["key"]) or [])


REPO_STACK = re.compile(r"^repos\.[^.]+\.(stack|code_dir)$")


def record_answers(root, scan, pid, payload):
    """payload: {"answers": {qid: label|[labels]|text}, "notes": {qid: str}, "texts": {key: str}, "skip": [qid]}"""
    bank = load_bank()
    answers = load_answers(root)
    phase = get_phase(bank, pid)
    lang = answers.get("lang") or "vi"
    errors, dropped, notes = [], [], payload.get("notes") or {}
    for qid, raw in (payload.get("answers") or {}).items():
        q, item = _find_question(phase, scan, answers, qid)
        if not q:
            errors.append(f"unknown question {qid}")
            continue
        ctx = ctx_for(scan, answers, item)
        before = _offer(q, ctx, answers, lang)
        value, custom = map_answer(q, raw, ctx, lang, bank)
        skipped = value is None and not custom  # the "Skip" option: the previous answer stays
        if q.get("opt_in"):
            value = before + [v for v in value or [] if v not in before]
        elif value is None or (value == [] and not (custom and q.get("custom_to"))):
            opts = build_options(q, ctx, lang)
            value = resolve_default(q, ctx, opts)
            answers["defaults_used"].append({"id": qid, "key": q["key"], "value": value})
        if not q.get("_only") and not skipped:  # the new answer replaces the old one, its Other text and its note
            old = {"other": saved_other(q, answers), "note": answers["notes"].get(qid)}
            lost = {k: v for k, v in old.items() if v and v != {"other": custom, "note": notes.get(qid)}[k]}
            if lost:
                dropped.append({"id": qid, **lost})
            if q.get("custom_to") and old["other"]:
                answers["values"].pop(q["custom_to"], None)
            answers["custom"].pop(qid, None)
            answers["notes"].pop(qid, None)
        if custom and q.get("custom_to"):
            answers["values"][q["custom_to"]] = custom
            if not q.get("multiSelect") and value == custom:
                value = q.get("custom_value", "custom")
        if custom:
            answers["custom"][qid] = custom
        answers["values"][q["key"]] = value
        answers["asked"][qid] = True
        answers["answered_with"][qid] = plugin_version()
        if q["key"] == "lang.chat" and value in ("vi", "en"):
            answers["lang"] = value
        elif q["key"] == "lang.chat":
            answers["lang"] = "en"
    for qid, note in notes.items():
        if note:
            answers["notes"][qid] = note
        else:
            answers["notes"].pop(qid, None)
    before_repos = {k: v for k, v in load_answers(root)["values"].items() if REPO_STACK.match(k)}
    for key, text in (payload.get("texts") or {}).items():
        answers["values"][key] = text.strip() if REPO_STACK.match(key) else text
    for qid in payload.get("skip") or []:
        q, item = _find_question(phase, scan, answers, qid)
        if not q:
            errors.append(f"unknown question {qid}")
            continue
        ctx = ctx_for(scan, answers, item)
        before = _offer(q, ctx, answers, lang)
        if q.get("_only"):
            value = before
        elif payload.get("auto") and "autofill_default" in q and q["key"] not in answers["values"]:
            value = q["autofill_default"]  # non-interactive runs take the safe choice (e.g. never plan a scaffold)
        else:
            value = resolve_default(q, ctx, build_options(q, ctx, lang))
        answers["values"][q["key"]] = value
        answers["asked"][qid] = True
        answers["answered_with"][qid] = plugin_version()
        answers["defaults_used"].append({"id": qid, "key": q["key"], "value": value})
    save_answers(root, answers)
    if before_repos != {k: v for k, v in answers["values"].items() if REPO_STACK.match(k)}:
        from .scan import scan as rescan
        scan = rescan(root)  # commands, roles and agents offered from here on follow the declared stack
    status = update_phase_status(root, scan, pid)
    nxt = next_batch(root, scan, pid)
    nxt["status"] = status
    if errors:
        nxt["errors"] = errors
    if dropped:
        nxt["dropped"] = dropped
    return nxt


def update_phase_status(root, scan, pid):
    bank = load_bank()
    answers = load_answers(root)
    phase = get_phase(bank, pid)
    nb = next_batch(root, scan, pid)
    if nb["batch"] or nb["pending_texts"]:
        status = "partial" if any(answers["asked"].get(q["id"]) for q, _ in expand(phase, scan, answers)) else "pending"
    else:
        status = "done"
        for q, _ in expand(phase, scan, answers):
            if answers["asked"].get(q["id"]) and answers["values"].get(q["key"]) in (q.get("defer_on") or []):
                status = "deferred"
    st = load_state(root)
    st["phases"][pid] = {"status": status, "updated_at": iso()}
    if status == "done":
        st["phases"][pid]["completed_at"] = iso()
    save_state(root, st)
    return status


def reset_phase(root, scan, pid, only_deferred=False):
    """Clear 'asked' flags so the phase is asked again; previous values stay as recommendations."""
    bank = load_bank()
    answers = load_answers(root)
    phase = get_phase(bank, pid)
    for q, _ in expand(phase, scan, answers):
        if only_deferred and answers["values"].get(q["key"]) not in (q.get("defer_on") or []):
            continue
        answers["asked"].pop(q["id"], None)
    save_answers(root, answers)
    return update_phase_status(root, scan, pid)


def quick_questions(root, scan):
    """The few questions of a quick setup, from several phases, in one batch. Their conditions hold with the defaults."""
    bank, answers, found = load_bank(), load_answers(root), []
    lang = answers.get("lang") or "vi"
    for phase in bank["phases"]:
        for q, item in expand(phase, scan, answers):
            if q.get("quick") and not answers["asked"].get(q["id"]):
                ask, default = build_ask(q, ctx_for(scan, answers, item), lang, bank)
                if ask:
                    if q.get("quick_question"):  # without the long comparison that the full setup prints first
                        ask["question"] = L(q["quick_question"], lang)
                    found.append((q["quick"], {"id": q["id"], "key": q["key"], "default": default, "ask": ask}))
    return {"lang": lang, "batch": [e for _, e in sorted(found, key=lambda x: x[0])]}


def quick_answers(root, scan, payload):
    """Record the answers of a quick setup; every other question gets its default."""
    known = {b["id"] for b in quick_questions(root, scan)["batch"]}
    given = {part: payload.get(part) or {} for part in ("answers", "notes")}
    unknown = sorted((set(given["answers"]) | set(given["notes"]) | set(payload.get("skip") or [])) - known)
    if unknown or payload.get("texts"):
        raise SystemExit(f"not part of the quick setup: {', '.join(unknown) or 'texts'}; it asks {', '.join(sorted(known)) or 'nothing more'}")
    filled = autofill(root, scan, given=given)
    return {"answered": sorted(given["answers"]), "defaults": [f for f in filled if f not in given["answers"]], "done": next_phase(root, scan) is None}


def autofill(root, scan, pids=None, given=None):
    """Answer every ready, unasked question with its default (non-interactive / 'skip the rest'), or with what is `given`."""
    bank = load_bank()
    given = given or {"answers": {}, "notes": {}}
    filled = []
    for pid in pids or phase_ids(bank):
        for _ in range(50):
            nb = next_batch(root, scan, pid)
            if not nb["batch"]:
                break
            ids = [b["id"] for b in nb["batch"]]
            payload = {part: {i: given[part][i] for i in ids if i in given[part]} for part in ("answers", "notes")}
            record_answers(root, scan, pid, dict(payload, skip=[i for i in ids if i not in given["answers"]], auto=True))
            filled += [b["id"] for b in nb["batch"]]
        nb = next_batch(root, scan, pid)
        if nb["pending_texts"]:
            # non-interactive: leave free-text sections empty -> templates render placeholders
            record_answers(root, scan, pid, {"texts": {t["key"]: "" for t in nb["pending_texts"]}})
        update_phase_status(root, scan, pid)
    return filled


def next_phase(root, scan, include_deferred=False):
    """First phase that really has something to ask. Looks at the questions, not at the saved status: after a plugin update
    a finished phase can hold new questions, and everything already answered must stay unasked."""
    bank = load_bank()
    st = load_state(root)
    for pid in phase_ids(bank):
        nb = next_batch(root, scan, pid)
        if nb["batch"] or nb["pending_texts"]:
            return pid
        s = st["phases"].get(pid, {}).get("status", "pending")
        if s in ("pending", "partial"):
            s = update_phase_status(root, scan, pid)
        if include_deferred and s == "deferred":
            return pid
    return None


def whats_new(root, scan):
    """Questions an update (or a grown project) adds to an existing setup."""
    out = []
    for pid in phase_ids():
        nb = next_batch(root, scan, pid)
        out += [{"phase": pid, "id": b["id"], "question": b["ask"]["question"], "options": [o["label"] for o in b["ask"]["options"]]} for b in nb["batch"]]
        out += [{"phase": pid, "id": t["question"], "text": t["key"]} for t in nb["pending_texts"]]
    return out
