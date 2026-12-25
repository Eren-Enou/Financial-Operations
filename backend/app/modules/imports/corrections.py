"""Changes to stored records that a file proposes.

A planner turns a row that disagrees with a stored record into a `Proposal`. A person reviews
it and accepts it, or it stays what it is: a reported conflict. Accepting one stores a
`RecordCorrection` with both versions and moves the record to its next version, in the same
transaction. The records table therefore always holds the one version that counts.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit import service as audit
from app.modules.imports.models import SourceRecord
from app.modules.imports.types import RowStatus, Severity
from app.modules.records.models import Allocation, Credit, Invoice, Payment, RecordCorrection
from app.money import to_text

if TYPE_CHECKING:
    from app.modules.imports.planner import PlannedRow

MODELS: dict[str, type[Invoice] | type[Payment] | type[Credit]] = {
    "invoice": Invoice,
    "payment": Payment,
    "credit": Credit,
}

# Described and stored, but they change no balance and no finding.
_DESCRIPTIVE = frozenset({"memo", "method", "reason", "fingerprint"})

# Ends the message of a conflict until somebody accepts the correction.
UNDECIDED = "Nothing changes unless you accept this correction."

Snapshot = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Line:
    """An amount applied to an invoice, as a file states it."""

    reference: str
    amount: int
    applied_on: date

    @property
    def key(self) -> tuple[str, int, date]:
        return (self.reference.casefold(), self.amount, self.applied_on)


@dataclass(frozen=True, slots=True)
class NewLine:
    row_number: int
    line: Line
    invoice_id: int | None
    unresolved_reason: str | None


@dataclass(frozen=True, slots=True)
class Change:
    """One difference, in words. Null means blank."""

    label: str
    before: str | None
    after: str | None


@dataclass(slots=True)
class Proposal:
    entity_type: str
    entity_id: int
    label: str
    customer_id: int  # Where the record is now.
    from_version: int
    before: Snapshot
    after: Snapshot
    values: dict[str, Any]  # The record's fields and their new values.
    changes: list[Change]
    rows: "list[PlannedRow]"
    affects_from: date | None  # Balances for this date and later can change. Null: none do.
    cautions: list[str] = field(default_factory=list)
    retired: list[Allocation] = field(default_factory=list)
    added: list[NewLine] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.entity_type}:{self.entity_id}"

    @property
    def digest(self) -> str:
        """Names exactly this change to exactly this version. What a person accepts is this."""
        added = [(n.line.key, n.invoice_id, n.unresolved_reason) for n in self.added]
        parts = [
            self.key,
            self.from_version,
            self.before,
            self.after,
            sorted(a.id for a in self.retired),
            sorted(added, key=repr),
        ]
        text = json.dumps(parts, default=str, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()


def invoice_snapshot(record: Any) -> Snapshot:
    """`record` is an invoice or anything with its fields."""
    return {
        "customer_id": record.customer_id,
        "number": record.number,
        "issued_on": record.issued_on.isoformat(),
        "due_on": record.due_on.isoformat() if record.due_on else None,
        "amount": to_text(record.amount_minor, record.currency),
        "currency": record.currency,
        "memo": record.memo,
        "reversed_on": record.reversed_on.isoformat() if record.reversed_on else None,
        "fingerprint": record.fingerprint,
    }


def settlement_snapshot(
    *,
    customer_id: int,
    external_id: str,
    dated_on: date,
    amount: int,
    currency: str,
    reversed_on: date | None,
    details: Mapping[str, str | None],
    lines: Iterable[Line],
) -> Snapshot:
    return {
        "customer_id": customer_id,
        "external_id": external_id,
        "dated_on": dated_on.isoformat(),
        "amount": to_text(amount, currency),
        "currency": currency,
        "reversed_on": reversed_on.isoformat() if reversed_on else None,
        **details,
        "applied": [
            {
                "invoice": line.reference,
                "amount": to_text(line.amount, currency),
                "applied_on": line.applied_on.isoformat(),
            }
            for line in sorted(lines, key=lambda n: n.key)
        ],
    }


def same_content(one: Snapshot, other: Snapshot) -> bool:
    """Whether two versions agree on everything that balances and findings depend on."""

    def core(snapshot: Snapshot) -> Snapshot:
        return {k: v for k, v in snapshot.items() if k not in _DESCRIPTIVE}

    return core(one) == core(other)


def corrections_by_record(session: Session, entity_type: str) -> dict[int, list[RecordCorrection]]:
    found: dict[int, list[RecordCorrection]] = {}
    for correction in session.scalars(
        select(RecordCorrection)
        .where(RecordCorrection.entity_type == entity_type)
        .order_by(RecordCorrection.id)
    ):
        found.setdefault(correction.entity_id, []).append(correction)
    return found


def superseded_caution(after: Snapshot, history: Iterable[RecordCorrection]) -> str | None:
    for correction in history:
        if same_content(after, correction.before):
            return (
                f"These are the values from before a correction was accepted on "
                f"{correction.created_at:%Y-%m-%d} (version {correction.from_version}). "
                "The file may be an older export. Accepting it undoes that correction."
            )
    return None


def older_file_caution(session: Session, batch_id: int, source_ids: Iterable[int]) -> str | None:
    newest = session.scalars(
        select(SourceRecord.batch_id)
        .where(SourceRecord.id.in_(set(source_ids)))
        .order_by(SourceRecord.batch_id.desc())
        .limit(1)
    ).first()
    if newest is None or newest <= batch_id:
        return None
    return (
        f"The stored values come from import {newest}, which was uploaded after this file. "
        "This file may be out of date."
    )


def _load(session: Session, proposal: Proposal) -> Invoice | Payment | Credit:
    model = MODELS[proposal.entity_type]
    record = session.scalars(select(model).where(model.id == proposal.entity_id)).one()
    assert isinstance(record, Invoice | Payment | Credit)
    return record


def apply_proposals(
    session: Session,
    proposals: Iterable[Proposal],
    sources: dict[int, SourceRecord],
    *,
    batch_id: int,
    actor_id: int,
    reason: str,
) -> list[RecordCorrection]:
    """Move each record to its next version, and keep the one it replaces."""
    applied = []
    for proposal in proposals:
        record = _load(session, proposal)
        source = sources[proposal.rows[0].number]
        correction = RecordCorrection(
            entity_type=proposal.entity_type,
            entity_id=proposal.entity_id,
            from_version=proposal.from_version,
            to_version=proposal.from_version + 1,
            before=proposal.before,
            after=proposal.after,
            changes=[
                {"label": c.label, "before": c.before, "after": c.after} for c in proposal.changes
            ],
            reason=reason,
            previous_source_record_id=record.source_record_id,
            source_record_id=source.id,
            batch_id=batch_id,
            accepted_by_id=actor_id,
        )
        session.add(correction)
        for name, value in proposal.values.items():
            setattr(record, name, value)
        record.version = proposal.from_version + 1
        record.source_record_id = source.id
        # Together, or the guard in app.db refuses the change to the record.
        session.flush()

        for allocation in proposal.retired:
            allocation.retired_by_id = correction.id
        for new in proposal.added:
            session.add(
                Allocation(
                    **{f"{proposal.entity_type}_id": record.id},
                    invoice_id=new.invoice_id,
                    invoice_reference=new.line.reference,
                    unresolved_reason=new.unresolved_reason,
                    amount_minor=new.line.amount,
                    applied_on=new.line.applied_on,
                    source_record_id=sources[new.row_number].id,
                )
            )
        for row in proposal.rows:
            row.status = RowStatus.CORRECTED
            row.issues[:] = [
                replace(
                    issue,
                    message=issue.message.replace(UNDECIDED, "Accepted as a correction."),
                    severity=Severity.INFO,
                )
                if issue.code == "conflicts_with_existing"
                else issue
                for issue in row.issues
            ]
        changes = "; ".join(
            f"{c.label}: {c.before or 'blank'} to {c.after or 'blank'}" for c in proposal.changes
        )
        audit.record(
            session,
            actor_id=actor_id,
            action="record.corrected",
            entity_type=proposal.entity_type,
            entity_id=proposal.entity_id,
            summary=f"Accepted a correction to {proposal.label}. {changes}",
            details={
                "correction_id": correction.id,
                "from_version": correction.from_version,
                "to_version": correction.to_version,
                "changes": correction.changes,
                "reason": reason,
                "import": batch_id,
                "rows": [row.number for row in proposal.rows],
            },
        )
        applied.append(correction)
    session.flush()
    return applied
