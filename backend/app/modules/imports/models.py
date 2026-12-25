"""Uploaded files and their rows, kept exactly as received."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now


class ImportBatch(OrgScoped, Base):
    __tablename__ = "import_batches"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        # The same file can be committed once per organization and record type.
        Index(
            "uq_import_batches_committed_file",
            "org_id",
            "record_type",
            "file_sha256",
            unique=True,
            sqlite_where=text("status = 'committed'"),
            postgresql_where=text("status = 'committed'"),
        ),
        org_fk("created_by_id", "memberships", "user_id"),
        org_fk("committed_by_id", "memberships", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    record_type: Mapped[str] = mapped_column(String(20))
    filename: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_size: Mapped[int]
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    encoding: Mapped[str] = mapped_column(String(20))
    date_format: Mapped[str] = mapped_column(String(20))
    headers: Mapped[list[str]] = mapped_column(JSON)
    mapping: Mapped[dict[str, str | None]] = mapped_column(JSON)
    notices: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="previewed")
    total_rows: Mapped[int] = mapped_column(default=0)
    accepted_rows: Mapped[int] = mapped_column(default=0)
    rejected_rows: Mapped[int] = mapped_column(default=0)
    conflict_rows: Mapped[int] = mapped_column(default=0)
    already_imported_rows: Mapped[int] = mapped_column(default=0)
    warning_rows: Mapped[int] = mapped_column(default=0)
    corrected_rows: Mapped[int] = mapped_column(default=0, server_default="0")
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    committed_by_id: Mapped[int | None] = mapped_column(BigId)
    committed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    version: Mapped[int] = mapped_column(default=1)

    # Two people can't act on the same preview: the second update finds another version.
    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012
    __immutable__ = frozenset({"org_id", "record_type", "filename", "file_sha256", "content"})


class SourceRecord(OrgScoped, Base):
    """One data row of an uploaded file. `raw` holds each cell's text, untouched."""

    __tablename__ = "source_records"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("batch_id", "row_number"),
        Index("ix_source_records_entity", "org_id", "entity_type", "entity_id"),
        org_fk("batch_id", "import_batches"),
    )
    __immutable__ = frozenset({"org_id", "batch_id", "row_number", "raw"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    batch_id: Mapped[int] = mapped_column(BigId)
    row_number: Mapped[int]  # As a spreadsheet shows it: the header is row 1.
    raw: Mapped[dict[str, str]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20))
    issues: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    entity_type: Mapped[str | None] = mapped_column(String(20))
    entity_id: Mapped[int | None] = mapped_column(BigId)
