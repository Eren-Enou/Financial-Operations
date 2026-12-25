"""Lookups shared by the modules that refer to accounting records."""

from collections import defaultdict
from collections.abc import Iterable

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Base
from app.errors import NotFoundError
from app.modules.records.models import Credit, Customer, Invoice, Payment


class RecordRef(BaseModel):
    """A link to an accounting record, with the name that people know it by."""

    type: str
    id: int
    label: str


def require[T: Base](session: Session, model: type[T], record_id: int, what: str) -> T:
    """Load a record of the session's organization, or answer that it doesn't exist."""
    record = session.scalars(
        select(model).where(model.id == record_id)  # type: ignore[attr-defined]
    ).one_or_none()
    if record is None:
        raise NotFoundError(what)
    return record


def customer_names(session: Session) -> dict[int, str]:
    return {i: name for i, name in session.execute(select(Customer.id, Customer.name))}


def record_refs(
    session: Session, records: Iterable[tuple[str, int]]
) -> dict[tuple[str, int], RecordRef]:
    wanted: dict[str, set[int]] = defaultdict(set)
    for entity_type, entity_id in records:
        wanted[entity_type].add(entity_id)
    refs = {}
    for entity_type, id_column, label in (
        ("customer", Customer.id, Customer.name),
        ("invoice", Invoice.id, Invoice.number),
        ("payment", Payment.id, Payment.external_id),
        ("credit", Credit.id, Credit.external_id),
    ):
        if ids := wanted.get(entity_type):
            for row_id, text in session.execute(select(id_column, label).where(id_column.in_(ids))):
                refs[(entity_type, row_id)] = RecordRef(type=entity_type, id=row_id, label=text)
    return refs
