from models.user import User
from ontology.permissions import OntologyPermissionEngine, RoleType

permission_engine = OntologyPermissionEngine()

_ROLE_MAP = {
    "admin": RoleType.COMMITTEE,
    "cfo": RoleType.COMMITTEE,
    "finance_bp": RoleType.CENTER_BP,
    "center_manager": RoleType.CENTER_GM,
    "dept_head": RoleType.DEPT_HEAD,
    "employee": RoleType.EMPLOYEE,
}


def ontology_role(user: User) -> RoleType:
    return _ROLE_MAP[user.role]


def filter_response_fields(user: User, object_type: str, data: dict) -> dict:
    return permission_engine.filter_object_fields(ontology_role(user), object_type, data)
