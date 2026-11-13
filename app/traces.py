"""Save and read decision traces. The engine and reconciliation both log here."""
import uuid

from sqlalchemy.orm import Session

from app import models
from app.contracts import DecisionTrace


def record_trace(db: Session, trace: DecisionTrace) -> uuid.UUID:
    """Insert one trace and return its id (use it as `Decision.trace_id`)."""
    row = models.DecisionTrace(
        id=trace.id or uuid.uuid4(),
        kind=trace.kind.value,
        action=trace.action,
        retailer_id=trace.retailer_id,
        inputs=trace.inputs,
        rules_fired=trace.rules_fired,
        outcome=trace.outcome,
        explanation=trace.explanation,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=trace.latency_ms,
    )
    db.add(row)
    db.commit()
    return row.id


def get_trace(db: Session, trace_id: uuid.UUID) -> DecisionTrace | None:
    row = db.get(models.DecisionTrace, trace_id)
    return DecisionTrace.model_validate(row) if row else None
