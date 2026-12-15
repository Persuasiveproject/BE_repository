import json
from typing import ClassVar
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from debates.models import Debate, Stance
from discussions.models import AIIssueMap, Opinion

from .ai import state
from .ai.coach import OK, SUGGEST, UNAVAILABLE, clean_coach, is_polite
from .ai.issues import (
    MIN_ISSUE_POSTS,
    build_issue_text,
    clean_issues,
    generate_issue_map,
    select_issue_inputs,
)
from .ai.validate import SummaryRejected
from .test_ai_summary import SummaryFixture


def _clear_issue(debate_id):
    r = state._redis()
    for kind in ("lock", "fp", "fail"):
        r.delete(f"{state.PREFIX}:{kind}:issues:{debate_id}")


class IssueFixture(SummaryFixture):
    def setUp(self):
        super().setUp()
        _clear_issue(self.debate.pk)
        self.addCleanup(_clear_issue, self.debate.pk)

    def seed_many(self):
        self.seed()
        # MIN_ISSUE_POSTS 이상이 되도록 의견을 더한다.
        for n in range(MIN_ISSUE_POSTS):
            self.post(self.parts[n % 2], f"추가 의견 {n}")

    def issue_output(self, con=True):
        return json.dumps({"issues": [
            {"title": "학생 참여", "pro": [{"text": "축제가 학생을 모은다는 의견이 있다.", "sourceIds": [str(self.pro1.pk)]}],
             "con": [{"text": "시설 개선이 먼저라는 의견이 있다.", "sourceIds": [str(self.con1.pk)]}] if con else []},
            {"title": "비용 부담", "pro": [{"text": "후원금으로도 충당한다는 의견이 있다.", "sourceIds": [str(self.pro2.pk)]}],
             "con": []},
        ]}, ensure_ascii=False)


class IssueSelectionTests(IssueFixture, TestCase):
    def test_inputs_carry_writer_stance_for_replies(self):
        self.seed()
        items, stances = select_issue_inputs(self.debate.pk)
        self.assertEqual(stances[str(self.reply.pk)], Stance.CON)  # 찬성 의견에 단 반대 측 반박
        self.assertNotIn(str(self.neu.pk), stances)  # 유보 원 의견은 넣지 않는다
        text = build_issue_text(self.debate.title, items)
        self.assertIn(f"(id={self.reply.pk}, 반대)", text)


class CleanIssuesTests(SimpleTestCase):
    stances: ClassVar = {"1": Stance.PRO, "2": Stance.CON, "3": Stance.PRO}

    def raw(self, issues):
        return json.dumps({"issues": issues}, ensure_ascii=False)

    def test_drops_sources_from_the_other_side_and_keeps_one_sided_issue(self):
        out = clean_issues(self.raw([
            {"title": "비용", "pro": [{"text": "싸다는 의견이 있다.", "sourceIds": ["1", "2", "999"]}], "con": []},
            {"title": "안전", "pro": [], "con": [{"text": "위험하다는 의견이 있다.", "sourceIds": ["1"]}]},
        ]), self.stances)
        self.assertEqual(len(out), 1)  # 반대 주장에 찬성 글만 근거로 단 쟁점은 근거가 없어 빠진다
        self.assertEqual(out[0]["pro"]["sourceIds"], ["1"])
        self.assertIsNone(out[0]["con"])

    def test_rejects_judgement(self):
        with self.assertRaises(SummaryRejected):
            clean_issues(self.raw([
                {"title": "비용", "pro": [{"text": "찬성 측이 우세하다.", "sourceIds": ["1"]}], "con": []},
            ]), self.stances)

    def test_drops_long_titles_and_duplicate_titles(self):
        out = clean_issues(self.raw([
            {"title": "비용 부담", "pro": [{"text": "싸다는 의견이 있다.", "sourceIds": ["1"]}], "con": []},
            {"title": "비용 부담", "pro": [{"text": "후원이 있다는 의견이 있다.", "sourceIds": ["3"]}], "con": []},
            {"title": "가" * 40, "pro": [{"text": "길다는 의견이 있다.", "sourceIds": ["3"]}], "con": []},
        ]), self.stances)
        self.assertEqual([i["title"] for i in out], ["비용 부담"])


@override_settings(AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
class GenerateIssueMapTests(IssueFixture, TestCase):
    def test_needs_enough_posts(self):
        self.seed()
        self.assertEqual(generate_issue_map(self.debate.pk), "insufficient")

    def test_creates_then_skips_until_inputs_change(self):
        self.seed_many()
        with patch("discussions.ai.issues.client.generate", return_value=(self.issue_output(), {})) as gen:
            self.assertEqual(generate_issue_map(self.debate.pk), "created")
            self.assertEqual(generate_issue_map(self.debate.pk), "unchanged")
            self.post(self.parts[1], "새 반대 의견")
            self.assertEqual(generate_issue_map(self.debate.pk), "created")
        self.assertEqual(gen.call_count, 2)
        self.assertEqual(AIIssueMap.objects.filter(debate=self.debate).count(), 2)

    def test_quick_debates_are_skipped(self):
        Debate.objects.filter(pk=self.debate.pk).update(type=Debate.Type.QUICK)
        self.seed_many()
        self.assertEqual(generate_issue_map(self.debate.pk), "skipped")


class IssuesApiTests(IssueFixture, TestCase):
    def test_marks_awaiting_side_and_drops_hidden_sources(self):
        self.seed()
        AIIssueMap.objects.create(
            debate=self.debate, model="m",
            issues=clean_issues(self.issue_output(), select_issue_inputs(self.debate.pk)[1]),
        )
        Opinion.objects.filter(pk=self.con1.pk).update(status=Opinion.Status.DELETED)
        res = APIClient().get(reverse("debate-issues", args=[self.debate.pk]))
        self.assertEqual(res.status_code, 200)
        issues = res.json()["data"]["issues"]
        self.assertEqual(issues[0]["title"], "학생 참여")
        self.assertIsNone(issues[0]["con"])  # 근거 글이 지워져 반대 쪽이 내려갔다
        self.assertEqual(issues[0]["awaiting"], "CON")
        self.assertEqual(issues[1]["pro"]["sources"][0]["postId"], str(self.pro2.pk))

    def test_empty_when_no_map(self):
        res = APIClient().get(reverse("debate-issues", args=[self.debate.pk]))
        self.assertEqual(res.json()["data"], {"issues": [], "createdAt": None})


class CleanCoachTests(SimpleTestCase):
    draft = "찬성하는 사람들은 진짜 생각이 없는 것 같다. 그 돈이면 냉난방기를 바꿀 수 있다."

    def raw(self, **kw):
        return json.dumps({"verdict": SUGGEST, "reasons": ["ATTACK"],
                           "suggestion": "그 돈이면 냉난방기를 바꿀 수 있다고 생각한다.", **kw}, ensure_ascii=False)

    def test_keeps_faithful_suggestion(self):
        out = clean_coach(self.raw(), self.draft)
        self.assertEqual(out["verdict"], SUGGEST)
        self.assertEqual(out["reasons"], ["ATTACK"])

    def test_unusable_suggestions_still_block_without_a_suggestion(self):
        # 2026-12-03: 공격 표현이면 제안 글을 못 쓰더라도 판정은 SUGGEST로 두고 직접 고치게 한다.
        for bad in (self.draft, "반대 측이 옳다. 그 돈이면 냉난방기를 바꿀 수 있다.", "가" * 400):
            out = clean_coach(self.raw(suggestion=bad), self.draft)
            self.assertEqual((out["verdict"], out["suggestion"]), (SUGGEST, None))
        self.assertEqual(clean_coach(self.raw(reasons=["SPELLING"]), self.draft)["verdict"], OK)
        self.assertEqual(clean_coach("not json", self.draft)["verdict"], UNAVAILABLE)

    def test_drops_rewrites_that_add_content_or_change_register(self):
        # 2026-11-25 Gemini 시험 결과 그대로: 내용을 덧붙이고 존댓말로 바꾼 제안은 보여 주지 않는다.
        added = "등록금으로 연예인을 섭외하는 것은 비효율적입니다. 그 돈으로 노후된 냉난방기를 교체하는 것이 학생들에게 훨씬 실질적인 도움이 됩니다."
        self.assertIsNone(clean_coach(self.raw(suggestion=added), self.draft)["suggestion"])
        relabel = "생성형 AI를 반대하는 것은 기술의 변화를 수용하기 어려운 입장이라고 생각한다. 하지만 미래를 대비하기 위해서는 새로운 도구를 학습하고 잘 활용하는 법을 익히는 것이 필요하다."
        self.assertIsNone(clean_coach(self.raw(suggestion=relabel), "반대하는 애들은 다 옛날 사람이라 그렇다. 도구를 잘 쓰는 법을 배우는 게 맞다.")["suggestion"])
        parent = "축제는 전교생이 모이는 유일한 행사다."
        draft = "그걸 말이라고 하냐ㅋㅋ 축제 안 가는 사람도 많다."
        polite = "축제를 전교생이 모이는 유일한 행사라고 하셨지만, 실제로 축제에 참여하지 않는 학생들도 많습니다."
        self.assertIsNone(clean_coach(self.raw(suggestion=polite), draft, parent)["suggestion"])
        same_register = "축제가 전교생이 모이는 유일한 행사라고 했지만, 축제 안 가는 사람도 많다."
        self.assertEqual(clean_coach(self.raw(suggestion=same_register), draft, parent)["verdict"], SUGGEST)

    def test_register_detection(self):
        self.assertTrue(is_polite("통금 있어도 소란은 그대로예요."))
        self.assertTrue(is_polite("반대합니다. 이유는 이렇다."))
        self.assertFalse(is_polite("그걸 말이라고 하냐ㅋㅋ 축제 안 가는 사람도 많다."))


class CoachApiTests(SummaryFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.users[1])
        self.url = reverse("debate-post-coach", args=[self.debate.pk])
        r = state._redis()
        for pattern in (f"{state.PREFIX}:coach:{self.users[1].pk}:*", f"{state.PREFIX}:coach:verdict:*"):
            for key in r.scan_iter(pattern):
                r.delete(key)

    def test_unavailable_when_disabled(self):
        res = self.client.post(self.url, {"content": "찬성하는 사람들은 생각이 없다"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"]["verdict"], UNAVAILABLE)

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_suggests_and_passes_reply_target(self):
        self.seed()
        out = json.dumps({"verdict": SUGGEST, "reasons": ["ATTACK"], "suggestion": "후원금으로 충당한다고 했지만, 후원금은 작다"}, ensure_ascii=False)
        with patch("discussions.ai.coach.client.generate", return_value=(out, {})) as gen:
            res = self.client.post(self.url, {"content": "그걸 말이라고 하냐, 후원금은 작다", "parentId": str(self.pro2.pk)}, format="json")
        self.assertEqual(res.json()["data"], {"verdict": SUGGEST, "reasons": ["ATTACK"], "suggestion": "후원금으로 충당한다고 했지만, 후원금은 작다"})
        self.assertIn("[반박 대상] 후원금으로도 충당한다", gen.call_args.args[0])
        self.assertEqual(gen.call_args.kwargs["attempts"], 1)

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_llm_failure_never_blocks(self):
        with patch("discussions.ai.coach.client.generate", side_effect=TimeoutError("slow")):
            res = self.client.post(self.url, {"content": "찬성하는 사람들은 생각이 없다"}, format="json")
        self.assertEqual(res.json()["data"]["verdict"], UNAVAILABLE)

    def test_requires_participation(self):
        self.client.force_authenticate(user=self.users[0])
        DebateParticipantModel = self.parts[0].__class__
        DebateParticipantModel.objects.filter(pk=self.parts[0].pk).delete()
        res = self.client.post(self.url, {"content": "찬성하는 사람들은 생각이 없다"}, format="json")
        self.assertEqual(res.status_code, 403)


class RequireCivilTests(SimpleTestCase):
    def setUp(self):
        r = state._redis()
        for key in r.scan_iter(f"{state.PREFIX}:coach:verdict:*"):
            r.delete(key)

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_blocks_attack_and_reuses_the_coach_verdict(self):
        from debates.api_contract import ContractError
        from discussions.ai.coach import coach, require_civil
        out = json.dumps({"verdict": SUGGEST, "reasons": ["ATTACK"], "suggestion": ""}, ensure_ascii=False)
        with patch("discussions.ai.coach.client.generate", return_value=(out, {})) as gen:
            self.assertEqual(coach(7, "주제", "찬성하는 사람들은 생각이 없다")["verdict"], SUGGEST)
            with self.assertRaises(ContractError) as caught:
                require_civil(7, "주제", "찬성하는  사람들은 생각이 없다")
        self.assertEqual(caught.exception.error["code"], "NEEDS_REWRITE")
        self.assertEqual(gen.call_count, 1)

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_passes_when_ai_fails_or_is_off(self):
        from discussions.ai.coach import require_civil
        with patch("discussions.ai.coach.client.generate", side_effect=TimeoutError("slow")):
            require_civil(7, "주제", "찬성하는 사람들은 생각이 없다")
        with override_settings(AI_COACH_ENABLED=False):
            require_civil(7, "주제", "찬성하는 사람들은 생각이 없다")


class SuggestionRetryTests(SimpleTestCase):
    def setUp(self):
        r = state._redis()
        for key in r.scan_iter(f"{state.PREFIX}:coach:*"):
            r.delete(key)

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_retries_once_when_the_first_suggestion_is_dropped(self):
        from discussions.ai.coach import coach
        draft = "그렇게 할 거면 안 하는 게 나은 거 아니냐? 왜 함?"
        bad = json.dumps({"verdict": SUGGEST, "reasons": ["MOCKING"], "suggestion": "그 방식은 효과가 없다고 생각합니다."}, ensure_ascii=False)
        good = json.dumps({"verdict": SUGGEST, "reasons": ["MOCKING"], "suggestion": "그렇게 할 거면 안 하는 게 나은 거 아닌가 싶다."}, ensure_ascii=False)
        with patch("discussions.ai.coach.client.generate", side_effect=[(bad, {}), (good, {})]) as gen:
            out = coach(11, "통금", draft)
        self.assertEqual(gen.call_count, 2)
        self.assertEqual((out["verdict"], out["suggestion"]), (SUGGEST, "그렇게 할 거면 안 하는 게 나은 거 아닌가 싶다."))

    @override_settings(AI_COACH_ENABLED=True, GEMINI_API_KEY="test", AI_SUMMARY_MONTHLY_BUDGET_USD=1000)
    def test_keeps_blocking_without_suggestion_when_retry_also_fails(self):
        from discussions.ai.coach import coach
        bad = json.dumps({"verdict": SUGGEST, "reasons": ["MOCKING"], "suggestion": "전혀 다른 새 문장을 길게 써 봅니다."}, ensure_ascii=False)
        with patch("discussions.ai.coach.client.generate", side_effect=[(bad, {}), TimeoutError("slow")]):
            out = coach(12, "통금", "그렇게 할 거면 안 하는 게 나은 거 아니냐? 왜 함?")
        self.assertEqual((out["verdict"], out["suggestion"]), (SUGGEST, None))
