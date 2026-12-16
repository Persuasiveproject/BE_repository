from django.contrib import admin
from django.db.models import Q
from django.utils import timezone

from .models import Announcement


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ("title", "publication_status", "published_at", "expires_at")
    ordering = ("-id",)
    search_fields = ("title", "body")
    actions = ("publish_drafts", "unpublish")

    @admin.display(description="상태")
    def publication_status(self, obj):
        now = timezone.now()
        if obj.published_at is None:
            return "임시 저장"
        if obj.published_at > now:
            return "예약"
        if obj.expires_at is not None and obj.expires_at <= now:
            return "게시 종료"
        return "게시 중"

    @admin.action(description="선택한 임시 공지 지금 게시", permissions=["change"])
    def publish_drafts(self, request, queryset):
        now = timezone.now()
        count = queryset.filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now), published_at__isnull=True,
        ).update(published_at=now)
        self.message_user(request, f"종료 시각이 지나지 않은 임시 공지 {count}건을 게시했습니다.")

    @admin.action(description="선택한 공지 게시·예약 중단", permissions=["change"])
    def unpublish(self, request, queryset):
        count = queryset.filter(published_at__isnull=False).update(published_at=None)
        self.message_user(request, f"공지 {count}건을 임시 저장으로 돌렸습니다.")
