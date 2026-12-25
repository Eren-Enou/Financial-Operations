from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.modules.identity.context import ContextDep
from app.modules.identity.models import Membership, Organization, User

router = APIRouter(tags=["Identity"])


class OrganizationOut(BaseModel):
    id: int
    name: str
    base_currency: str


class UserOut(BaseModel):
    id: int
    name: str
    role: str


class DevIdentityOut(BaseModel):
    user_id: int
    user_name: str
    role: str
    organization: OrganizationOut


class SessionOut(BaseModel):
    user: UserOut
    organization: OrganizationOut


@router.get("/dev/identities")
def list_dev_identities(request: Request) -> list[DevIdentityOut]:
    """Development only: every user and organization pair that the identity switch offers."""
    with request.app.state.session_factory() as session:
        rows = session.execute(
            select(Membership, Organization, User)
            .join(Organization, Organization.id == Membership.org_id)
            .join(User, User.id == Membership.user_id)
            .where(Membership.is_active.is_(True))
            .order_by(Organization.id, User.id)
        ).all()
    return [
        DevIdentityOut(
            user_id=user.id,
            user_name=user.name,
            role=membership.role,
            organization=OrganizationOut.model_validate(org, from_attributes=True),
        )
        for membership, org, user in rows
    ]


@router.get("/session")
def current_session(ctx: ContextDep) -> SessionOut:
    return SessionOut(
        user=UserOut(id=ctx.user.id, name=ctx.user.name, role=ctx.role),
        organization=OrganizationOut.model_validate(ctx.org, from_attributes=True),
    )


@router.get("/users")
def list_users(ctx: ContextDep) -> list[UserOut]:
    """The organization's active members, such as for assigning a task."""
    rows = ctx.session.execute(
        select(User, Membership.role)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.org_id == ctx.org.id, Membership.is_active.is_(True))
        .order_by(User.name)
    ).all()
    return [UserOut(id=user.id, name=user.name, role=role) for user, role in rows]
