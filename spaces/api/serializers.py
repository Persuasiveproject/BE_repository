from django.utils import timezone
from rest_framework import serializers

from debates.listing import debate_list_item
from debates.serializers import utc
from spaces.models import Space, SpaceMember


class StrictCharField(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class SpaceCreateInput(serializers.Serializer):
    name = StrictCharField(max_length=50, trim_whitespace=False)
    description = StrictCharField(max_length=255, required=False, allow_blank=True, default="")
    kind = serializers.ChoiceField(choices=Space.Kind.choices, required=False, default=Space.Kind.CLUB)
    defaultIdentityMode = serializers.ChoiceField(
        choices=Space.IdentityMode.choices,
        required=False,
        default=Space.IdentityMode.ANONYMOUS,
    )
    ownerDisplayName = StrictCharField(max_length=30, required=False, allow_blank=True, default="")

    def validate_name(self, value):
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("This field may not be blank.")
        return cleaned

    def validate_ownerDisplayName(self, value):
        return value.strip()


class SpaceUpdateInput(serializers.Serializer):
    name = StrictCharField(max_length=50, required=False, trim_whitespace=False)
    description = StrictCharField(max_length=255, required=False, allow_blank=True)
    kind = serializers.ChoiceField(choices=Space.Kind.choices, required=False)
    defaultIdentityMode = serializers.ChoiceField(choices=Space.IdentityMode.choices, required=False)
    status = serializers.ChoiceField(choices=Space.Status.choices, required=False)

    def validate_name(self, value):
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("This field may not be blank.")
        return cleaned


class MemberUpdateInput(serializers.Serializer):
    role = serializers.ChoiceField(
        choices=[
            (SpaceMember.Role.MANAGER, SpaceMember.Role.MANAGER.label),
            (SpaceMember.Role.MEMBER, SpaceMember.Role.MEMBER.label),
        ],
        required=False,
    )
    status = serializers.ChoiceField(
        choices=[(SpaceMember.Status.REMOVED, SpaceMember.Status.REMOVED.label)],
        required=False,
    )

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Specify role or status to update.")
        return attrs


class MyMembershipUpdateInput(serializers.Serializer):
    displayName = StrictCharField(max_length=30, required=False, allow_blank=True)
    status = serializers.ChoiceField(
        choices=[(SpaceMember.Status.LEFT, SpaceMember.Status.LEFT.label)],
        required=False,
    )

    def validate_displayName(self, value):
        return value.strip()

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Specify displayName or status to update.")
        return attrs


class InviteCreateInput(serializers.Serializer):
    maxUses = serializers.IntegerField(min_value=1, max_value=10000, required=False, allow_null=True)
    expiresAt = serializers.DateTimeField(required=False, allow_null=True)

    def validate_maxUses(self, value):
        raw = self.initial_data.get("maxUses")
        if raw is not None and type(raw) is not int:
            raise serializers.ValidationError("Use an integer.")
        return value

    def validate_expiresAt(self, value):
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError("Expiration time must be in the future.")
        return value


class JoinSpaceInput(serializers.Serializer):
    code = StrictCharField(max_length=32)
    displayName = StrictCharField(max_length=30, required=False, allow_blank=True, default="")

    def validate_code(self, value):
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("This field may not be blank.")
        return cleaned

    def validate_displayName(self, value):
        return value.strip()


def space_data(space, *, membership=None, active_member_count=None):
    data = {
        "spaceId": str(space.pk),
        "name": space.name,
        "description": space.description,
        "kind": space.kind,
        "defaultIdentityMode": space.default_identity_mode,
        "status": space.status,
        "createdAt": utc(space.created_at),
        "updatedAt": utc(space.updated_at),
    }
    if active_member_count is not None:
        data["activeMemberCount"] = active_member_count
    if membership is not None:
        data["myRole"] = membership.role
        data["myDisplayName"] = membership.resolved_display_name
    return data


def member_data(membership):
    return {
        "memberId": str(membership.pk),
        "userId": str(membership.user_id),
        "displayName": membership.resolved_display_name,
        "role": membership.role,
        "status": membership.status,
        "joinedAt": utc(membership.joined_at),
    }


def invite_data(invite, *, now=None):
    as_of = now or timezone.now()
    return {
        "inviteId": str(invite.pk),
        "spaceId": str(invite.space_id),
        "code": invite.code,
        "maxUses": invite.max_uses,
        "useCount": invite.use_count,
        "expiresAt": utc(invite.expires_at),
        "revokedAt": utc(invite.revoked_at),
        "isActive": invite.is_active(as_of),
        "createdAt": utc(invite.created_at),
    }


def space_debate_item(debate, as_of):
    return {
        **debate_list_item(debate, as_of),
        "spaceId": str(debate.space_id),
        "identityMode": debate.identity_mode,
        "resultVisibility": debate.result_visibility,
        "coinCost": debate.coin_cost,
    }
