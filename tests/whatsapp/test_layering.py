"""Keeps the WhatsApp module's layers apart.

Each file may only import what its layer allows: no SQL in the service, no
business logic in the router, outbound HTTP only in sender.py. The check reads
imports with `ast`, so it needs no database, Redis or network, and it also sees
imports made inside functions.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

WEB = {"fastapi", "starlette"}
SQL = {"sqlalchemy", "psycopg"}
REDIS = {"redis", "app.redis_client"}
HTTP = {"httpx", "requests", "aiohttp", "urllib.request"}
LLM = {"groq", "anthropic", "openai"}  # only llm.py talks to a model provider
ML = {"sentence_transformers", "torch", "transformers"}  # only embeddings.py loads a local model
DATA = {"app.db", "app.models", "app.whatsapp.repository", "app.whatsapp.session", "app.whatsapp.sender",
        "app.whatsapp.llm", "app.whatsapp.embeddings"}

# Every WhatsApp file and what it must not import. A rule also covers what is
# inside it: "sqlalchemy" catches "sqlalchemy.select" and "sqlalchemy.orm.Session".
FORBIDDEN = {
    "app/routers/whatsapp.py": SQL | REDIS | HTTP | LLM | DATA,
    "app/whatsapp/__init__.py": WEB | SQL | REDIS | HTTP | LLM,
    "app/whatsapp/service.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.routers"},
    "app/whatsapp/menu.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.whatsapp.service", "app.routers"},
    "app/whatsapp/replies.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.whatsapp.service", "app.routers"},
    "app/whatsapp/prompts.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.whatsapp.service",
                                                                        "app.whatsapp.menu", "app.routers"},
    "app/whatsapp/templates.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.whatsapp.service", "app.routers"},
    # Messages we start: the session and the sender, like the service, but never the service itself.
    "app/whatsapp/outreach.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.models", "app.whatsapp.repository",
                                                                  "app.whatsapp.service", "app.routers"},
    "app/whatsapp/repository.py": WEB | REDIS | HTTP | LLM | {"app.whatsapp.service", "app.routers"},
    "app/whatsapp/session.py": WEB | SQL | HTTP | LLM | {"app.db", "app.whatsapp.service",
                                                         "app.whatsapp.repository", "app.routers"},
    "app/whatsapp/sender.py": WEB | SQL | REDIS | LLM | {"app.db", "app.whatsapp.service", "app.routers"},
    "app/whatsapp/llm.py": WEB | SQL | REDIS | HTTP | (DATA - {"app.whatsapp.llm"}) | {"app.whatsapp.service",
                                                                                       "app.routers"},
    "app/whatsapp/embeddings.py": WEB | SQL | REDIS | HTTP | LLM | (DATA - {"app.whatsapp.embeddings"})
                                  | {"app.whatsapp.service", "app.routers"},
    "app/whatsapp/types.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.models", "app.whatsapp",
                                                               "app.routers"},
    # Tasks only hand over to one service function, so no data access of their own.
    # The task opens the database session (app.db) and hands it to one service function.
    "app/tasks/whatsapp_tasks.py": WEB | SQL | REDIS | HTTP | LLM | (DATA - {"app.db"}) | {"app.routers",
                                                                                          "app.identity"},
}
FORBIDDEN = {path: rules if path == "app/whatsapp/embeddings.py" else rules | ML for path, rules in FORBIDDEN.items()}

# Exceptions. The service may name the Session type on a `db` parameter; the
# queries themselves live in repository.py.
ALLOWED = {
    "app/whatsapp/service.py": {"sqlalchemy.orm.Session"},
}


def _imports(rel_path: str, source: str) -> set[str]:
    """Every module, or module.name for `from` imports, with relative imports made absolute."""
    package = rel_path.removesuffix(".py").replace("/", ".").rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                base = f"{parent}.{base}" if base else parent
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def _matches(name: str, rules: set[str]) -> bool:
    return any(name == rule or name.startswith(rule + ".") for rule in rules)


def violations(rel_path: str, source: str) -> list[str]:
    forbidden, allowed = FORBIDDEN[rel_path], ALLOWED.get(rel_path, set())
    return sorted(name for name in _imports(rel_path, source)
                  if _matches(name, forbidden) and not _matches(name, allowed))


def test_the_checker_catches_forbidden_imports():
    source = "from sqlalchemy import select\nfrom sqlalchemy.orm import Session\nimport httpx\n"
    assert violations("app/whatsapp/service.py", source) == ["httpx", "sqlalchemy.select"]
    assert violations("app/whatsapp/session.py", "from . import repository") == ["app.whatsapp.repository"]
    assert violations("app/whatsapp/service.py", "def f():\n    import fastapi\n") == ["fastapi"]


@pytest.mark.parametrize("rel_path", sorted(FORBIDDEN))
def test_each_whatsapp_file_imports_only_what_its_layer_allows(rel_path):
    path = ROOT / rel_path
    assert path.exists(), f"{rel_path} is listed in FORBIDDEN but does not exist"
    assert violations(rel_path, path.read_text(encoding="utf-8")) == []


def test_every_whatsapp_file_has_a_layer():
    files = {p.relative_to(ROOT).as_posix() for p in (ROOT / "app" / "whatsapp").glob("*.py")}
    unlisted = sorted(files - FORBIDDEN.keys())
    assert not unlisted, f"Add these to FORBIDDEN with their layer's rules: {unlisted}"


def test_shared_formats_are_not_redefined_in_the_whatsapp_module():
    contracts = ast.parse((ROOT / "app" / "contracts.py").read_text(encoding="utf-8"))
    shared = {n.name for n in ast.walk(contracts) if isinstance(n, ast.ClassDef)}
    for rel_path in FORBIDDEN:
        tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
        clashes = shared & {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
        assert not clashes, f"{rel_path} redefines {sorted(clashes)}; import them from app.contracts"
