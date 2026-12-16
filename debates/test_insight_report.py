import json
import os
import tempfile
from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from discussions.models import AIIssueMap, AISummary, Opinion, Persuasion

from .insight_report import ReportUnavailable, build_report, render_markdown
from .models import Category, Debate, DebateParticipant, Stance


class ReportFixture:
    def make_debate(self, *, participants, changed=0, closed=True):
        self.category = getattr(self, "category", None) or Category.objects.create(name="사회")
        creator = User.objects.create_user(f"c{Debate.objects.count()}@example.com", "개설자")
        now = timezone.now()
        debate = Debate.objects.create(
            creator=creator, category=self.category, type=Debate.Type.ENDLESS, title="주 4일제 도입",
            content="설명", started_at=now - timedelta(hours=80),
            ends_at=now - timedelta(hours=8) if closed else now + timedelta(hours=8),
            status=Debate.Status.CLOSED if closed else Debate.Status.OPEN,
            closed_at=now - timedelta(hours=8) if closed else None,
        )
        rows = []
        for n in range(participants):
            user = User.objects.create_user(
                f"u{debate.pk}-{n}@example.com", f"닉네임{n}", gender="F" if n % 2 else "M",
                birth_year=1990 + n % 20, region="서울", statistics_consent=n % 3 != 0,
            )
            stance = Stance.PRO if n % 2 else Stance.CON
            current = Stance.CON if (n < changed and stance == Stance.PRO) else stance
            if n < changed and stance == Stance.CON:
                current = Stance.PRO
            rows.append(DebateParticipant.objects.create(
                debate=debate, user=user, anonymous_no=n + 1, initial_stance=stance, current_stance=current,
            ))
        return debate, rows

    def opinion(self, debate, participant, text="근거가 되는 통계가 있어요", **kw):
        return Opinion.objects.create(
            debate=debate, participant=participant, stance_at_write=participant.initial_stance,
            content=text, content_plain=text, **kw,
        )


class InsightReportTests(ReportFixture, TestCase):
    def test_large_debate_has_transitions_persuasion_and_demographics_without_identifiers(self):
        debate, people = self.make_debate(participants=24, changed=6)
        writer = people[1]
        top = self.opinion(debate, writer, "출퇴근 시간이 줄면 생산성이 오른다는 해외 실험 결과가 있어요", upvote_count=9)
        self.opinion(debate, people[2], "반박입니다", parent=top, root=top)
        for p in people[:6]:
            Persuasion.objects.create(opinion=top, persuaded_user=p.user, from_stance=p.initial_stance,
                                      to_stance=p.current_stance)
        AISummary.objects.create(debate=debate, stance="PRO", summary_text="찬성 요약", source_opinion_ids=[], model="m")
        AIIssueMap.objects.create(debate=debate, model="m", issues=[
            {"title": "생산성", "pro": {"text": "오른다", "sourceIds": [str(top.pk)]}, "con": None},
        ])

        report = build_report(debate.pk)

        self.assertEqual(report["stance"]["totalParticipants"], 24)
        self.assertTrue(report["stance"]["detailed"])
        self.assertEqual(report["stance"]["changed"], 6)
        self.assertEqual(sum(t["count"] for t in report["stance"]["transitions"]), 24)
        self.assertEqual(report["persuasion"]["total"], 6)
        self.assertEqual(report["persuasion"]["topOpinions"][0]["persuadedCount"], 6)
        self.assertEqual(sum(r["count"] for r in report["persuasion"]["byDirection"]), 6)
        self.assertEqual((report["content"]["opinions"], report["content"]["rebuttals"]), (1, 1))
        self.assertEqual(report["ai"]["issues"], [{"title": "생산성", "pro": "오른다", "con": None}])
        self.assertIsNotNone(report["demographics"])
        unanswered = next(r for r in report["demographics"]["gender"] if r["label"] == "미응답")
        self.assertEqual(unanswered["count"], 8)  # 동의하지 않은 회원(n % 3 == 0)

        dumped = json.dumps(report, ensure_ascii=False)
        for p in people:
            self.assertNotIn(p.user.email, dumped)
            self.assertNotIn(p.user.nickname, dumped)
        self.assertNotIn("sourceIds", dumped)
        self.assertNotIn("anonymous", dumped.lower())
        self.assertIn("입장 이동", render_markdown(report))

    def test_small_debate_hides_detailed_statistics(self):
        debate, people = self.make_debate(participants=19, changed=4)
        op = self.opinion(debate, people[0])
        Persuasion.objects.create(opinion=op, persuaded_user=people[1].user, from_stance="PRO", to_stance="CON")

        report = build_report(debate.pk)

        self.assertFalse(report["stance"]["detailed"])
        for key in ("initial", "transitions", "changed", "kept"):
            self.assertNotIn(key, report["stance"])
        self.assertNotIn("byDirection", report["persuasion"])
        self.assertIsNone(report["demographics"])
        self.assertEqual(report["persuasion"]["total"], 1)
        self.assertIn("20명 미만", render_markdown(report))

    def test_hidden_deleted_or_withdrawn_authors_are_not_quoted(self):
        debate, people = self.make_debate(participants=3)
        hidden = self.opinion(debate, people[0], "숨김 처리된 글", status=Opinion.Status.FILTERED)
        gone = self.opinion(debate, people[1], "탈퇴 회원의 글")
        people[1].user.status = User.Status.DELETED
        people[1].user.save(update_fields=["status"])
        for op in (hidden, gone):
            Persuasion.objects.create(opinion=op, persuaded_user=people[2].user, from_stance="PRO", to_stance="CON")

        text = json.dumps(build_report(debate.pk), ensure_ascii=False)

        self.assertNotIn("숨김 처리된 글", text)
        self.assertNotIn("탈퇴 회원의 글", text)

    def test_open_canceled_and_missing_debates_are_refused(self):
        open_debate, _ = self.make_debate(participants=1, closed=False)
        canceled, _ = self.make_debate(participants=1)
        Debate.objects.filter(pk=canceled.pk).update(status=Debate.Status.CANCELED)
        for debate_id in (open_debate.pk, canceled.pk, 999999):
            with self.assertRaises(ReportUnavailable):
                build_report(debate_id)

    def test_open_debate_past_deadline_counts_as_closed(self):
        debate, _ = self.make_debate(participants=2, closed=False)
        Debate.objects.filter(pk=debate.pk).update(ends_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(build_report(debate.pk)["stance"]["totalParticipants"], 2)


class ExportCommandAndAdminTests(ReportFixture, TestCase):
    def test_command_writes_jsonl_for_all_closed_debates(self):
        closed, _ = self.make_debate(participants=2)
        self.make_debate(participants=1, closed=False)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.jsonl")
            call_command("export_debate_report", "--all-closed", "--format", "jsonl", "-o", path)
            with open(path, encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
        self.assertEqual([r["debate"]["id"] for r in rows], [closed.pk])

    def test_command_refuses_open_debate_by_id(self):
        debate, _ = self.make_debate(participants=1, closed=False)
        with self.assertRaises(CommandError):
            call_command("export_debate_report", str(debate.pk))

    def test_admin_action_downloads_markdown(self):
        debate, _ = self.make_debate(participants=2)
        admin = User.objects.create_user("admin@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.client.force_login(admin)
        response = self.client.post("/admin/debates/debate/", {
            "action": "download_report_markdown", "_selected_action": [debate.pk],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("토론 분석 리포트", response.content.decode())

    def test_admin_action_on_open_debate_warns_instead_of_downloading(self):
        debate, _ = self.make_debate(participants=1, closed=False)
        admin = User.objects.create_user("admin2@example.com", "관리자", "pw-test-123", role=User.Role.ADMIN)
        self.client.force_login(admin)
        response = self.client.post("/admin/debates/debate/", {
            "action": "download_report_json", "_selected_action": [debate.pk],
        })
        self.assertEqual(response.status_code, 302)
