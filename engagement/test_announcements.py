from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from debates.serializers import utc

from .models import Announcement


class AnnouncementTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.list_url = reverse("announcement-list")

    @staticmethod
    def detail(item):
        return reverse("announcement-detail", args=[item.pk])

    def create(self, **fields):
        return Announcement.objects.create(title="점검 안내", body="첫 줄\n둘째 줄", **fields)

    def test_public_list_has_only_summaries_and_detail_preserves_text(self):
        item = self.create(published_at=self.now)
        summary = {"id": str(item.pk), "title": item.title, "publishedAt": utc(self.now)}
        response = self.client.get(self.list_url, HTTP_AUTHORIZATION="Bearer stale")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"data": {"announcements": [summary]}, "meta": {"nextCursor": None}})
        detail = self.client.get(self.detail(item))
        self.assertEqual(detail.json(), {"data": {"announcement": {**summary, "body": item.body}}})
        for result in (response, detail):
            self.assertIn("no-store", result["Cache-Control"])

    def test_visibility_is_start_inclusive_end_exclusive_even_for_direct_links(self):
        after = self.now + timedelta(seconds=1)
        visible = self.create(published_at=self.now, expires_at=after)
        draft = self.create()
        expired = self.create(published_at=self.now - timedelta(days=1), expires_at=self.now)
        scheduled = self.create(published_at=after)
        with patch("engagement.announcements.timezone.now", return_value=self.now):
            items = self.client.get(self.list_url).json()["data"]["announcements"]
            self.assertEqual([row["id"] for row in items], [str(visible.pk)])
            self.assertEqual(self.client.get(self.detail(visible)).status_code, 200)
            for hidden in (draft, expired, scheduled):
                self.assertEqual(self.client.get(self.detail(hidden)).status_code, 404)
        with patch("engagement.announcements.timezone.now", return_value=after):
            self.assertEqual(self.client.get(self.detail(visible)).status_code, 404)
            self.assertEqual(self.client.get(self.detail(scheduled)).status_code, 200)

    def test_cursor_orders_by_publication_not_creation_and_breaks_ties_by_id(self):
        newest = self.create(published_at=self.now)
        old = [self.create(published_at=self.now - timedelta(days=1)) for _ in range(21)]
        first = self.client.get(self.list_url).json()
        second = self.client.get(self.list_url, {"cursor": first["meta"]["nextCursor"]}).json()
        self.assertEqual(len(first["data"]["announcements"]), 20)
        rows = first["data"]["announcements"] + second["data"]["announcements"]
        self.assertEqual([r["id"] for r in rows], [str(item.pk) for item in (newest, *reversed(old))])
        self.assertIsNone(second["meta"]["nextCursor"])

    def test_invalid_cursor_and_id(self):
        response = self.client.get(self.list_url, {"cursor": "broken"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_INVALID")
        for pk in (0, 2**63):
            self.assertEqual(self.client.get(reverse("announcement-detail", args=[pk])).status_code, 400)

    def test_public_api_is_read_only_and_members_cannot_publish_in_admin(self):
        draft = self.create()
        self.client.force_login(User.objects.create_user("member@example.com", "회원"))
        self.assertEqual(self.client.post(self.list_url, {"title": "내 공지"}).status_code, 405)
        self.assertEqual(self.client.patch(self.detail(draft)).status_code, 405)
        self.assertEqual(self.client.delete(self.detail(draft)).status_code, 405)
        self.assertEqual(self.client.post(reverse("admin:engagement_announcement_add")).status_code, 302)
        self.action("publish_drafts", draft)
        self.assertEqual(self.client.get(self.detail(draft)).status_code, 404)
        self.assertEqual(Announcement.objects.count(), 1)

    def action(self, name, *items):
        response = self.client.post(reverse("admin:engagement_announcement_changelist"), {
            "action": name, "_selected_action": [item.pk for item in items],
        })
        self.assertEqual(response.status_code, 302)

    def test_admin_creates_a_draft_publishes_and_retracts_without_rescheduling_others(self):
        self.client.force_login(User.objects.create_user("admin@example.com", "관리자", role=User.Role.ADMIN))
        form = {"title": "영업중에서 알려드립니다", "body": "공지 내용"}
        response = self.client.post(reverse("admin:engagement_announcement_add"), form)
        self.assertEqual(response.status_code, 302)
        draft = Announcement.objects.get()
        self.assertIsNone(draft.published_at)
        scheduled = self.create(published_at=self.now + timedelta(days=1))
        expired = self.create(expires_at=self.now)
        self.action("publish_drafts", draft, scheduled, expired)
        self.assertEqual(self.client.get(self.detail(draft)).status_code, 200)
        for hidden in (scheduled, expired):
            self.assertEqual(self.client.get(self.detail(hidden)).status_code, 404)
        self.action("unpublish", draft)
        self.assertEqual(self.client.get(self.detail(draft)).status_code, 404)
        self.assertEqual(self.client.get(self.list_url).json()["data"]["announcements"], [])

    def test_admin_rejects_invalid_date_range(self):
        self.client.force_login(User.objects.create_user("admin@example.com", "관리자", role=User.Role.ADMIN))
        response = self.client.post(reverse("admin:engagement_announcement_add"), {
            "title": "기간 확인", "body": "공지 내용",
            "published_at_0": "2026-12-15", "published_at_1": "11:00:00",
            "expires_at_0": "2026-12-15", "expires_at_1": "11:00:00",
        })
        self.assertContains(response, "게시 종료는 게시 시작 이후로 설정해 주세요.")
        self.assertFalse(Announcement.objects.exists())
