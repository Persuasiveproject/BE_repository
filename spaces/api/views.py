import secrets

from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, When
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from debates.api_contract import ContractError, IsActiveMember
from spaces.access import active_group_memberships, lock_space_actor, require_space_member
from spaces.models import Space, SpaceInvite, SpaceMember

from .common import SpaceContractMixin, validated_input
from .serializers import (
    InviteCreateInput,
    JoinSpaceInput,
    MemberUpdateInput,
    MyMembershipUpdateInput,
    SpaceCreateInput,
    SpaceUpdateInput,
    invite_data,
    member_data,
    space_data,
)


def _generate_unique_invite_code():
    for _ in range(5):
        code = secrets.token_urlsafe(9)
        if not SpaceInvite.objects.filter(code=code).exists():
            return code
    return secrets.token_urlsafe(16)


def _active_member_count(space_id):
    return active_group_memberships().filter(space_id=space_id).count()


class SpaceListCreateView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request):
        memberships = (
            active_group_memberships().select_related("space", "user").filter(user=request.user)
            .annotate(
                active_member_count=Count(
                    "space__members",
                    filter=Q(
                        space__members__status=SpaceMember.Status.ACTIVE,
                        space__members__user__status=User.Status.ACTIVE,
                    ),
                ),
            )
            .order_by("-joined_at", "-id")
        )
        items = [
            space_data(
                membership.space,
                membership=membership,
                active_member_count=membership.active_member_count,
            )
            for membership in memberships
        ]
        return Response({"data": {"spaces": items}})

    @transaction.atomic
    def post(self, request):
        actor = lock_space_actor(request.user)
        data = validated_input(SpaceCreateInput(data=request.data))
        space = Space.objects.create(
            name=data["name"],
            description=data["description"],
            kind=data["kind"],
            default_identity_mode=data["defaultIdentityMode"],
            created_by=actor,
        )
        membership = SpaceMember.objects.create(
            space=space,
            user=actor,
            role=SpaceMember.Role.OWNER,
            display_name=data["ownerDisplayName"],
            status=SpaceMember.Status.ACTIVE,
        )
        return Response(
            {"data": space_data(space, membership=membership, active_member_count=1)},
            status=201,
        )


class SpaceDetailView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request, space_id):
        membership = require_space_member(space_id, request.user)
        membership.user = request.user
        return Response({
            "data": space_data(
                membership.space,
                membership=membership,
                active_member_count=_active_member_count(space_id),
            ),
        })

    @transaction.atomic
    def patch(self, request, space_id):
        actor = lock_space_actor(request.user)
        membership = require_space_member(space_id, actor, manager_only=True)
        space = Space.objects.select_for_update().get(pk=membership.space_id)
        data = validated_input(SpaceUpdateInput(data=request.data, partial=True))
        if data.get("status") == Space.Status.ACTIVE and not active_group_memberships().filter(
            space=space, role=SpaceMember.Role.OWNER,
        ).exists():
            raise ContractError(409, "SPACE_OWNER_UNAVAILABLE", "A group needs an active owner before reopening.")
        fields = {
            "name": "name",
            "description": "description",
            "kind": "kind",
            "defaultIdentityMode": "default_identity_mode",
            "status": "status",
        }
        updated = []
        for key, field in fields.items():
            if key in data:
                setattr(space, field, data[key])
                updated.append(field)
        if updated:
            updated.append("updated_at")
            space.save(update_fields=updated)
        membership.space = space
        membership.user = request.user
        return Response({
            "data": space_data(
                space,
                membership=membership,
                active_member_count=_active_member_count(space_id),
            ),
        })


class SpaceMemberListView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request, space_id):
        require_space_member(space_id, request.user)
        members = (
            active_group_memberships().select_related("user").filter(space_id=space_id)
            .annotate(
                role_rank=Case(
                    When(role=SpaceMember.Role.OWNER, then=0),
                    When(role=SpaceMember.Role.MANAGER, then=1),
                    default=2,
                    output_field=IntegerField(),
                ),
            )
            .order_by("role_rank", "joined_at", "id")
        )
        return Response({"data": {"members": [member_data(m) for m in members]}})


class SpaceMemberDetailView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def patch(self, request, space_id, member_id):
        actor = require_space_member(space_id, request.user, manager_only=True, active_space_only=True)
        data = validated_input(MemberUpdateInput(data=request.data))
        target = (
            SpaceMember.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(pk=member_id, space_id=space_id)
            .first()
        )
        if target is None or target.status != SpaceMember.Status.ACTIVE:
            raise ContractError(404, "MEMBER_NOT_FOUND", "Active space member not found.")
        if target.pk == actor.pk:
            raise ContractError(409, "SELF_ACTION_NOT_ALLOWED", "Use the self-membership endpoint for your own account.")
        if target.role == SpaceMember.Role.OWNER:
            raise ContractError(403, "CANNOT_MODIFY_OWNER", "The space owner cannot be modified.")

        if "role" in data:
            if actor.role != SpaceMember.Role.OWNER:
                raise ContractError(403, "SPACE_OWNER_REQUIRED", "Only the space owner can change member roles.")
            target.role = data["role"]
        if "status" in data:
            if target.role == SpaceMember.Role.MANAGER and actor.role != SpaceMember.Role.OWNER:
                raise ContractError(403, "SPACE_OWNER_REQUIRED", "Only the space owner can remove managers.")
            target.status = data["status"]
        target.save(update_fields=["role", "status", "updated_at"])
        return Response({"data": member_data(target)})


class SpaceMyMembershipView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def patch(self, request, space_id):
        user = lock_space_actor(request.user)
        actor = require_space_member(space_id, user)
        membership = (
            SpaceMember.objects.select_for_update(of=("self",))
            .select_related("user")
            .get(pk=actor.pk)
        )
        data = validated_input(MyMembershipUpdateInput(data=request.data))
        if "displayName" in data:
            membership.display_name = data["displayName"]
        if data.get("status") == SpaceMember.Status.LEFT:
            if membership.role == SpaceMember.Role.OWNER:
                other_owners = SpaceMember.objects.filter(
                    space_id=space_id,
                    role=SpaceMember.Role.OWNER,
                    status=SpaceMember.Status.ACTIVE,
                ).exclude(user__status=User.Status.DELETED).exclude(pk=membership.pk).exists()
                if not other_owners:
                    raise ContractError(409, "OWNER_CANNOT_LEAVE", "The sole owner cannot leave the space.")
            membership.status = SpaceMember.Status.LEFT
        membership.save(update_fields=["display_name", "status", "updated_at"])
        return Response({"data": member_data(membership)})


class SpaceInviteListCreateView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request, space_id):
        require_space_member(space_id, request.user, manager_only=True)
        now = timezone.now()
        invites = SpaceInvite.objects.filter(space_id=space_id).order_by("-created_at", "-id")
        return Response({"data": {"invites": [invite_data(inv, now=now) for inv in invites]}})

    @transaction.atomic
    def post(self, request, space_id):
        actor = lock_space_actor(request.user)
        membership = require_space_member(space_id, actor, manager_only=True, active_space_only=True)
        data = validated_input(InviteCreateInput(data=request.data))
        for _ in range(3):
            code = _generate_unique_invite_code()
            try:
                with transaction.atomic():
                    invite = SpaceInvite.objects.create(
                        space=membership.space,
                        code=code,
                        created_by=request.user,
                        max_uses=data.get("maxUses"),
                        expires_at=data.get("expiresAt"),
                    )
                break
            except IntegrityError:
                continue
        else:
            raise ContractError(500, "INVITE_GENERATION_FAILED", "Could not generate an invite code.")
        return Response({"data": invite_data(invite)}, status=201)


class SpaceInviteDeleteView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def delete(self, request, space_id, invite_id):
        require_space_member(space_id, request.user, manager_only=True)
        invite = SpaceInvite.objects.select_for_update().filter(pk=invite_id, space_id=space_id).first()
        if invite is None:
            raise ContractError(404, "INVITE_NOT_FOUND", "Invite not found.")
        if invite.revoked_at is None:
            invite.revoked_at = timezone.now()
            invite.save(update_fields=["revoked_at"])
        return Response({"data": invite_data(invite)})


class SpaceJoinView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def post(self, request):
        actor = lock_space_actor(request.user)
        data = validated_input(JoinSpaceInput(data=request.data))
        invite = (
            SpaceInvite.objects.select_for_update(of=("self",))
            .select_related("space")
            .filter(code=data["code"])
            .first()
        )
        if invite is None:
            raise ContractError(404, "INVITE_NOT_FOUND", "Invite code not found.")
        # All invite codes for a space share the same membership creation lock.
        space = Space.objects.select_for_update().get(pk=invite.space_id)
        if space.status != Space.Status.ACTIVE:
            raise ContractError(409, "SPACE_ARCHIVED", "This space is archived.")
        now = timezone.now()
        if not invite.is_active(now):
            raise ContractError(409, "INVITE_INACTIVE", "This invite code is expired, revoked, or exhausted.")

        existing = (
            SpaceMember.objects.select_for_update()
            .filter(space=invite.space, user=actor)
            .first()
        )
        if existing is not None:
            if existing.status == SpaceMember.Status.ACTIVE:
                raise ContractError(409, "ALREADY_SPACE_MEMBER", "You are already a member of this space.")
            if existing.status == SpaceMember.Status.REMOVED:
                raise ContractError(403, "SPACE_MEMBER_REMOVED", "You were removed from this space.")
            existing.status = SpaceMember.Status.ACTIVE
            existing.role = SpaceMember.Role.MEMBER
            if data["displayName"]:
                existing.display_name = data["displayName"]
            existing.joined_at = now
            existing.save(update_fields=["status", "role", "display_name", "joined_at", "updated_at"])
            membership = existing
        else:
            membership = SpaceMember.objects.create(
                space=invite.space,
                user=actor,
                role=SpaceMember.Role.MEMBER,
                display_name=data["displayName"],
                status=SpaceMember.Status.ACTIVE,
            )

        invite.use_count += 1
        invite.save(update_fields=["use_count"])
        membership.user = actor
        return Response(
            {
                "data": {
                    "space": space_data(
                        invite.space,
                        membership=membership,
                        active_member_count=_active_member_count(invite.space_id),
                    ),
                    "membership": member_data(membership),
                },
            },
            status=201,
        )
