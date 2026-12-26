from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from models.user import User, UserRole
from models.expense import ExpenseReport
from api.auth import _resolve_user_from_token

security_scheme = HTTPBearer(auto_error=False)

_GLOBAL_ROLES = {UserRole.CFO.value, UserRole.ADMIN.value, "cfo", "admin"}


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Extract and validate current user from JWT token in Authorization header.

    Returns a User object or raises 401.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    user = await _resolve_user_from_token(token, db)
    require_roles(user, *UserRole)
    return user


def get_center_filter_for_user(user: User) -> str | None:
    """Determine center_id filter based on user role.

    - employee / dept_head: filter by their center_id
    - center_manager: filter by their center_id
    - cfo / admin: no filter (see all)
    """
    if user.role in _GLOBAL_ROLES:
        return None
    if not user.center_id:
        raise HTTPException(status_code=403, detail="User has no center assignment")
    return user.center_id


def require_roles(user: User, *roles: str) -> None:
    """Raise 403 unless user.role is one of the allowed role values."""
    allowed = {r.value if isinstance(r, UserRole) else str(r) for r in roles}
    if user.role not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )


def resolve_effective_center_id(
    user: User,
    requested_center_id: str | None = None,
    *,
    required: bool = False,
) -> str | None:
    """Resolve center scope for list/aggregate APIs.

    Non-global roles are forced to their own center_id (403 if requesting another).
    CFO/admin may pass requested_center_id or see all (None).
    """
    scoped = get_center_filter_for_user(user)
    if scoped is not None:
        if requested_center_id and requested_center_id != scoped:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cannot access another center",
            )
        return scoped

    if required and not requested_center_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="center_id is required",
        )
    return requested_center_id


async def require_group_finance(user: User = Depends(get_current_user)) -> None:
    require_roles(user, UserRole.ADMIN, UserRole.CFO)


def expense_scope(user: User) -> list:
    center = get_center_filter_for_user(user)
    if center is None:
        return []
    conditions = [ExpenseReport.center_id == center]
    if user.role == UserRole.EMPLOYEE:
        conditions.append(ExpenseReport.applicant_id == user.user_id)
    elif user.role == UserRole.DEPT_HEAD:
        conditions.append(ExpenseReport.department_id == user.department_id if user.department_id
                          else ExpenseReport.applicant_id == user.user_id)
    return conditions


async def scoped_expense(db: AsyncSession, user: User, expense_id: str) -> ExpenseReport:
    from sqlalchemy import select

    result = await db.execute(select(ExpenseReport).where(ExpenseReport.expense_id == expense_id, *expense_scope(user)))
    expense = result.scalar_one_or_none()
    if expense is None:
        raise HTTPException(404, "报销单不存在或不可见")
    return expense
