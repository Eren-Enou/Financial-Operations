from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import ORG_KEY
from app.modules.identity.models import Membership, User


def member_names(session: Session) -> dict[int, str]:
    """Names of everyone who is or was a member of the session's organization."""
    rows = session.execute(
        select(User.id, User.name)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.org_id == session.info[ORG_KEY])
    )
    return {user_id: name for user_id, name in rows}
