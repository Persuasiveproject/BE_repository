from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from debates.models import Category, Debate


class SavedDraftListTests(TestCase):
    url = "/v1/me/drafts"

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user("writer@example.com", "Writer")
        self.category = Category.objects.create(name="일상")
        self.client.force_authenticate(self.user)

    def test_new_connection_recovers_only_own_unpublished_titles(self):
        response = self.client.post("/v1/debates", {
            "categoryId": str(self.category.pk), "kind": "QUICK", "title": "내 초안",
            "content": "아직 공개하지 않은 본문", "durationMinutes": 10,
        }, format="json")
        self.assertEqual(response.status_code, 201)
        draft_id = response.json()["data"]["debateId"]
        other = User.objects.create_user("other@example.com", "Another")
        for creator, state in ((other, "DRAFT"), (self.user, "OPEN"), (self.user, "CANCELED"), (self.user, "CLOSED")):
            Debate.objects.create(creator=creator, category=self.category, title="제외", content="비공개",
                                  type="ENDLESS", status=state)
        restored = APIClient()
        restored.force_authenticate(self.user)
        page = restored.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.json(), {
            "data": {"drafts": [{"id": draft_id, "title": "내 초안", "category": "일상",
                                  "createdAt": response.json()["data"]["createdAt"]}]},
            "meta": {"nextCursor": None},
        })
        self.assertIn("no-store", page["Cache-Control"])
        Debate.objects.filter(pk=draft_id).update(status="OPEN")
        self.assertEqual(restored.get(self.url).json()["data"]["drafts"], [])

    def test_cursor_pages_require_an_active_owner(self):
        self.assertEqual(APIClient().get(self.url).status_code, 401)
        for index in range(21):
            Debate.objects.create(creator=self.user, category=self.category, title=str(index), content="비공개",
                                  type="ENDLESS", status="DRAFT")
        first = self.client.get(self.url).json()
        self.assertEqual(len(first["data"]["drafts"]), 20)
        second = self.client.get(self.url, {"cursor": first["meta"]["nextCursor"]}).json()
        self.assertEqual([row["title"] for row in second["data"]["drafts"]], ["0"])
        self.assertIsNone(second["meta"]["nextCursor"])
        self.assertEqual(self.client.get(self.url, {"cursor": "bad"}).status_code, 400)
        self.user.status = User.Status.SUSPENDED
        self.user.save(update_fields=["status"])
        self.assertEqual(self.client.get(self.url).status_code, 403)
