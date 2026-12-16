import json
from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone

from .api_contract import ContractError
from .cancel import cancel_debate
from .insight_report import ReportUnavailable, build_report, render_markdown
from .models import Debate

TEST_PREFIX = "[테스트] "
QUICK_MINUTES = (5, 10, 15)
ENDLESS_HOURS = 72


class TestDebateForm(forms.ModelForm):
    """관리자 페이지에서 바로 열리는 시험용 토론. 코인을 쓰지 않고 지금부터 진행된다."""

    content = forms.CharField(label="설명", widget=forms.Textarea, required=False, initial="시험용 토론이에요.")
    duration_minutes = forms.TypedChoiceField(
        label="간단토론 시간(분)", coerce=int, required=False,
        choices=[(m, f"{m}분") for m in QUICK_MINUTES], initial=10,
    )
    mark_test = forms.BooleanField(label=f"제목 앞에 '{TEST_PREFIX.strip()}' 붙이기", required=False, initial=True)

    class Meta:
        model = Debate
        fields = ("type", "category", "title", "content", "duration_minutes")


@admin.register(Debate)
class DebateAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "type", "status", "category", "creator", "participant_count", "opinion_count", "created_at")
    list_filter = ("status", "type", "category")
    search_fields = ("title",)
    ordering = ("-created_at",)
    list_per_page = 50
    actions = ("hide_debates", "download_report_markdown", "download_report_json", "make_ai_insight")

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = TestDebateForm
        return super().get_form(request, obj, **kwargs)

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("type", "category", "title", "mark_test", "content", "duration_minutes")
        return super().get_fields(request, obj)

    def get_readonly_fields(self, request, obj=None):
        # 이미 있는 토론은 여기서 고치지 않는다(목록에서 숨기기만 한다).
        if obj is not None:
            return [field.name for field in Debate._meta.fields]
        return ()

    def save_model(self, request, obj, form, change):
        if change:
            return
        now = timezone.now()
        title = form.cleaned_data["title"].strip()
        if form.cleaned_data.get("mark_test") and not title.startswith(TEST_PREFIX.strip()):
            title = TEST_PREFIX + title
        obj.title = title[:100]
        obj.content = form.cleaned_data.get("content") or "시험용 토론이에요."
        obj.creator = request.user
        obj.status = Debate.Status.OPEN
        obj.coin_cost = 0
        obj.started_at = now
        if obj.type == Debate.Type.QUICK:
            obj.duration_minutes = form.cleaned_data.get("duration_minutes") or 10
            obj.ends_at = now + timedelta(minutes=obj.duration_minutes)
        else:
            obj.duration_minutes = None
            obj.ends_at = now + timedelta(hours=ENDLESS_HOURS)
        obj.save()

    @admin.action(description="고른 토론 숨기기(목록·검색에서 빠짐)", permissions=["change"])
    def hide_debates(self, request, queryset):
        hidden = skipped = 0
        for debate_id in queryset.values_list("pk", flat=True):
            try:
                with transaction.atomic():
                    debate = Debate.objects.with_deadline().select_for_update().get(pk=debate_id)
                    if debate.status == Debate.Status.CANCELED:
                        skipped += 1
                        continue
                    if debate.started_at is not None and debate.effective_status(timezone.now()) == Debate.Status.OPEN:
                        # 진행 중이면 기존 취소 절차를 그대로 쓴다(환불 없이).
                        cancel_debate(debate_id=debate_id, operator=request.user, refund=False, reason="관리자 정리")
                    else:
                        # 끝났거나 아직 열리지 않은 토론은 상태만 바꿔 숨긴다.
                        debate.status = Debate.Status.CANCELED
                        debate.canceled_at = timezone.now()
                        debate.canceled_by = request.user
                        debate.cancel_reason = "관리자 정리"
                        debate.save(update_fields=["status", "canceled_at", "canceled_by", "cancel_reason"])
                hidden += 1
            except ContractError:
                skipped += 1
        self.message_user(request, f"토론 {hidden}개를 숨겼어요." + (f" {skipped}개는 건너뛰었어요." if skipped else ""),
                          messages.SUCCESS if hidden else messages.WARNING)

    def _report_response(self, request, queryset, fmt):
        reports, skipped = [], []
        now = timezone.now()
        for debate_id in queryset.order_by("pk").values_list("pk", flat=True):
            try:
                reports.append(build_report(debate_id, now=now))
            except ReportUnavailable:
                skipped.append(debate_id)
        if not reports:
            self.message_user(request, "종료된 토론을 골라 주세요. 진행 중이거나 취소된 토론은 리포트를 만들지 않아요.",
                              messages.WARNING)
            return None
        stamp = timezone.localtime(now).strftime("%Y%m%d-%H%M")
        if fmt == "md":
            body = "\n\n---\n\n".join(render_markdown(r) for r in reports)
            response = HttpResponse(body, content_type="text/markdown; charset=utf-8")
        else:
            body = json.dumps(reports[0] if len(reports) == 1 else reports, ensure_ascii=False, indent=2)
            response = HttpResponse(body, content_type="application/json; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="debate-report-{stamp}.{fmt}"'
        return response

    @admin.action(description="분석 리포트 내려받기(Markdown, 종료된 토론)", permissions=["view"])
    def download_report_markdown(self, request, queryset):
        return self._report_response(request, queryset, "md")

    @admin.action(description="분석 리포트 내려받기(JSON, 종료된 토론)", permissions=["view"])
    def download_report_json(self, request, queryset):
        return self._report_response(request, queryset, "json")

    @admin.action(description="AI 분석·토론 이야기 초안 만들기(종료된 토론)", permissions=["change"])
    def make_ai_insight(self, request, queryset):
        from datasales.insight_ai import InsightSkipped, generate_insight

        made, failed = 0, []
        for debate_id in queryset.values_list("pk", flat=True)[:20]:
            try:
                generate_insight(debate_id)
                made += 1
            except InsightSkipped as e:
                failed.append(f"#{debate_id}: {e}")
        if made:
            self.message_user(request, f"{made}건을 만들었어요. '토론 AI 분석·이야기'에서 검수해 주세요.", messages.SUCCESS)
        for error in failed:
            self.message_user(request, error, messages.WARNING)

    def has_delete_permission(self, request, obj=None):
        # 의견·참여 기록이 묶여 있어 지우지 않고 숨긴다.
        return False
