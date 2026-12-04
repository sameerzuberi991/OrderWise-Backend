"""The trace explorer (Faizan): every logged decision of the engine and of
reconciliation, for the distributor to inspect, debug and, in FYP-II, evaluate.
Read-only."""
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts import DecisionTrace
from app.db import get_db
from app.deps import require_role
from app.engine.ports import PKT
from app.models import DecisionTrace as TraceRow
from app.models import Retailer

router = APIRouter(prefix="/traces", tags=["traces"], dependencies=[Depends(require_role("distributor"))])


class TraceSummary(BaseModel):
    id: UUID
    created_at: datetime
    kind: str
    action: str
    retailer_id: Optional[int]
    retailer: Optional[str]
    explanation: str
    model: Optional[str]       # null = template wording
    prompt_version: Optional[str]
    latency_ms: Optional[int]


class TracePage(BaseModel):
    total: int                 # traces matching the filters
    actions: list[str]         # every action on record, for the filter
    traces: list[TraceSummary]


class TraceDetail(DecisionTrace):
    retailer: Optional[str] = None


@router.get("", response_model=TracePage)
def list_traces(kind: Optional[Literal["engine", "reconciliation"]] = None, action: Optional[str] = None,
                retailer_id: Optional[int] = None, on: Optional[date] = Query(None, description="A day, Pakistan time"),
                limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    """Recent decisions, newest first, filtered by kind, action, retailer and day."""
    # The list never needs inputs or outcome (the large JSON), so only these columns are read.
    columns = (TraceRow.id, TraceRow.created_at, TraceRow.kind, TraceRow.action, TraceRow.retailer_id,
               Retailer.name.label("retailer"), TraceRow.explanation, TraceRow.model, TraceRow.prompt_version,
               TraceRow.latency_ms)
    query = select(*columns).outerjoin(Retailer, Retailer.id == TraceRow.retailer_id)
    if kind:
        query = query.where(TraceRow.kind == kind)
    if action:
        query = query.where(TraceRow.action == action)
    if retailer_id is not None:
        query = query.where(TraceRow.retailer_id == retailer_id)
    if on is not None:
        start = datetime.combine(on, time(0), tzinfo=PKT)
        query = query.where(TraceRow.created_at >= start, TraceRow.created_at < start + timedelta(days=1))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(TraceRow.created_at.desc(), TraceRow.id).limit(limit)).mappings().all()
    actions = list(db.scalars(select(TraceRow.action).distinct().order_by(TraceRow.action)))
    return TracePage(total=total, actions=actions, traces=[TraceSummary(**row) for row in rows])


@router.get("/{trace_id}", response_model=TraceDetail)
def get_trace(trace_id: UUID, db: Session = Depends(get_db)):
    """One decision in full: inputs, rules fired, outcome, explanation, model and prompt version."""
    row = db.get(TraceRow, trace_id)
    if row is None:
        raise HTTPException(404, "No such decision.")
    retailer = db.get(Retailer, row.retailer_id) if row.retailer_id else None
    return TraceDetail(**DecisionTrace.model_validate(row).model_dump(), retailer=retailer.name if retailer else None)
