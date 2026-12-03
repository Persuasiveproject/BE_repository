from accounts.models import User
from debates.api_contract import ContractError

from .models import Space, SpaceMember


MANAGER_ROLES = (SpaceMember.Role.OWNER, SpaceMember.Role.MANAGER)


def get_active_membership(space_id, user):
    if user is None or not user.is_authenticated or user.status != User.Status.ACTIVE:
        return None
    return (
        SpaceMember.objects.select_related("space")
        .filter(space_id=space_id, user_id=user.pk, status=SpaceMember.Status.ACTIVE)
        .first()
    )


def require_space_member(
    space_id,
    user,
    *,
    manager_only=False,
    owner_only=False,
    active_space_only=False,
):
    if user is None or not user.is_authenticated:
        raise ContractError(401, "AUTHENTICATION_REQUIRED", "Sign in to continue.")
    if user.status != User.Status.ACTIVE:
        raise ContractError(403, "FORBIDDEN", "This account cannot access spaces.")

    membership = get_active_membership(space_id, user)
    if membership is None:
        raise ContractError(404, "SPACE_NOT_FOUND", "Space not found.")
    if active_space_only and membership.space.status != Space.Status.ACTIVE:
        raise ContractError(409, "SPACE_ARCHIVED", "This space is archived.")
    if owner_only and membership.role != SpaceMember.Role.OWNER:
        raise ContractError(403, "SPACE_OWNER_REQUIRED", "Only the space owner can perform this action.")
    if manager_only and membership.role not in MANAGER_ROLES:
        raise ContractError(403, "SPACE_MANAGER_REQUIRED", "Only space managers can perform this action.")
    return membership


def require_debate_access(user, debate, *, manager_only=False):
    if debate.space_id is None:
        return None
    if user is None or not user.is_authenticated:
        raise ContractError(401, "AUTHENTICATION_REQUIRED", "Sign in to continue.")
    if user.status != User.Status.ACTIVE:
        raise ContractError(403, "FORBIDDEN", "This account cannot access this debate.")

    membership = (
        SpaceMember.objects.filter(
            space_id=debate.space_id,
            user_id=user.pk,
            status=SpaceMember.Status.ACTIVE,
        )
        .first()
    )
    if membership is None:
        raise ContractError(404, "DEBATE_NOT_FOUND", "Debate not found.")
    if manager_only and membership.role not in MANAGER_ROLES:
        raise ContractError(403, "SPACE_MANAGER_REQUIRED", "Only space managers can perform this action.")
    return membership


def space_display_names(space_id, user_ids):
    if space_id is None or not user_ids:
        return {}
    rows = SpaceMember.objects.filter(
        space_id=space_id,
        user_id__in=user_ids,
    ).values_list("user_id", "display_name")
    return {user_id: (name or "").strip() for user_id, name in rows}
