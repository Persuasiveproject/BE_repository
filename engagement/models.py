from django.conf import settings
from django.db import models


class Notification(models.Model):
    class Type(models.TextChoices):
        REPLY = "REPLY"
        PERSUASION_REWARD = "PERSUASION_REWARD"
        DEBATE_CLOSED = "DEBATE_CLOSED"
        DEBATE_CANCELED = "DEBATE_CANCELED"
        STORY_PUBLISHED = "STORY_PUBLISHED"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    type = models.CharField(max_length=17, choices=Type.choices)
    title = models.CharField(max_length=100)
    body = models.CharField(max_length=255, null=True, blank=True)
    target_type = models.CharField(max_length=20, null=True, blank=True)
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "notifications"


class Scrap(models.Model):
    class TargetType(models.TextChoices):
        DEBATE = "DEBATE"
        OPINION = "OPINION"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    target_type = models.CharField(max_length=7, choices=TargetType.choices)
    target_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "scraps"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "target_type", "target_id"],
                name="scrap_user_target_uniq",
            ),
        ]


class Ad(models.Model):
    class Type(models.TextChoices):
        BANNER = "BANNER"
        POPUP = "POPUP"
        INFEED = "INFEED"

    type = models.CharField(max_length=6, choices=Type.choices)
    image_url = models.URLField(max_length=500)
    link_url = models.URLField(max_length=2048, null=True, blank=True)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "ads"


class Announcement(models.Model):
    title = models.CharField("제목", max_length=120)
    body = models.TextField("내용", max_length=5000)
    published_at = models.DateTimeField(
        "게시 시작", null=True, blank=True,
        help_text="비워 두면 임시 저장됩니다. 미래 시각을 지정하면 예약 게시됩니다.",
    )
    expires_at = models.DateTimeField(
        "게시 종료", null=True, blank=True, help_text="비워 두면 계속 게시됩니다.",
    )

    class Meta:
        db_table = "announcements"
        verbose_name = "공지사항"
        verbose_name_plural = "공지사항"
        indexes = [models.Index(fields=["-published_at", "-id"], name="announcement_latest_idx")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__isnull=True) | models.Q(published_at__isnull=True)
                | models.Q(expires_at__gt=models.F("published_at")),
                name="announcement_valid_period",
                violation_error_message="게시 종료는 게시 시작 이후로 설정해 주세요.",
            ),
        ]

    def __str__(self):
        return self.title
