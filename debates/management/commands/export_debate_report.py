"""종료된 토론의 비식별 분석 리포트를 내보낸다(조회만 하고 DB를 바꾸지 않는다).

예)
  python manage.py export_debate_report 12                      # Markdown을 화면에
  python manage.py export_debate_report 12 13 --format json -o reports.json
  python manage.py export_debate_report --all-closed --format jsonl -o dataset.jsonl
"""
import json

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "종료된 토론을 개인정보 없는 분석 리포트(Markdown/JSON/JSONL)로 내보낸다."

    def add_arguments(self, parser):
        parser.add_argument("debate_ids", nargs="*", type=int)
        parser.add_argument("--all-closed", action="store_true", help="종료된 토론 전체(취소 제외)")
        parser.add_argument("--format", choices=("md", "json", "jsonl"), default="md")
        parser.add_argument("-o", "--output", help="파일 경로(없으면 화면에 출력)")

    def handle(self, *args, **options):
        from django.utils import timezone

        from debates.insight_report import ReportUnavailable, build_report, render_markdown
        from debates.models import Debate

        ids = list(dict.fromkeys(options["debate_ids"]))
        now = timezone.now()
        if options["all_closed"]:
            closed = [
                d.pk for d in Debate.objects.with_deadline()
                .filter(status__in=(Debate.Status.OPEN, Debate.Status.CLOSED)).order_by("pk")
                if d.effective_status(now) == Debate.Status.CLOSED
            ]
            ids += [pk for pk in closed if pk not in ids]
        if not ids:
            raise CommandError("토론 번호를 주거나 --all-closed를 쓰세요.")

        reports, skipped = [], []
        for debate_id in ids:
            try:
                reports.append(build_report(debate_id, now=now))
            except ReportUnavailable as e:
                if not options["all_closed"]:
                    raise CommandError(str(e)) from e
                skipped.append(debate_id)

        fmt = options["format"]
        if fmt == "md":
            text = "\n\n---\n\n".join(render_markdown(r) for r in reports)
        elif fmt == "json":
            text = json.dumps(reports[0] if len(reports) == 1 else reports, ensure_ascii=False, indent=2)
        else:
            text = "\n".join(json.dumps(r, ensure_ascii=False) for r in reports)

        if options["output"]:
            with open(options["output"], "w", encoding="utf-8") as f:
                f.write(text + "\n")
            self.stderr.write(f"리포트 {len(reports)}개를 {options['output']}에 썼어요."
                              + (f" 건너뜀: {skipped}" if skipped else ""))
        else:
            self.stdout.write(text)
