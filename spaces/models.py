from django.conf import settings
from django.db import models


class Space(models.Model):
    class Kind(models.TextChoices):
        SCHOOL = "SCHOOL", "학교/수업"
        CLUB = "CLUB", "동아리"
        OTHER = "OTHER", "기타"

    class IdentityMode(models.TextChoices):
        ANONYMOUS = "ANONYMOUS", "익명"
        REAL_NAME = "REAL_NAME", "실명"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "운영중"
        ARCHIVED = "ARCHIVED", "보관됨"

    name = models.CharField(max_length=50)
    description = models.CharField(max_length=255, blank=True, default="")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CLUB)
    default_identity_mode = models.CharField(
        max_length=10,
        choices=IdentityMode.choices,
        default=IdentityMode.ANONYMOUS,
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_spaces",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "spaces"

    def __str__(self):
        return self.name


class SpaceMember(models.Model):
    class Role(models.TextChoices):
        OWNER = "OWNER", "소유자"
        MANAGER = "MANAGER", "운영자"
        MEMBER = "MEMBER", "구성원"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "활성"
        LEFT = "LEFT", "탈퇴"
        REMOVED = "REMOVED", "내보냄"

    space = models.ForeignKey(
        "spaces.Space",
        on_delete=models.CASCADE,
        related_name="members",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="space_memberships",
    )
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    display_name = models.CharField(max_length=30, blank=True, default="")
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    joined_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "space_members"
        constraints = [
            models.UniqueConstraint(
                fields=["space", "user"],
                name="space_member_space_user_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "status"], name="space_member_user_status_idx"),
            models.Index(fields=["space", "status", "role"], name="space_member_space_role_idx"),
        ]

    @property
    def is_manager(self):
        return self.status == self.Status.ACTIVE and self.role in (
            self.Role.OWNER,
            self.Role.MANAGER,
        )

    @property
    def resolved_display_name(self):
        return self.display_name.strip() or self.user.nickname


class SpaceInvite(models.Model):
    space = models.ForeignKey(
        "spaces.Space",
        on_delete=models.CASCADE,
        related_name="invites",
    )
    code = models.CharField(max_length=32, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_space_invites",
    )
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    use_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "space_invites"

    def is_active(self, at):
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and self.expires_at <= at:
            return False
        if self.max_uses is not None and self.use_count >= self.max_uses:
            return False
        return True
