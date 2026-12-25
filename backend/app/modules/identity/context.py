"""Who is asking, and for which organization.

DEVELOPMENT ONLY. The caller names a user and an organization in two headers and is believed.
That is an identity switch for local work, not authentication, and `app.main` refuses to start
outside a development or test environment because of it. The membership check below is real and
stays when sign-in replaces the headers.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import scope_to
from app.errors import AuthenticationError, PermissionDeniedError
from app.modules.identity.models import Membership, Organization, User


@dataclass(frozen=True, slots=True)
class Context:
    session: Session  # Scoped to `org`.
    org: Organization
    user: User
    role: str
    today: date


def get_context(
    request: Request,
    x_dev_user_id: Annotated[int | None, Header()] = None,
    x_organization_id: Annotated[int | None, Header()] = None,
) -> Iterator[Context]:
    if x_dev_user_id is None or x_organization_id is None:
        raise AuthenticationError(
            "identity_required", "Choose a development user and an organization first."
        )
    with request.app.state.session_factory() as session:
        row = session.execute(
            select(Membership, Organization, User)
            .join(Organization, Organization.id == Membership.org_id)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.user_id == x_dev_user_id,
                Membership.org_id == x_organization_id,
                Membership.is_active.is_(True),
            )
        ).one_or_none()
        if row is None:
            # The same answer whether or not the organization exists.
            raise PermissionDeniedError(
                "no_access", "This user doesn't have access to that organization."
            )
        membership, org, user = row
        scope_to(session, org.id)
        yield Context(
            session=session,
            org=org,
            user=user,
            role=membership.role,
            today=request.app.state.settings.current_date(),
        )


ContextDep = Annotated[Context, Depends(get_context)]
