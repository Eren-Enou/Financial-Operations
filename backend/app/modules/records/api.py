"""The version history of accounting records."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names
from app.modules.records.models import Credit, Invoice, Payment, RecordCorrection
from app.modules.records.service import RecordRef, record_refs, require

router = APIRouter(tags=["Records"])

RecordKind = Literal["invoice", "payment", "credit"]


class ChangeOut(BaseModel):
    label: str
    before: str | None
    after: str | None


class CorrectionOut(BaseModel):
    """An accepted correction: what changed, who accepted it, and both source rows."""

    id: int
    record: RecordRef
    from_version: int
    to_version: int
    changes: list[ChangeOut]
    before: dict[str, Any]
    after: dict[str, Any]
    reason: str
    accepted_by: str | None
    accepted_at: datetime
    import_id: int
    previous_source_record_id: int
    source_record_id: int


def corrections_out(ctx: Context, corrections: Iterable[RecordCorrection]) -> list[CorrectionOut]:
    found = list(corrections)
    names = member_names(ctx.session)
    refs = record_refs(ctx.session, {(c.entity_type, c.entity_id) for c in found})
    return [
        CorrectionOut(
            id=c.id,
            record=refs[(c.entity_type, c.entity_id)],
            from_version=c.from_version,
            to_version=c.to_version,
            changes=[ChangeOut(**change) for change in c.changes],
            before={k: v for k, v in c.before.items() if k != "fingerprint"},
            after={k: v for k, v in c.after.items() if k != "fingerprint"},
            reason=c.reason,
            accepted_by=names.get(c.accepted_by_id),
            accepted_at=c.created_at,
            import_id=c.batch_id,
            previous_source_record_id=c.previous_source_record_id,
            source_record_id=c.source_record_id,
        )
        for c in found
    ]


@router.get("/records/{kind}/{record_id}/corrections")
def record_history(ctx: ContextDep, kind: RecordKind, record_id: int) -> list[CorrectionOut]:
    """Every accepted correction to one record, oldest first."""
    models: dict[str, type[Invoice] | type[Payment] | type[Credit]] = {
        "invoice": Invoice,
        "payment": Payment,
        "credit": Credit,
    }
    require(ctx.session, models[kind], record_id, f"That {kind}")
    return corrections_out(
        ctx,
        ctx.session.scalars(
            select(RecordCorrection)
            .where(RecordCorrection.entity_type == kind, RecordCorrection.entity_id == record_id)
            .order_by(RecordCorrection.to_version)
        ),
    )
