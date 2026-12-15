from accounts.models import User

from .models import Space, SpaceMember


def retire_group_memberships(user_id, now):
    """Called under the withdrawing account lock in the withdrawal transaction."""
    memberships = SpaceMember.objects.filter(user_id=user_id)
    owned_ids = memberships.filter(
        role=SpaceMember.Role.OWNER, status=SpaceMember.Status.ACTIVE,
    ).values("space_id")
    # Use the group-before-membership lock order of the join workflow.
    groups = list(Space.objects.select_for_update().filter(id__in=owned_ids).order_by("pk"))
    memberships.filter(status=SpaceMember.Status.ACTIVE).update(
        status=SpaceMember.Status.LEFT, display_name="", updated_at=now,
    )
    # Left/removed memberships can still have names from a historical report.
    memberships.exclude(display_name="").update(display_name="", updated_at=now)

    group_ids = [group.pk for group in groups]
    if group_ids:
        owned = SpaceMember.objects.filter(
            space_id__in=group_ids, status=SpaceMember.Status.ACTIVE, role=SpaceMember.Role.OWNER,
        ).exclude(user__status=User.Status.DELETED).values("space_id")
        Space.objects.filter(pk__in=group_ids, status=Space.Status.ACTIVE).exclude(pk__in=owned).update(
            status=Space.Status.ARCHIVED, updated_at=now,
        )
