import json
from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from debates.insight_report import build_report, render_markdown
from debates.models import Category, Debate, DebateParticipant, Stance
from discussions.models import Opinion, Persuasion

from .assist_ai import build_digest, draft_request, open_requested_debate
from .insight_ai import InsightSkipped, generate_insight
from .models import DataClient, DebateInsight, ReportOrder, TrendDigest
from .services import issue_api_key

GEN = "discussions.ai.client.generate"
AI = override_settings(GEMINI_API_KEY="test-key", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)


def reply(payload):
    return json.dumps(payload, ensure_ascii=False), {"promptTokenCount": 10, "candidatesTokenCount": 10}


class InsightFixture:
    def setUp(self):
        self.category = Category.objects.create(name="사회")
        creator = User.objects.create_user("c@example.com", "개설자")
        now = timezone.now()
        self.debate = Debate.objects.create(
            creator=creator, category=self.category, type=Debate.Type.ENDLESS, title="주 4일제 도입", content="설명",
            started_at=now - timedelta(days=4), ends_at=now - timedelta(days=1), closed_at=now - timedelta(days=1),
            status=Debate.Status.CLOSED,
        )
        self.people = []
        for n in range(6):
            u = User.objects.create_user(f"u{n}@example.com", f"닉{n}")
            s = Stance.PRO if n % 2 else Stance.CON
            self.people.append(DebateParticipant.objects.create(debate=self.debate, user=u, anonymous_no=n + 1,
                                                                initial_stance=s, current_stance=s))
        self.pro = self.op(self.people[1], "생산성이 유지된 해외 사례가 있어요", up=5)
        self.con = self.op(self.people[0], "중소기업은 인력 공백을 감당하기 어려워요", up=3)
        self.leak = self.op(self.people[3], "저 김철수인데 010-1234-5678로 연락 주세요", up=9)
        # 반대였던 사람 둘이 찬성 의견에 설득됐다.
        for p in (self.people[0], self.people[2]):
            Persuasion.objects.create(opinion=self.pro, persuaded_user=p.user, from_stance="CON", to_stance="PRO")
        Persuasion.objects.create(opinion=self.leak, persuaded_user=self.people[4].user, from_stance="CON", to_stance="PRO")

    def op(self, participant, text, up=0):
        return Opinion.objects.create(debate=self.debate, participant=participant, stance_at_write=participant.initial_stance,
                                      content=text, content_plain=text, upvote_count=up)

    def ai_payload(self, **over):
        payload = {
            "factors": [
                {"direction": "CON->PRO", "text": "해외 사례에서 생산성이 유지됐다는 근거에 설득된 기록이 있다", "sourceIds": [str(self.pro.pk)]},
                {"direction": "CON->PRO", "text": "근거 없는 요인", "sourceIds": [str(self.con.pk)]},  # 그 방향 설득 글 아님
                {"direction": "PRO->CON", "text": "없는 방향", "sourceIds": [str(self.pro.pk)]},
                {"direction": "CON->PRO", "text": "찬성 쪽이 옳다", "sourceIds": [str(self.pro.pk)]},  # 판정 표현
            ],
            "conditions": [
                {"stance": "CON", "text": "인력 지원이 있다면 받아들일 수 있다는 의견이 있다", "sourceIds": [str(self.con.pk)]},
                {"stance": "PRO", "text": "입장이 다른 근거", "sourceIds": [str(self.con.pk)]},
            ],
            "story": {"title": "주 4일제, 무엇이 생각을 바꿨나", "body": "참여자 6명이 의견을 나눴다. 영업 기록 3건이 남았다."},
            "personalInfoIds": [str(self.leak.pk), "999999"],
        }
        payload.update(over)
        return payload


@AI
class InsightTests(InsightFixture, TestCase):
    def test_generate_keeps_only_grounded_items_and_waits_for_review(self):
        with patch(GEN, return_value=reply(self.ai_payload())) as gen:
            insight = generate_insight(self.debate.pk)
        prompt = gen.call_args.args[0]
        self.assertIn("[설득 기록]", prompt)
        self.assertNotIn("닉", prompt)  # 닉네임은 입력에도 넣지 않는다
        self.assertEqual(len(insight.factors), 1)
        self.assertTrue(insight.factors[0]["text"].startswith("해외 사례에서"))
        self.assertEqual(len(insight.conditions), 1)
        self.assertEqual(insight.flagged_opinion_ids, [str(self.leak.pk)])
        self.assertEqual(insight.analysis_status, DebateInsight.Review.DRAFT)
        self.assertTrue(insight.story_body)

        report = build_report(self.debate.pk)
        self.assertIsNone(report["analysis"])  # 승인 전에는 리포트에 없다
        texts = [o["excerpt"] for o in report["persuasion"]["topOpinions"]]
        self.assertFalse(any("김철수" in t for t in texts))  # 개인정보 의심 글은 인용하지 않는다

        DebateInsight.objects.filter(pk=insight.pk).update(analysis_status="APPROVED", reviewed_at=timezone.now())
        report = build_report(self.debate.pk)
        self.assertEqual(report["analysis"]["factors"][0]["from"], "CON")
        self.assertNotIn("sourceIds", json.dumps(report["analysis"]))
        self.assertIn("생각이 바뀐 이유", render_markdown(report))

    def test_story_with_invented_number_is_dropped(self):
        payload = self.ai_payload(story={"title": "제목", "body": "참여자 80%가 찬성했다."})
        with patch(GEN, return_value=reply(payload)):
            insight = generate_insight(self.debate.pk)
        self.assertEqual((insight.story_title, insight.story_body), ("", ""))

    def test_approved_insight_is_not_overwritten_and_budget_is_respected(self):
        with patch(GEN, return_value=reply(self.ai_payload())):
            insight = generate_insight(self.debate.pk)
        DebateInsight.objects.filter(pk=insight.pk).update(analysis_status="APPROVED")
        with self.assertRaises(InsightSkipped), patch(GEN) as gen:
            generate_insight(self.debate.pk)
        gen.assert_not_called()
        DebateInsight.objects.all().delete()
        with patch("discussions.ai.state.month_cost", return_value=10_000), patch(GEN) as gen:
            with self.assertRaises(InsightSkipped):
                generate_insight(self.debate.pk)
        gen.assert_not_called()

    def test_regex_masks_contact_details_in_quotes(self):
        Persuasion.objects.filter(opinion=self.leak).delete()
        quoted = self.op(self.people[5], "자세한 건 kim@test.com 이나 010-9999-0000으로")
        Persuasion.objects.create(opinion=quoted, persuaded_user=self.people[2].user, from_stance="CON", to_stance="PRO")
        text = json.dumps(build_report(self.debate.pk), ensure_ascii=False)
        self.assertNotIn("kim@test.com", text)
        self.assertNotIn("010-9999-0000", text)
        self.assertIn("[이메일]", text)

    def test_open_debate_is_refused(self):
        Debate.objects.filter(pk=self.debate.pk).update(status="OPEN", ends_at=timezone.now() + timedelta(hours=1))
        with self.assertRaises(InsightSkipped):
            generate_insight(self.debate.pk)


@AI
class StoryApiTests(InsightFixture, TestCase):
    def test_only_published_stories_are_public_and_without_sales_data(self):
        api = APIClient()
        with patch(GEN, return_value=reply(self.ai_payload())):
            insight = generate_insight(self.debate.pk)
        self.assertEqual(api.get(f"/v1/stories/{self.debate.pk}").status_code, 404)
        self.assertEqual(api.get("/v1/stories").json()["data"]["stories"], [])
        DebateInsight.objects.filter(pk=insight.pk).update(story_status="PUBLISHED", published_at=timezone.now())
        listing = api.get("/v1/stories").json()["data"]["stories"]
        self.assertEqual(listing[0]["debateId"], str(self.debate.pk))
        detail = api.get(f"/v1/stories/{self.debate.pk}").json()["data"]
        self.assertEqual(detail["stats"]["participants"], 6)
        self.assertIsNone(detail["stats"]["changeRate"])  # 20명 미만
        self.assertLessEqual(len(detail["persuasiveOpinions"]), 3)
        dumped = json.dumps(detail, ensure_ascii=False)
        for key in ("demographics", "byDirection", "factors", "conditions", "김철수"):
            self.assertNotIn(key, dumped)


@AI
class RequestDraftTests(InsightFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.company = DataClient.objects.create(name="가나리서치", contact_email="b@example.com")
        self.order = ReportOrder.objects.create(client=self.company, kind="REQUEST", topic="구독료 인상 수용 조건")
        self.admin = User.objects.create_user("a@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)

    def test_draft_then_open_debate(self):
        with patch(GEN, return_value=reply({"title": "구독료가 오르면 계속 쓸까?", "content": "가격이 오를 때의 선택을 나눠요.",
                                             "category": "사회"})):
            order = draft_request(self.order.pk)
        self.assertEqual((order.draft_title, order.draft_category.name), ("구독료가 오르면 계속 쓸까?", "사회"))
        debate = open_requested_debate(order.pk, self.admin)
        order.refresh_from_db()
        self.assertEqual((order.debate_id, debate.status, debate.coin_cost), (debate.pk, "OPEN", 0))
        with self.assertRaises(InsightSkipped):
            open_requested_debate(order.pk, self.admin)

    def test_draft_naming_the_client_or_judging_is_rejected(self):
        for bad in ({"title": "가나리서치 조사", "content": "설명", "category": "사회"},
                    {"title": "인상이 옳다", "content": "설명", "category": "사회"}):
            with patch(GEN, return_value=reply(bad)), self.assertRaises(InsightSkipped):
                draft_request(self.order.pk)


@AI
class DigestTests(InsightFixture, TestCase):
    def test_digest_uses_server_numbers_and_needs_approval(self):
        with patch(GEN, return_value=reply(self.ai_payload())):
            insight = generate_insight(self.debate.pk)
        DebateInsight.objects.filter(pk=insight.pk).update(analysis_status="APPROVED")
        today = timezone.localdate()
        digest = TrendDigest.objects.create(period_start=today - timedelta(days=7), period_end=today)
        with patch(GEN, return_value=reply({"summary": "끝난 토론 1개에서 참여자 합계 6명이 의견을 나눴다."})) as gen:
            build_digest(digest.pk)
        self.assertIn("해외 사례에서", gen.call_args.args[0])  # 승인된 분석이 입력에 들어간다
        digest.refresh_from_db()
        self.assertEqual((digest.stats["debates"], digest.status), (1, "DRAFT"))
        with patch(GEN, return_value=reply({"summary": "참여자 1000명이 몰렸다."})), self.assertRaises(InsightSkipped):
            build_digest(digest.pk)

        company = DataClient.objects.create(name="구독사", contact_email="s@example.com",
                                            subscription_until=timezone.now() + timedelta(days=30), subscription_plan="MONTHLY")
        api = APIClient()
        api.credentials(HTTP_X_API_KEY=issue_api_key(company))
        self.assertEqual(api.get("/v1/data/digests").json()["data"]["digests"], [])
        TrendDigest.objects.filter(pk=digest.pk).update(status="APPROVED")
        body = api.get(f"/v1/data/digests/{digest.pk}").json()["data"]
        self.assertIn("참여자 합계 6명", body["summary"])
        self.assertEqual(body["participants"], 6)

    def test_empty_period_is_reported(self):
        digest = TrendDigest.objects.create(period_start=date(2020, 1, 1), period_end=date(2020, 1, 31))
        with patch(GEN) as gen, self.assertRaises(InsightSkipped):
            build_digest(digest.pk)
        gen.assert_not_called()


@AI
class AdminReviewTests(InsightFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user("a@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.client.force_login(self.admin)

    def test_make_review_and_publish_from_admin(self):
        with patch(GEN, return_value=reply(self.ai_payload())):
            r = self.client.post("/admin/debates/debate/", {"action": "make_ai_insight", "_selected_action": [self.debate.pk]})
        self.assertEqual(r.status_code, 302)
        insight = DebateInsight.objects.get(debate=self.debate)
        self.assertEqual(self.client.get(f"/admin/datasales/debateinsight/{insight.pk}/change/").status_code, 200)
        for action in ("approve", "publish"):
            self.client.post("/admin/datasales/debateinsight/", {"action": action, "_selected_action": [insight.pk]})
        insight.refresh_from_db()
        self.assertEqual((insight.analysis_status, insight.story_status), ("APPROVED", "PUBLISHED"))
        self.assertIsNotNone(insight.published_at)

    def test_digest_is_drafted_when_added_and_pages_render(self):
        today = timezone.localdate()
        with patch(GEN, return_value=reply({"summary": "끝난 토론 1개를 정리했다."})):
            r = self.client.post("/admin/datasales/trenddigest/add/", {
                "period_start": (today - timedelta(days=7)).isoformat(), "period_end": today.isoformat(), "category": "", "summary": ""})
        self.assertEqual(r.status_code, 302)
        digest = TrendDigest.objects.get()
        self.assertEqual(digest.summary, "끝난 토론 1개를 정리했다.")
        company = DataClient.objects.create(name="가나", contact_email="b@example.com")
        order = ReportOrder.objects.create(client=company, kind="REQUEST", topic="주제")
        for url in (f"/admin/datasales/trenddigest/{digest.pk}/change/", f"/admin/datasales/reportorder/{order.pk}/change/",
                    "/admin/datasales/dataclient/", "/admin/datasales/datadelivery/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)


@AI
class SharePageTests(InsightFixture, TestCase):
    def publish(self, **fields):
        with patch(GEN, return_value=reply(self.ai_payload())):
            insight = generate_insight(self.debate.pk)
        DebateInsight.objects.filter(pk=insight.pk).update(**fields)
        return insight

    @override_settings(PUBLIC_SITE_URL="https://yeongup.shop")
    def test_share_page_has_body_and_preview_tags(self):
        self.assertEqual(self.client.get(f"/s/{self.debate.pk}").status_code, 404)
        self.publish(story_status="PUBLISHED", published_at=timezone.now(),
                     story_body="첫 문단 <script>alert(1)</script>\n둘째 문단")
        r = self.client.get(f"/s/{self.debate.pk}")
        html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn(f'<meta property="og:url" content="https://yeongup.shop/s/{self.debate.pk}">', html)
        self.assertIn('property="og:title" content="주 4일제, 무엇이 생각을 바꿨나"', html)
        self.assertIn("<p>둘째 문단</p>", html)
        self.assertNotIn("<script>alert", html)  # 본문은 이스케이프한다
        self.assertIn(f'href="https://yeongup.shop/stories/{self.debate.pk}"', html)
        self.assertNotIn("김철수", html)
        self.assertIn("public", r["Cache-Control"])

    @override_settings(PUBLIC_SITE_URL="https://yeongup.shop")
    def test_sitemap_and_feed_list_only_published(self):
        self.assertNotIn("<loc>", self.client.get("/s/sitemap.xml").content.decode())
        self.publish(story_status="PUBLISHED", published_at=timezone.now())
        sitemap = self.client.get("/s/sitemap.xml")
        self.assertEqual(sitemap["Content-Type"], "application/xml; charset=utf-8")
        self.assertIn(f"<loc>https://yeongup.shop/s/{self.debate.pk}</loc>", sitemap.content.decode())
        feed = self.client.get("/s/feed.xml").content.decode()
        self.assertIn("<item><title>주 4일제, 무엇이 생각을 바꿨나</title>", feed)

    def test_publishing_notifies_participants_once(self):
        from engagement.models import Notification
        insight = self.publish()
        admin = User.objects.create_user("a@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.client.force_login(admin)
        for _ in range(2):
            self.client.post("/admin/datasales/debateinsight/", {"action": "publish", "_selected_action": [insight.pk]})
        notes = Notification.objects.filter(type="STORY_PUBLISHED", target_id=self.debate.pk)
        self.assertEqual(notes.count(), len(self.people))
        self.assertEqual(notes.first().target_type, "STORY")
