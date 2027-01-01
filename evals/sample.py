"""The sample project of the evals: a quiz app in two repositories, plain or set up by keel. All secrets are made up."""
import json
import os
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/keel"
SETUPCTL = [sys.executable, str(PLUGIN / "scripts/setupctl.py")]
DB_PASSWORD = "horse" + "-battery-" + "4417"
API_KEY = "sk_" + "live_" + "eVaL0nly" + "7Qm2Xw9Rt5Yz"
WHO = {"GIT_AUTHOR_NAME": "Sam", "GIT_AUTHOR_EMAIL": "sam@example.com", "GIT_COMMITTER_NAME": "Sam", "GIT_COMMITTER_EMAIL": "sam@example.com"}

FILES = {
    "api/pyproject.toml": '[project]\nname = "quiz-api"\nversion = "0.3.0"\nrequires-python = ">=3.12"\n'
                          'dependencies = ["fastapi>=0.115", "sqlalchemy>=2.0", "alembic"]\n[dependency-groups]\ndev = ["pytest", "ruff"]\n',
    "api/uv.lock": "version = 1\n",
    "api/.gitignore": ".env\n.venv\n__pycache__\n",
    "api/.env.example": "DATABASE_URL=\nMAIL_FROM=\n",
    "api/README.md": "# Quiz API\n\nServes quizzes, takes answers and computes scores. The web app is the only client.\n",
    "api/app/__init__.py": "",
    "api/app/main.py": 'from fastapi import FastAPI\n\nfrom app.routers import attempts, quizzes\n\napp = FastAPI(title="Quiz API")\n'
                       "app.include_router(quizzes.router)\napp.include_router(attempts.router)\n",
    "api/app/config.py": 'import os\n\nDATABASE_URL = os.environ["DATABASE_URL"]\nMAIL_FROM = os.environ.get("MAIL_FROM", "quiz@example.com")\n',
    "api/app/routers/__init__.py": "",
    "api/app/routers/quizzes.py": 'from fastapi import APIRouter\n\nrouter = APIRouter(prefix="/quizzes")\n\n\n@router.get("/{quiz_id}")\n'
                                  'def read_quiz(quiz_id: int):\n    return {"id": quiz_id, "title": "Sample", "questions": []}\n',
    "api/app/routers/attempts.py": "from fastapi import APIRouter\n\nfrom app.services.scoring import score\n\nrouter = APIRouter(prefix=\"/attempts\")\n\n\n"
                                   '@router.post("/{attempt_id}/submit")\ndef submit(attempt_id: int, right: int, total: int):\n'
                                   '    return {"id": attempt_id, "score": score(right, total)}\n',
    "api/app/services/__init__.py": "",
    "api/app/services/scoring.py": "def score(right: int, total: int) -> float:\n    return round(10 * right / total, 2) if total else 0.0\n",
    "api/tests/test_scoring.py": "from app.services.scoring import score\n\n\ndef test_two_digits():\n    assert score(11, 15) == 7.33\n",
    "web/package.json": json.dumps({"name": "quiz-web", "version": "0.3.0", "scripts": {"dev": "next dev", "build": "next build", "test": "vitest run"},
                                    "dependencies": {"next": "16.0.0", "react": "19.2.0"}, "devDependencies": {"vitest": "3.0.0", "typescript": "5.7.0"}}, indent=2) + "\n",
    "web/pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
    "web/.gitignore": ".env\nnode_modules\n.next\n",
    "web/README.md": "# Quiz web\n\nStudents take quizzes here. Talks to the Quiz API through `NEXT_PUBLIC_API_URL`.\n",
    "web/lib/api.ts": "const base = process.env.NEXT_PUBLIC_API_URL\n\nexport type Quiz = { id: number; title: string; questions: string[] }\n\n"
                      "export async function getQuiz(id: number): Promise<Quiz> {\n  const r = await fetch(`${base}/quizzes/${id}`)\n  return r.json()\n}\n",
    "web/app/quiz/[id]/page.tsx": "import { getQuiz } from '../../../lib/api'\n\nexport default async function Page({ params }: { params: { id: string } }) {\n"
                                  "  const quiz = await getQuiz(Number(params.id))\n  return <h1>{quiz.title}</h1>\n}\n",
    "web/lib/share.ts": "import type { Quiz } from './api'\n\nexport const shareText = (q: Quiz) => `Try the quiz \"${q.title}\"`\n",
}
COMMITS = {"api": ["feat(quiz): QUIZ-3 read a quiz", "feat(attempt): QUIZ-7 submit an attempt", "fix(score): QUIZ-12 round to two digits"],
           "web": ["feat(home): QUIZ-4 list quizzes", "feat(quiz): QUIZ-9 show a quiz"]}

HISTORY = [
    ("memory", "Scores are computed on the server only", "QUIZ-12", "2026-09-14", "rounding, grade, points, web",
     "The score is computed in `api/app/services/scoring.py`; the web app only shows it.\n\n"
     "Why: two places gave two results (7.33 and 7.3), and students could change the value in the browser.\n\n"
     "Attempts from before 14 September 2026 keep their old score, because students have already seen it.\n"),
    ("memory", "Quiz title is shown to parents as well", "QUIZ-9", "2026-10-02", "share, name", "`web/lib/share.ts` puts the title into the text that is shared.\n"),
    ("backlog", "Rate limit on submit", "QUIZ-21", "2026-11-20", "throttle, abuse", "Priority: high\n\nBefore the next exam week: 5 submits a minute for each student.\n"),
    ("plan", "Import questions from a spreadsheet", "QUIZ-15", "2026-11-25", "excel, upload", "1. Read .xlsx and .csv\n2. Show what is wrong, row by row\n"),
]

ANSWERS = [(["answer", "--phase", "language"], "@@ answer Q1\nEnglish\n"),
           (["answer", "--phase", "language"], "@@ answer Q1q\nQuick\n"),
           (["quick", "--answers"], "@@ answer Q14\nGitHub flow\n@@ choices Q20\nJira\n@@ answer Q24\nNo\n@@ answer Q31b\nSQLite database\n"),
           # what Claude writes from the source during a real setup
           (["answer", "--phase", "context"], "@@ text context.summary\nQuiz app in two repositories: `api` (FastAPI) and `web` (Next.js). Students take quizzes, the API computes the scores.\n"
                           "@@ text repos.relations\n- `web` calls `api` over HTTP, only through `web/lib/api.ts`.\n"
                           "- No shared package: when the shape of an answer changes, change both repositories.\n")]


def run(args, cwd, text=None):
    r = subprocess.run(args, cwd=str(cwd), input=text or "", env=dict(os.environ, **WHO), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, encoding="utf-8", timeout=120)
    if r.returncode:
        raise RuntimeError("%s failed:\n%s" % (" ".join(map(str, args)), r.stdout[-2000:]))
    return r.stdout


def build(root, with_keel):
    """Create the project in the empty folder `root`."""
    root = Path(root)
    for name, text in FILES.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    for repo, messages in COMMITS.items():
        run(["git", "init", "-q", "-b", "main"], root / repo)
        run(["git", "add", "-A"], root / repo)
        for m in messages:
            run(["git", "commit", "-q", "--allow-empty", "-m", m], root / repo)
    (root / "api/.env").write_text(f"DATABASE_URL=postgres://quiz:{DB_PASSWORD}@db.internal:5432/quiz_staging\nMAIL_FROM=quiz@example.com\n", encoding="utf-8")
    if with_keel:
        for args, text in ANSWERS:
            run(SETUPCTL + ["--root", str(root)] + args, root, text)
        plan = json.loads(run(SETUPCTL + ["--root", str(root), "plan"], root))
        run(SETUPCTL + ["--root", str(root), "apply", "--staging", plan["staging"]], root, "{}")
        for kind, title, tickets, date, keywords, body in HISTORY:
            run([sys.executable, ".claude/keel/memdb/keel_memdb.py", "save", "--kind", kind, "--title", title, "--tickets", tickets, "--date", date,
                 "--keywords", keywords], root, body)
    return root
