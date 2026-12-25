from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.modules.audit.models import AuditEvent
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names

router = APIRouter(tags=["Audit"])


class AuditEventOut(BaseModel):
    id: int
    actor: str | None  # Null when the system acted by itself.
    action: str
    entity_type: str
    entity_id: int | None
    summary: str
    details: dict[str, Any]
    created_at: datetime


def recent_events(
    ctx: Context, limit: int, entity_type: str | None = None, entity_id: int | None = None
) -> list[AuditEventOut]:
    query = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if entity_type is not None:
        query = query.where(AuditEvent.entity_type == entity_type)
    if entity_id is not None:
        query = query.where(AuditEvent.entity_id == entity_id)
    names = member_names(ctx.session)
    return [
        AuditEventOut(
            id=event.id,
            actor=names.get(event.actor_id) if event.actor_id is not None else None,
            action=event.action,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            summary=event.summary,
            details=event.details,
            created_at=event.created_at,
        )
        for event in ctx.session.scalars(query)
    ]


@router.get("/audit")
def list_audit_events(
    ctx: ContextDep,
    entity_type: str | None = None,
    entity_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditEventOut]:
    return recent_events(ctx, limit, entity_type, entity_id)
