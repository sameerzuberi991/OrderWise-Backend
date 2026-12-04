"""Where the Engine is assembled. The only place that knows which store,
trace sink, explainer and clock production uses."""
from contextlib import nullcontext

from fastapi import Depends
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.engine.core import Engine
from app.engine.explain import TemplateExplainer
from app.engine.explain_llm import LLMExplainer
from app.engine.ports import Clock, Explainer, utc_now
from app.engine.sql import SessionFactory, SqlEngineStore, SqlTraceSink


def _read_sessions(db: Session) -> SessionFactory:
    """Production: reads use a short session of their own, so the caller's connection
    is not tied up while the explanation is written.

    SQLite (tests only): every session shares one in-memory connection, and closing
    a second session would roll back the caller's unsaved work on it, so reads reuse
    the caller's session instead.
    """
    if db.get_bind().dialect.name == "sqlite":
        return lambda: nullcontext(db)
    return SessionLocal


def default_explainer() -> Explainer:
    """The LLM explainer when it is switched on and a model key is set; else the template."""
    settings = get_settings()
    has_model = any((p == "groq" and settings.groq_api_key) or (p == "claude" and settings.anthropic_api_key)
                    for p in settings.llm_provider_list)
    if settings.explainer.strip().lower() == "llm" and has_model:
        return LLMExplainer()
    return TemplateExplainer()


def build_engine(db: Session, *, explainer: Explainer | None = None, clock: Clock = utc_now) -> Engine:
    """An Engine whose traces join `db`'s transaction. The caller commits."""
    return Engine(store=SqlEngineStore(_read_sessions(db)), explainer=explainer or default_explainer(),
                  traces=SqlTraceSink(db), clock=clock)


def get_engine(db: Session = Depends(get_db)) -> Engine:
    """FastAPI dependency: `engine: Engine = Depends(get_engine)`. Shares the request's session."""
    return build_engine(db)
