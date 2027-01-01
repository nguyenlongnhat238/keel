"""What the source itself says: tool versions, key libraries, extra commands, env samples, migrations, API specs, CI, services.

`collect` feeds the "Detected from source" section of CONTEXT.md (deterministic, no questions).
`gaps` tells Claude which sections are still empty or incomplete although the source may hold the answer.
Read-only. From env samples only key names are read, and only from sample files, never from a real .env.
"""
import json
import os
import re
from pathlib import Path

from .scan import in_dir, package_scripts, read_json_safe
from .util import read_text

SAMPLE_ENV = re.compile(r"^(\.env\.(example|sample|template|dist)|env\.example|example\.env)$")
# library -> category; also decides which specialist agents make sense
KEY_DEPS = {
    "database": ["prisma", "@prisma/client", "typeorm", "sequelize", "drizzle-orm", "mongoose", "knex", "pg", "mysql2", "mongodb",
                 "sqlalchemy", "sqlmodel", "alembic", "psycopg", "psycopg2", "psycopg2-binary", "asyncpg", "pymysql", "mysqlclient", "pymongo", "beanie",
                 "tortoise-orm", "peewee", "django", "gorm.io/gorm", "github.com/jackc/pgx", "github.com/jmoiron/sqlx", "doctrine/orm",
                 "spring-boot-starter-data-jpa", "microsoft.entityframeworkcore", "sqflite", "drift", "@supabase/supabase-js"],
    "cache/queue": ["redis", "ioredis", "bullmq", "bull", "celery", "rq", "dramatiq", "kafkajs", "amqplib", "pika", "aiokafka", "kombu",
                    "@nestjs/microservices", "laravel/horizon"],
    "auth": ["passport", "@nestjs/passport", "@nestjs/jwt", "next-auth", "@auth/core", "jsonwebtoken", "@clerk/nextjs", "django-allauth",
             "djangorestframework-simplejwt", "python-jose", "pyjwt", "authlib", "laravel/sanctum", "laravel/passport",
             "spring-boot-starter-security", "firebase-auth"],
    "API": ["@nestjs/swagger", "@nestjs/graphql", "graphql", "@apollo/client", "@apollo/server", "@trpc/server", "djangorestframework",
            "drf-spectacular", "django-ninja", "strawberry-graphql", "graphene", "axios", "grpcio", "@grpc/grpc-js"],
    "UI/state": ["tailwindcss", "@mui/material", "antd", "@chakra-ui/react", "@reduxjs/toolkit", "zustand", "@tanstack/react-query",
                 "react-hook-form", "pinia", "vuetify", "bootstrap", "flutter_bloc", "riverpod", "flutter_riverpod"],
    "test": ["jest", "vitest", "@playwright/test", "cypress", "@testing-library/react", "supertest", "pytest", "pytest-django", "factory-boy",
             "phpunit/phpunit", "pestphp/pest", "github.com/stretchr/testify"],
    "integrations": ["stripe", "@sentry/node", "@sentry/nextjs", "sentry-sdk", "boto3", "@aws-sdk/client-s3", "firebase", "firebase-admin",
                     "nodemailer", "@sendgrid/mail", "openai", "@anthropic-ai/sdk", "anthropic", "langchain", "socket.io"],
}
_CATEGORY = {lib: cat for cat, libs in KEY_DEPS.items() for lib in libs}
SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", ".venv", "venv", "__pycache__", "target", ".next", ".claude", "coverage"}
LINK_HOSTS = re.compile(r"figma\.com|atlassian\.net|confluence|jira|notion\.(so|site)|docs\.google|drive\.google|sharepoint|miro\.com|linear\.app|"
                        r"trello\.com|swagger|redoc|postman|storybook|sentry\.io|grafana|staging|(^|//)(dev|uat|test|api|docs)[.-]", re.I)


def _deps(repo):
    """Lower-case dependency names from the manifests of any supported stack."""
    out = set()
    pkg = read_json_safe(repo / "package.json")
    if isinstance(pkg, dict):
        for k in ("dependencies", "devDependencies"):
            out |= set(pkg.get(k) or {})
    comp = read_json_safe(repo / "composer.json")
    if isinstance(comp, dict):
        for k in ("require", "require-dev"):
            out |= set(comp.get(k) or {})
    for f in list(repo.glob("requirements*.txt")) + list(repo.glob("requirements/*.txt")):
        out |= set(re.findall(r"(?m)^\s*([A-Za-z0-9][\w.-]*)", read_text(f) or ""))
    py = read_text(repo / "pyproject.toml") or ""
    out |= set(re.findall(r"[\"']([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*(?:[<>=!~;@ ][^\"']*)?[\"']", py))  # PEP 621 lists
    out |= set(re.findall(r"(?m)^([A-Za-z0-9][\w.-]*)\s*=", py))  # poetry tables
    out |= set(re.findall(r"(?m)^\s*(?:require\s+)?([\w.-]+\.[\w-]+/[\w./-]+?)(?:/v\d+)?\s+v\d", read_text(repo / "go.mod") or ""))
    for f in ("pom.xml", "build.gradle", "build.gradle.kts"):
        out |= set(re.findall(r"spring-boot-starter-[\w-]+", read_text(repo / f) or ""))
    for f in list(repo.glob("*.csproj")) + list(repo.glob("*/*.csproj")):
        out |= set(re.findall(r"PackageReference Include=\"([^\"]+)\"", read_text(f) or ""))
    out |= set(re.findall(r"(?m)^  ([a-z][\w]*):", read_text(repo / "pubspec.yaml") or ""))
    return {d.lower() for d in out}


def repo_deps(root, r):
    """Dependencies declared at the repo root and in the folders that hold the code."""
    return set().union(*(_deps(Path(root) / r["path"] / d) for d in [".", *(r.get("code_dirs") or [])]))


def _versions(repo):
    out = {}
    for f, name in ((".nvmrc", "Node"), (".node-version", "Node"), (".python-version", "Python"), (".ruby-version", "Ruby")):
        v = (read_text(repo / f) or "").strip().splitlines()
        if v:
            out.setdefault(name, v[0].lstrip("v")[:20])
    for line in (read_text(repo / ".tool-versions") or "").splitlines():
        m = re.match(r"^(\w+)\s+([\w.-]+)", line)
        if m:
            out.setdefault({"nodejs": "Node", "python": "Python", "golang": "Go", "java": "Java"}.get(m.group(1), m.group(1)), m.group(2))
    pkg = read_json_safe(repo / "package.json")
    if isinstance(pkg, dict):
        for k, v in (pkg.get("engines") or {}).items() if isinstance(pkg.get("engines"), dict) else []:
            out.setdefault({"node": "Node"}.get(k, k), str(v)[:20])
        for k in ("next", "react", "vue", "@nestjs/core", "express", "typescript"):
            v = (pkg.get("dependencies") or {}).get(k) or (pkg.get("devDependencies") or {}).get(k)
            if v:
                out[k] = str(v)[:20]
    m = re.search(r"(?m)^requires-python\s*=\s*[\"']([^\"']+)", read_text(repo / "pyproject.toml") or "")
    if m:
        out.setdefault("Python", m.group(1))
    m = re.search(r"(?m)^go\s+([\d.]+)", read_text(repo / "go.mod") or "")
    if m:
        out.setdefault("Go", m.group(1))
    for f in [repo / "pyproject.toml"] + list(repo.glob("requirements*.txt")) + list(repo.glob("requirements/*.txt")):
        for m in re.finditer(r"(?im)^[\s\"']*(django|fastapi|flask)(?:\[[^\]]*\])?\s*([=<>~!^][^\"'#;\n]*)", read_text(f) or ""):
            out.setdefault(m.group(1).lower(), m.group(2).strip(" ,=\"'")[:20])
    return out


def _commands(repo, known):
    """Make/just/composer/package scripts the repo offers besides the ones already documented."""
    out = []
    for f in ("Makefile", "makefile", "GNUmakefile"):
        targets = re.findall(r"(?m)^([A-Za-z][\w-]*)\s*:(?!=)", read_text(repo / f) or "")
        if targets:
            out += [f"make {t}" for t in dict.fromkeys(targets)]
            break
    just = read_text(repo / "justfile") or read_text(repo / "Justfile") or ""
    out += [f"just {t}" for t in dict.fromkeys(re.findall(r"(?m)^([A-Za-z][\w-]*)(?:\s+[^:=\n]*)?:(?!=)", just))]
    pkg = read_json_safe(repo / "package.json")
    if isinstance(pkg, dict):
        out += [f"run {s}" for s in package_scripts(repo) if s not in known and not re.match(r"^(pre|post)", s)]
    return out[:25]


def _walk(repo, depth=4):
    for dp, dns, fns in os.walk(repo):
        d = len(Path(dp).relative_to(repo).parts)
        dns[:] = sorted(x for x in dns if x not in SKIP_DIRS and not x.startswith(".")) if d < depth else []
        yield Path(dp), dns, fns


def env_keys(path):
    return re.findall(r"(?m)^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", read_text(path) or "")


API_SPEC = re.compile(r"^(openapi|swagger).*\.(ya?ml|json)$|.*\.proto$|^schema\.graphql$")


def has_api_spec(root, repos):
    return any(API_SPEC.match(f) for r in repos for _, _, fns in _walk(Path(root) / r["path"]) for f in fns)


def repo_facts(root, r):
    repo = Path(root) / r["path"]
    code = [d for d in r.get("code_dirs") or [] if d != "."]
    versions, commands = _versions(repo), _commands(repo, set(r.get("commands") or {}))
    for d in code:
        versions.update(_versions(repo / d))
        commands += [in_dir(d, c) for c in _commands(repo / d, set(r.get("commands") or {}))]
    libs = {}
    for d in sorted(repo_deps(root, r)):
        cat = _CATEGORY.get(d) or next((_CATEGORY[k] for k in _CATEGORY if "/" in k and "." in k and d.startswith(k)), None)
        if cat:
            libs.setdefault(cat, []).append(d)
    env, migrations, specs = [], [], []
    for dp, dns, fns in _walk(repo):
        rel = dp.relative_to(repo).as_posix()
        pre = "" if rel == "." else rel + "/"
        env += [{"file": pre + f, "keys": env_keys(dp / f)} for f in sorted(fns) if SAMPLE_ENV.match(f)]
        specs += [pre + f for f in sorted(fns) if re.match(r"^(openapi|swagger).*\.(ya?ml|json)$|.*\.proto$|^schema\.(graphql|prisma)$", f)]
        migrations += [pre + d for d in dns if d in ("migrations", "migration", "alembic")]
    ci = [f.relative_to(repo).as_posix() for f in sorted((repo / ".github/workflows").glob("*.y*ml"))]
    ci += [f for f in (".gitlab-ci.yml", "Jenkinsfile", "azure-pipelines.yml", "bitbucket-pipelines.yml") if (repo / f).is_file()]
    return {"id": r["id"], "path": r["path"], "versions": versions, "libs": libs,
            "commands": commands[:25], "env": env[:5], "migrations": migrations[:5], "specs": specs[:8],
            "ci": ci[:10], "owners": next((f for f in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS") if (repo / f).is_file()), None)}


def services(root, files):
    """[{name, image, ports}] from compose files (simple reader for the usual two-space layout)."""
    out = {}
    for f in files:
        if "compose" not in os.path.basename(f):
            continue
        in_services, cur, in_ports = False, None, False
        for line in (read_text(Path(root) / f) or "").splitlines():
            if re.match(r"^\S", line):
                in_services = line.startswith("services:")
                cur = None
                continue
            m = re.match(r"^  ([\w.-]+):\s*(#.*)?$", line) if in_services else None
            if m:
                cur, in_ports = out.setdefault(m.group(1), {"name": m.group(1), "image": None, "ports": []}), False
            elif cur is not None:
                img = re.match(r"^    image:\s*[\"']?([^\s\"'#]+)", line)
                port = re.match(r"^\s+-\s*[\"']?([\w.:${}-]+?)(?:/tcp|/udp)?[\"']?\s*(#.*)?$", line) if in_ports else None
                if img:
                    cur["image"] = img.group(1)
                elif re.match(r"^    \w[\w-]*:", line):
                    in_ports = line.strip().startswith("ports:")
                elif port:
                    cur["ports"].append(port.group(1))
    return list(out.values())


def collect(root, scan):
    repos = []
    for r in scan["repos"]:
        f = repo_facts(root, r)
        lines = []
        if f["versions"]:
            lines.append({"k": "versions", "v": ", ".join(f"{k} {v}" for k, v in f["versions"].items())})
        if f["libs"]:
            lines.append({"k": "libs", "v": "; ".join(f"{c}: {', '.join(x[:6])}" for c, x in f["libs"].items())})
        if f["commands"]:
            lines.append({"k": "commands", "v": ", ".join(f"`{c}`" for c in f["commands"][:12]) + (" …" if len(f["commands"]) > 12 else "")})
        if f["env"]:
            lines.append({"k": "env", "v": ", ".join(f"`{e['file']}` ({len(e['keys'])} key)" for e in f["env"])})
        for k in ("migrations", "specs", "ci"):
            if f[k]:
                lines.append({"k": k, "v": ", ".join(f"`{x}`" for x in f[k])})
        if f["owners"]:
            lines.append({"k": "owners", "v": f"`{f['owners']}`"})
        repos.append(dict(f, lines=lines))
    sv = services(root, (scan.get("docker") or {}).get("files", []))
    return {"repos": [r for r in repos if r["lines"]], "services": [
        dict(s, label=s["name"] + (f" ({s['image']})" if s["image"] else "") + (f" · {', '.join(s['ports'])}" if s["ports"] else "")) for s in sv]}


def links(root, scan):
    """Useful URLs written in the source's own documents and package manifests, with the file that mentions them."""
    out, seen = [], set()
    for it in (scan.get("docs") or {}).get("items", [])[:60]:
        if it["type"] not in ("md", "mdx", "markdown", "txt", "rst", "adoc"):
            continue
        for m in re.finditer(r"(?:\[([^\]\n]{1,80})\]\()?(https?://[^\s)>\]\"'`|]+)", read_text(Path(root) / it["path"]) or ""):
            url = m.group(2).rstrip(".,;:")
            if url in seen or not LINK_HOSTS.search(url) or re.search(r"badge|shields\.io|localhost|127\.0\.0\.1|example\.", url) or "@" in url:
                continue
            seen.add(url)
            out.append({"url": url, "label": m.group(1), "in": it["path"]})
    return out[:40]


def gaps(root, scan):
    from . import ops
    outs, ctx = ops.generate(root, scan)
    vals = ctx["_flat"]
    text = "\n".join(str(o.get("content") or o.get("json") or "") for o in outs)
    code, docs = scan.get("code_repo_count", 0) > 0, scan.get("docs_found")
    empty = []

    def need(key, phase, missing, hint, chosen=None):
        if missing and not vals.get(key):
            empty.append({"text_key": key, "phase": phase, "hint": hint, **({"user_chose": chosen} if chosen else {})})

    need("context.summary", "context", code or docs, "what the project is, users, main goals, stage: from the documents, README, manifests", vals.get("context.summary_mode"))
    need("context.links", "context", bool(links(root, scan)), "see `links`; keep those a teammate needs", vals.get("context.links_mode"))
    need("context.glossary", "context", code or docs, "business terms the documents or the domain models/enums define", vals.get("context.glossary_mode"))
    need("repos.relations", "repos", len(scan["repos"]) > 1, "who calls whom: API base URLs, shared packages, compose links, generated clients")
    need("tickets.details", "tickets", ctx["tickets"]["any"], "project URL, ticket prefix (branches/commits), status flow", None)
    need("docker.commands", "docker", ctx["docker"]["enabled"], "real up/logs/exec/migrate/test commands from compose, Makefile, README")
    need("arch.body", "architecture", code and ctx["arch"]["mode"] in ("skeleton", "draft"),
         "the user chose a skeleton: fill only sections the code proves" if ctx["arch"]["mode"] == "skeleton" else
         "components, data flow, boundaries, external systems: from the code and documents", ctx["arch"]["mode"])
    if docs and ctx["docs"]["mode"] == "synthesize":
        need("docs.digest", "context", True, "synthesis of the source's documents")
    for r in ctx["repos"]:
        if r.get("has_code") and not r["conventions"] and vals.get("conventions.mode") not in ("none", "no"):
            need(f"repos.{r['id']}.conventions", "repos", True, f"conventions seen in the code of {r['path']}", vals.get("conventions.mode"))
    fx = collect(root, scan)
    undocumented = []
    for r in fx["repos"]:
        keys = sorted({k for e in r["env"] for k in e["keys"] if k not in text})
        if keys:
            undocumented.append({"repo": r["path"], "what": "env keys (names)", "items": keys[:60]})
    return {"empty": empty, "links": [x for x in links(root, scan) if x["url"] not in text], "undocumented": undocumented,
            "facts": [{"repo": r["path"], **{x["k"]: x["v"] for x in r["lines"]}} for r in fx["repos"]],
            "services": [s["label"] for s in fx["services"]],
            "note": "Facts are already rendered into CONTEXT.md. Fill `empty` with `answer --phase <phase>` texts, only with what the "
                    "source supports; leave the rest empty. Never overrule a choice of 'no'/'none'."}
