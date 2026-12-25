"""Errors that the API reports to the user, each with a stable code and a plain message."""

from typing import Any


class DomainError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class NotFoundError(DomainError):
    status_code = 404

    def __init__(self, what: str) -> None:
        super().__init__("not_found", f"{what} was not found.")


class ConflictError(DomainError):
    status_code = 409


class AuthenticationError(DomainError):
    status_code = 401


class PermissionDeniedError(DomainError):
    status_code = 403


class ImmutableRecordError(RuntimeError):
    """Code tried to change or delete a record that must be preserved as imported."""


class TenantIsolationError(RuntimeError):
    """Code tried to read or write organization data outside the session's organization."""
