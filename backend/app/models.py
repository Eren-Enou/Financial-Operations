"""Every mapped model, imported in one place so that metadata is complete."""

from app.db import Base
from app.modules.audit.models import AuditEvent
from app.modules.exceptions.models import (
    DetectionRun,
    ExceptionEvent,
    ExceptionLink,
    FinancialException,
)
from app.modules.identity.models import Membership, Organization, User
from app.modules.imports.models import ImportBatch, SourceRecord
from app.modules.records.models import Allocation, Credit, Customer, Invoice, Payment
from app.modules.workflow.models import Correspondence, PromiseToPay, Task, TaskNote

__all__ = [
    "Allocation",
    "AuditEvent",
    "Base",
    "Correspondence",
    "Credit",
    "Customer",
    "DetectionRun",
    "ExceptionEvent",
    "ExceptionLink",
    "FinancialException",
    "ImportBatch",
    "Invoice",
    "Membership",
    "Organization",
    "Payment",
    "PromiseToPay",
    "SourceRecord",
    "Task",
    "TaskNote",
    "User",
]
