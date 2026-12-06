"""Keeps the messaging module's layers apart.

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
DATA = {"app.db", "app.models", "app.messaging.repository", "app.messaging.session", "app.messaging.sender",
        "app.messaging.llm", "app.messaging.embeddings"}

# Every messaging file and what it must not import. A rule also covers what is
# inside it: "sqlalchemy" catches "sqlalchemy.select" and "sqlalchemy.orm.Session".
FORBIDDEN = {
    # The chat routes may open a database session (app.db) to hand to ingest, nothing more.
    "app/routers/messages.py": SQL | REDIS | HTTP | LLM | (DATA - {"app.db"}),
    "app/messaging/__init__.py": WEB | SQL | REDIS | HTTP | LLM,
    "app/messaging/service.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.routers"},
    # Each login's assistant chat: a service like the ordering agent, no SQL or Redis of its own.
    "app/messaging/assistant.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.routers", "app.messaging.service"},
    "app/messaging/menu.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.messaging.service", "app.routers"},
    "app/messaging/replies.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.messaging.service", "app.routers"},
    "app/messaging/prompts.py": WEB | SQL | REDIS | HTTP | LLM | DATA | {"app.messaging.service",
                                                                        "app.messaging.menu", "app.routers"},
    # Receiving a chat message, in the request: storage, Redis and the queue through their modules.
    "app/messaging/ingest.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.messaging.service", "app.routers"},
    # Messages we start: the session and the sender, like the service, but never the service itself.
    "app/messaging/outreach.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.models", "app.messaging.service",
                                                                  "app.routers"},
    "app/messaging/repository.py": WEB | REDIS | HTTP | LLM | {"app.messaging.service", "app.routers"},
    "app/messaging/session.py": WEB | SQL | HTTP | LLM | {"app.db", "app.messaging.service",
                                                         "app.messaging.repository", "app.routers"},
    # Stores the message (opening its own session when given none) and publishes it through session.py.
    "app/messaging/sender.py": WEB | SQL | REDIS | HTTP | LLM | {"app.messaging.service", "app.routers"},
    "app/messaging/llm.py": WEB | SQL | REDIS | HTTP | (DATA - {"app.messaging.llm"}) | {"app.messaging.service",
                                                                                       "app.routers"},
    "app/messaging/embeddings.py": WEB | SQL | REDIS | HTTP | LLM | (DATA - {"app.messaging.embeddings"})
                                  | {"app.messaging.service", "app.routers"},
    "app/messaging/types.py": WEB | SQL | REDIS | HTTP | LLM | {"app.db", "app.models", "app.messaging",
                                                               "app.routers"},
    # Tasks only hand over to one service function, so no data access of their own.
    # The task opens the database session (app.db) and hands it to one service function.
    "app/tasks/messaging_tasks.py": WEB | SQL | REDIS | HTTP | LLM | (DATA - {"app.db"}) | {"app.routers",
                                                                                          "app.identity"},
}
FORBIDDEN = {path: rules if path == "app/messaging/embeddings.py" else rules | ML for path, rules in FORBIDDEN.items()}

# Exceptions. These may name the Session type on a `db` parameter; the
# queries themselves live in repository.py.
ALLOWED = {path: {"sqlalchemy.orm.Session"} for path in (
    "app/messaging/service.py", "app/messaging/assistant.py", "app/messaging/ingest.py", "app/messaging/outreach.py", "app/messaging/sender.py",
    "app/routers/messages.py")}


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
    assert violations("app/messaging/service.py", source) == ["httpx", "sqlalchemy.select"]
    assert violations("app/messaging/session.py", "from . import repository") == ["app.messaging.repository"]
    assert violations("app/messaging/service.py", "def f():\n    import fastapi\n") == ["fastapi"]


@pytest.mark.parametrize("rel_path", sorted(FORBIDDEN))
def test_each_messaging_file_imports_only_what_its_layer_allows(rel_path):
    path = ROOT / rel_path
    assert path.exists(), f"{rel_path} is listed in FORBIDDEN but does not exist"
    assert violations(rel_path, path.read_text(encoding="utf-8")) == []


def test_every_messaging_file_has_a_layer():
    files = {p.relative_to(ROOT).as_posix() for p in (ROOT / "app" / "messaging").glob("*.py")}
    unlisted = sorted(files - FORBIDDEN.keys())
    assert not unlisted, f"Add these to FORBIDDEN with their layer's rules: {unlisted}"


def test_shared_formats_are_not_redefined_in_the_messaging_module():
    contracts = ast.parse((ROOT / "app" / "contracts.py").read_text(encoding="utf-8"))
    shared = {n.name for n in ast.walk(contracts) if isinstance(n, ast.ClassDef)}
    for rel_path in FORBIDDEN:
        tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
        clashes = shared & {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
        assert not clashes, f"{rel_path} redefines {sorted(clashes)}; import them from app.contracts"
