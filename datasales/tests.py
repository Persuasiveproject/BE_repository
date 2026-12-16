from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from debates.models import Category, Debate, DebateParticipant, Stance

from .models import DataClient, DataDelivery, ReportOrder
from .services import OrderStateError, confirm_payment, deliver_order, issue_api_key, send_quote


class Fixture:
    def setUp(self):
        self.category = Category.objects.create(name="사회")
        self.creator = User.objects.create_user("creator@example.com", "개설자")
        self.company = DataClient.objects.create(name="가나리서치", contact_email="buyer@example.com")
        self.key = issue_api_key(self.company)
        self.api = APIClient()
        self.api.credentials(HTTP_X_API_KEY=self.key)

    def debate(self, *, closed=True, participants=2, title="주 4일제 도입", ended_days_ago=1):
        now = timezone.now()
        end = now - timedelta(days=ended_days_ago) if closed else now + timedelta(hours=5)
        d = Debate.objects.create(
            creator=self.creator, category=self.category, type=Debate.Type.ENDLESS, title=title, content="설명",
            started_at=end - timedelta(hours=72), ends_at=end,
            status=Debate.Status.CLOSED if closed else Debate.Status.OPEN, closed_at=end if closed else None,
        )
        for n in range(participants):
            u = User.objects.create_user(f"p{d.pk}-{n}@example.com", f"닉{n}")
            DebateParticipant.objects.create(debate=d, user=u, anonymous_no=n + 1,
                                             initial_stance=Stance.PRO, current_stance=Stance.PRO)
        return d


class AuthTests(Fixture, TestCase):
    def test_key_is_required_and_old_key_stops_after_reissue(self):
        self.assertEqual(APIClient().get("/v1/data/me").status_code, 401)
        bad = APIClient()
        bad.credentials(HTTP_X_API_KEY="yd_wrong")
        self.assertEqual(bad.get("/v1/data/me").status_code, 401)
        self.assertEqual(self.api.get("/v1/data/me").status_code, 200)
        issue_api_key(self.company)
        self.assertEqual(self.api.get("/v1/data/me").status_code, 401)

    def test_key_is_stored_only_as_hash(self):
        self.company.refresh_from_db()
        self.assertNotEqual(self.company.api_key_hash, self.key)
        self.assertEqual(len(self.company.api_key_hash), 64)

    def test_suspended_client_is_refused(self):
        DataClient.objects.filter(pk=self.company.pk).update(status=DataClient.Status.SUSPENDED)
        self.assertEqual(self.api.get("/v1/data/catalog").status_code, 403)

    def test_member_login_does_not_open_data_api(self):
        member = APIClient()
        member.force_authenticate(user=self.creator)
        self.assertEqual(member.get("/v1/data/catalog").status_code, 401)


class CatalogTests(Fixture, TestCase):
    def test_catalog_lists_only_closed_debates_without_content(self):
        closed = self.debate(participants=3)
        self.debate(closed=False, title="진행 중")
        body = self.api.get("/v1/data/catalog").json()["data"]
        self.assertEqual([d["debateId"] for d in body["debates"]], [str(closed.pk)])
        self.assertEqual(body["debates"][0]["participants"], 3)
        self.assertFalse(body["debates"][0]["detailedStatistics"])
        self.assertNotIn("content", body["debates"][0])


class SingleOrderFlowTests(Fixture, TestCase):
    def test_order_quote_pay_and_download(self):
        d = self.debate()
        r = self.api.post("/v1/data/orders", {"kind": "SINGLE", "debateId": str(d.pk)}, format="json")
        self.assertEqual(r.status_code, 201)
        order_id = int(r.json()["data"]["id"])
        again = self.api.post("/v1/data/orders", {"kind": "SINGLE", "debateId": str(d.pk)}, format="json")
        self.assertEqual((again.status_code, again.json()["data"]["id"]), (200, str(order_id)))

        self.assertEqual(self.api.get(f"/v1/data/orders/{order_id}/report").status_code, 409)
        with self.assertRaises(OrderStateError):
            send_quote(order_id)  # 금액 없음
        ReportOrder.objects.filter(pk=order_id).update(price_krw=100000)
        send_quote(order_id)
        with self.assertRaises(OrderStateError):
            confirm_payment(order_id)  # 결제 수단 없음
        ReportOrder.objects.filter(pk=order_id).update(payment_method="INVOICE", payment_ref="2026-001")
        order = confirm_payment(order_id)
        self.assertEqual(order.status, ReportOrder.Status.DELIVERED)

        report = self.api.get(f"/v1/data/orders/{order_id}/report").json()["data"]
        self.assertEqual(report["debate"]["id"], d.pk)
        md = self.api.get(f"/v1/data/orders/{order_id}/report?output=md")
        self.assertIn("토론 분석 리포트", md.content.decode())
        self.assertEqual(DataDelivery.objects.filter(client=self.company, order_id=order_id).count(), 2)

    def test_open_debate_cannot_be_ordered_and_other_clients_cannot_see_orders(self):
        open_d = self.debate(closed=False)
        r = self.api.post("/v1/data/orders", {"kind": "SINGLE", "debateId": str(open_d.pk)}, format="json")
        self.assertEqual(r.status_code, 404)
        d = self.debate()
        order_id = self.api.post("/v1/data/orders", {"kind": "SINGLE", "debateId": str(d.pk)},
                                 format="json").json()["data"]["id"]
        other = DataClient.objects.create(name="다른회사", contact_email="x@example.com")
        api2 = APIClient()
        api2.credentials(HTTP_X_API_KEY=issue_api_key(other))
        self.assertEqual(api2.get(f"/v1/data/orders/{order_id}").status_code, 404)

    def test_invalid_order_kind_is_rejected(self):
        self.assertEqual(self.api.post("/v1/data/orders", {"kind": "FREE"}, format="json").status_code, 400)


class RequestOrderFlowTests(Fixture, TestCase):
    def test_request_waits_for_linked_debate_to_close(self):
        r = self.api.post("/v1/data/orders", {"kind": "REQUEST", "topic": "구독료 인상 수용 조건", "note": "20대 중심"},
                          format="json")
        order_id = int(r.json()["data"]["id"])
        running = self.debate(closed=False)
        ReportOrder.objects.filter(pk=order_id).update(debate=running, price_krw=500000, payment_method="BANK_TRANSFER")
        send_quote(order_id)
        self.assertEqual(confirm_payment(order_id).status, ReportOrder.Status.PAID)
        with self.assertRaises(OrderStateError):
            deliver_order(order_id)
        Debate.objects.filter(pk=running.pk).update(status=Debate.Status.CLOSED, ends_at=timezone.now(),
                                                    closed_at=timezone.now())
        self.assertEqual(deliver_order(order_id).status, ReportOrder.Status.DELIVERED)


class SubscriptionTests(Fixture, TestCase):
    def subscribe(self, plan="MONTHLY"):
        order_id = int(self.api.post("/v1/data/orders", {"kind": "SUBSCRIPTION", "plan": plan},
                                     format="json").json()["data"]["id"])
        ReportOrder.objects.filter(pk=order_id).update(price_krw=1, payment_method="INVOICE")
        send_quote(order_id)
        return confirm_payment(order_id)

    def test_subscription_unlocks_reports_and_period_dataset(self):
        old = self.debate(title="지난달 토론", ended_days_ago=40)
        recent = self.debate(title="이번 주 토론", ended_days_ago=2)
        self.assertEqual(self.api.get(f"/v1/data/reports/{recent.pk}").status_code, 403)
        self.assertEqual(self.api.get("/v1/data/dataset").status_code, 403)

        self.subscribe()
        self.company.refresh_from_db()
        self.assertTrue(self.company.subscribed(timezone.now()))
        self.assertEqual(self.api.get(f"/v1/data/reports/{recent.pk}").status_code, 200)

        since = (timezone.localdate() - timedelta(days=10)).isoformat()
        lines = self.api.get(f"/v1/data/dataset?from={since}").content.decode().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("이번 주 토론", lines[0])
        self.assertNotIn(old.title, lines[0])
        self.assertTrue(DataDelivery.objects.filter(kind=DataDelivery.Kind.DATASET).exists())

    def test_renewal_extends_from_current_end(self):
        self.subscribe()
        self.company.refresh_from_db()
        first_end = self.company.subscription_until
        self.subscribe()
        self.company.refresh_from_db()
        self.assertAlmostEqual((self.company.subscription_until - first_end).days, 30, delta=1)

    def test_bad_dates_and_output_are_rejected(self):
        self.subscribe()
        self.assertEqual(self.api.get("/v1/data/dataset?from=2026/01/01").status_code, 400)
        d = self.debate()
        self.assertEqual(self.api.get(f"/v1/data/reports/{d.pk}?output=pdf").status_code, 400)


class AdminTests(Fixture, TestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_user("admin@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.client.force_login(self.admin_user)

    def test_admin_issues_key_and_runs_order_actions(self):
        r = self.client.post("/admin/datasales/dataclient/", {"action": "issue_key", "_selected_action": [self.company.pk]},
                             follow=True)
        self.assertContains(r, "yd_")
        d = self.debate()
        order = ReportOrder.objects.create(client=self.company, kind="SINGLE", debate=d, price_krw=1000,
                                           payment_method="BANK_TRANSFER")
        self.client.post("/admin/datasales/reportorder/", {"action": "quote", "_selected_action": [order.pk]})
        self.client.post("/admin/datasales/reportorder/", {"action": "confirm", "_selected_action": [order.pk]})
        order.refresh_from_db()
        self.assertEqual(order.status, ReportOrder.Status.DELIVERED)
        self.assertIsNotNone(order.report)


class WebClientTests(Fixture, TestCase):
    def test_browser_preflight_allows_api_key_header(self):
        from django.test import override_settings
        with override_settings(CORS_ALLOWED_ORIGINS=["https://yeongup.shop"]):
            r = self.client.options("/v1/data/me", HTTP_ORIGIN="https://yeongup.shop",
                                    HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
                                    HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-api-key")
        self.assertIn("x-api-key", r["access-control-allow-headers"])

    def test_times_are_utc_like_other_apis(self):
        d = self.debate()
        order = self.api.post("/v1/data/orders", {"kind": "SINGLE", "debateId": str(d.pk)}, format="json").json()["data"]
        self.assertTrue(order["createdAt"].endswith("Z"))
        self.assertEqual(order["debateTitle"], d.title)
        self.assertTrue(self.api.get("/v1/data/catalog").json()["data"]["debates"][0]["closedAt"].endswith("Z"))
