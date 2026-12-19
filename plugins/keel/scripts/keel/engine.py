"""Tiny logic-light template engine.

Syntax:
  {{ path.to.value }}                    value (lists joined with ', ', None -> '')
  {{#if cond}} ... {{else}} ... {{/if}}  cond: `path`, `!path`, `path == "x"`, `path != "x"`
  {{#each path as item}} ... {{/each}}   loop; inside: {{item.x}}, {{@index}}, {{@first}}, {{@last}}
A line holding only a block tag is removed entirely, so templates stay readable.
"""
import re

from .util import get_path, truthy

_STANDALONE = re.compile(r"^[ \t]*(\{\{(?:#if|#each|else|/if|/each)\b[^}]*\}\})[ \t]*\r?\n", re.M)
_TOKEN = re.compile(r"\{\{\s*(#if|#each|else|/if|/each)?\s*([^}]*?)\s*\}\}")


class TemplateError(Exception):
    pass


def _parse(src):
    src = _STANDALONE.sub(r"\1", src)
    root = {"type": "root", "children": [], "target": "children"}
    stack = [root]
    pos = 0

    def add(item):
        node = stack[-1]
        node[node["target"]].append(item)

    for m in _TOKEN.finditer(src):
        if m.start() > pos:
            add(("text", src[pos:m.start()]))
        kind, arg = m.group(1), m.group(2)
        node = stack[-1]
        if kind is None:
            add(("var", arg))
        elif kind == "#if":
            new = {"type": "if", "cond": arg, "children": [], "else": [], "target": "children"}
            add(("block", new))
            stack.append(new)
        elif kind == "#each":
            mm = re.match(r"^(\S+)\s+as\s+(\w+)$", arg)
            if not mm:
                raise TemplateError(f"bad each: {arg}")
            new = {"type": "each", "path": mm.group(1), "var": mm.group(2), "children": [], "target": "children"}
            add(("block", new))
            stack.append(new)
        elif kind == "else":
            if node.get("type") != "if" or node["target"] == "else":
                raise TemplateError("else outside if")
            node["target"] = "else"
        else:
            want = "if" if kind == "/if" else "each"
            if node.get("type") != want:
                raise TemplateError(f"unbalanced {kind}")
            stack.pop()
        pos = m.end()
    if pos < len(src):
        add(("text", src[pos:]))
    if len(stack) != 1:
        raise TemplateError("unclosed block")
    return root


def _cond(ctx, cond):
    cond = cond.strip()
    m = re.match(r'^(\S+)\s*(==|!=)\s*"(.*)"$', cond)
    if m:
        val = get_path(ctx, m.group(1))
        eq = str(val) == m.group(3) if val is not None else m.group(3) == ""
        return eq if m.group(2) == "==" else not eq
    if cond.startswith("!"):
        return not truthy(get_path(ctx, cond[1:].strip()))
    return truthy(get_path(ctx, cond))


def _fmt(val):
    if val is None:
        return ""
    if isinstance(val, bool):
        return "yes" if val else "no"
    if isinstance(val, (list, tuple)):
        return ", ".join(_fmt(v) for v in val)
    return str(val)


def _render_nodes(nodes, ctx, out):
    for kind, payload in nodes:
        if kind == "text":
            out.append(payload)
        elif kind == "var":
            out.append(_fmt(get_path(ctx, payload)))
        else:
            node = payload
            if node["type"] == "if":
                _render_nodes(node["children"] if _cond(ctx, node["cond"]) else node["else"], ctx, out)
            else:
                items = get_path(ctx, node["path"]) or []
                if isinstance(items, dict):
                    items = list(items.values())
                n = len(items)
                for i, item in enumerate(items):
                    sub = dict(ctx)
                    sub[node["var"]] = item
                    sub["@index"] = i
                    sub["@first"] = i == 0
                    sub["@last"] = i == n - 1
                    _render_nodes(node["children"], sub, out)


def render(src, ctx):
    tree = _parse(src)
    out = []
    _render_nodes(tree["children"], ctx, out)
    text = "".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text
