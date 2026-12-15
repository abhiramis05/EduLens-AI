from domain_types.roles import Role, ALLOWED_ROLES


class RoleError(Exception):
    pass


def normalize_role(role: str) -> Role:
    """
    Normalize and validate role strings coming from:
    - login form
    - session
    - API calls

    Ensures only allowed roles are accepted.
    """
    if not role:
        raise RoleError("Role is missing")

    role_clean = role.strip().lower()

    if role_clean not in ALLOWED_ROLES:
        raise RoleError(f"Invalid role: {role}")

    return role_clean  # type: ignore