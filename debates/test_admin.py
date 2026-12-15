from django.test import TestCase

from accounts.models import User
from debates.models import Category, Debate


class DebateAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("a@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.category = Category.objects.create(name="대학생활")
        self.client.force_login(self.admin)

    def add(self, **data):
        form = {"type": "ENDLESS", "category": self.category.pk, "title": "통금 없애야 할까", "mark_test": "on",
                "content": "", "duration_minutes": "10", **data}
        return self.client.post("/admin/debates/debate/add/", form)

    def test_admin_creates_open_test_debates(self):
        self.assertEqual(self.add().status_code, 302)
        self.add(type="QUICK", title="학식 vs 배달", duration_minutes="5")
        endless, quick = Debate.objects.order_by("pk")
        self.assertEqual((endless.title, endless.status, endless.creator, endless.coin_cost), ("[테스트] 통금 없애야 할까", "OPEN", self.admin, 0))
        self.assertAlmostEqual((endless.ends_at - endless.started_at).total_seconds(), 72 * 3600, delta=1)
        self.assertEqual((quick.duration_minutes, int((quick.ends_at - quick.started_at).total_seconds())), (5, 300))

    def test_hide_action_cancels_open_and_closed_debates(self):
        self.add()
        self.add(title="두 번째")
        closed = Debate.objects.order_by("pk").last()
        Debate.objects.filter(pk=closed.pk).update(status="CLOSED")
        ids = list(Debate.objects.values_list("pk", flat=True))
        response = self.client.post("/admin/debates/debate/", {"action": "hide_debates", "_selected_action": ids})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(set(Debate.objects.values_list("status", flat=True)), {"CANCELED"})

    def test_non_admin_cannot_open_the_page(self):
        member = User.objects.create_user("m@example.com", "회원", "pw-test-123")
        self.client.force_login(member)
        self.assertEqual(self.client.get("/admin/debates/debate/add/").status_code, 302)
