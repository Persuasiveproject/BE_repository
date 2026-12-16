"""종료 토론의 AI 분석·토론 이야기 초안을 만든다(검수 대기로 저장).

  python manage.py generate_insights 12 13
  python manage.py generate_insights --missing   # 아직 분석이 없는 종료 토론 전부(최대 50개)
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "종료 토론의 AI 분석·토론 이야기 초안을 만든다."

    def add_arguments(self, parser):
        parser.add_argument("debate_ids", nargs="*", type=int)
        parser.add_argument("--missing", action="store_true")
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        from django.utils import timezone

        from datasales.insight_ai import InsightSkipped, generate_insight
        from datasales.views import closed_debates

        ids = list(options["debate_ids"])
        if options["missing"]:
            ids += list(closed_debates(timezone.now()).filter(insight__isnull=True).order_by("-ended_at")
                        .values_list("pk", flat=True)[: options["limit"]])
        if not ids:
            raise CommandError("토론 번호를 주거나 --missing을 쓰세요.")
        for debate_id in dict.fromkeys(ids):
            try:
                generate_insight(debate_id)
                self.stdout.write(f"#{debate_id} 초안 저장")
            except InsightSkipped as e:
                self.stdout.write(f"#{debate_id} 건너뜀: {e}")
