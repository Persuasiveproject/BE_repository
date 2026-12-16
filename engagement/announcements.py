from django.db.models import F, Q
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from debates.api_contract import MAX_ID, ContractError, ContractResponseMixin
from debates.serializers import utc

from .bookmarks import created_page
from .models import Announcement


def published_announcements():
    now = timezone.now()
    return Announcement.objects.filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now), published_at__lte=now,
    )


def summary(item):
    return {"id": str(item.pk), "title": item.title, "publishedAt": utc(item.published_at)}


@method_decorator(never_cache, name="dispatch")
class PublicAnnouncementView(ContractResponseMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


class AnnouncementListView(PublicAnnouncementView):
    def get(self, request):
        # 공지는 작성 순서가 아닌 실제 게시 시각과 id를 기준으로 페이지를 나눈다.
        rows = published_announcements().defer("body").annotate(created_at=F("published_at"))
        page, cursor = created_page(request, rows, "engagement.announcements")
        return Response({
            "data": {"announcements": [summary(item) for item in page]},
            "meta": {"nextCursor": cursor},
        })


class AnnouncementDetailView(PublicAnnouncementView):
    def get(self, request, announcement_id):
        if not 1 <= announcement_id <= MAX_ID:
            raise ContractError(400, "VALIDATION_ERROR", "공지사항 주소를 확인해 주세요.")
        item = published_announcements().filter(pk=announcement_id).first()
        if item is None:
            raise ContractError(404, "NOT_FOUND", "게시 중인 공지사항을 찾을 수 없어요.")
        return Response({"data": {"announcement": {**summary(item), "body": item.body}}})
