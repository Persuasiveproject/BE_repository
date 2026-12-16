from django.contrib import admin, messages

from .assist_ai import build_digest, draft_request, open_requested_debate
from .insight_ai import InsightSkipped, generate_insight
from .models import DataClient, DataDelivery, DebateInsight, ReportOrder, TrendDigest
from .services import OrderStateError, cancel_order, confirm_payment, deliver_order, issue_api_key, send_quote


@admin.register(DataClient)
class DataClientAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "contact_email", "status", "subscription_plan", "subscription_until",
                    "api_key_prefix", "created_at")
    list_filter = ("status", "subscription_plan")
    search_fields = ("name", "contact_email")
    readonly_fields = ("api_key_prefix", "subscription_plan", "subscription_until", "created_at")
    actions = ("issue_key",)

    @admin.action(description="API 키 발급(이전 키는 바로 못 씀)", permissions=["change"])
    def issue_key(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, "API 키는 고객 한 곳씩 발급해 주세요.", messages.WARNING)
            return
        client = queryset.get()
        raw = issue_api_key(client)
        self.message_user(request, f"{client.name} API 키: {raw}  — 지금 한 번만 보여요. 고객에게 안전하게 전달해 주세요.",
                          messages.SUCCESS)


def _run(modeladmin, request, queryset, func, done, errors=(OrderStateError, InsightSkipped)):
    ok, failed = 0, []
    for pk in queryset.values_list("pk", flat=True):
        try:
            func(pk)
            ok += 1
        except errors as e:
            failed.append(f"#{pk}: {e}")
    if ok:
        modeladmin.message_user(request, f"{ok}건을 {done}.", messages.SUCCESS)
    for error in failed:
        modeladmin.message_user(request, error, messages.WARNING)


@admin.register(ReportOrder)
class ReportOrderAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "kind", "status", "debate", "plan", "price_krw", "created_at", "paid_at",
                    "delivered_at")
    list_filter = ("status", "kind")
    search_fields = ("client__name", "topic")
    raw_id_fields = ("debate",)
    readonly_fields = ("client", "kind", "status", "plan", "topic", "note", "quoted_at", "paid_at", "delivered_at",
                       "created_at")
    fieldsets = (
        (None, {"fields": ("client", "kind", "status", "plan", "topic", "note", "created_at")}),
        ("견적·결제", {"fields": ("price_krw", "payment_method", "payment_ref", "quoted_at", "paid_at", "delivered_at")}),
        ("의뢰형 토론", {"fields": ("draft_title", "draft_content", "draft_category", "debate")}),
    )
    actions = ("quote", "confirm", "deliver", "cancel", "ai_request_draft", "open_debate")

    def has_add_permission(self, request):
        return False  # 주문은 고객 API로만 들어온다.

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="① 견적 보내기(견적 금액 입력 후)", permissions=["change"])
    def quote(self, request, queryset):
        _run(self, request, queryset, send_quote, "결제 대기로 바꿨어요")

    @admin.action(description="② 결제 확인(입금·세금계산서 확인 후)", permissions=["change"])
    def confirm(self, request, queryset):
        _run(self, request, queryset, confirm_payment, "결제 완료로 바꿨어요(바로 줄 수 있으면 제공까지)")

    @admin.action(description="③ 리포트 제공(의뢰형 토론이 끝난 뒤)", permissions=["change"])
    def deliver(self, request, queryset):
        _run(self, request, queryset, deliver_order, "제공했어요")

    @admin.action(description="주문 취소", permissions=["change"])
    def cancel(self, request, queryset):
        _run(self, request, queryset, cancel_order, "취소했어요")

    @admin.action(description="의뢰형: AI 토론 초안 만들기", permissions=["change"])
    def ai_request_draft(self, request, queryset):
        _run(self, request, queryset, draft_request, "초안을 만들었어요. 확인·수정한 뒤 토론을 열어 주세요")

    @admin.action(description="의뢰형: 초안으로 토론 열기", permissions=["change"])
    def open_debate(self, request, queryset):
        _run(self, request, queryset, lambda pk: open_requested_debate(pk, request.user), "토론을 열고 주문에 연결했어요")


@admin.register(DebateInsight)
class DebateInsightAdmin(admin.ModelAdmin):
    list_display = ("debate_id", "debate", "analysis_status", "story_status", "story_title", "created_at", "published_at")
    list_filter = ("analysis_status", "story_status")
    search_fields = ("debate__title", "story_title")
    readonly_fields = ("debate", "analysis_status", "story_status", "model", "created_at", "reviewed_at", "published_at")
    fieldsets = (
        (None, {"fields": ("debate", "model", "created_at")}),
        ("판매 리포트용 분석", {"fields": ("factors", "conditions", "analysis_status", "reviewed_at")}),
        ("공개용 토론 이야기", {"fields": ("story_title", "story_body", "story_status", "published_at")}),
        ("개인정보", {"fields": ("flagged_opinion_ids",)}),
    )
    actions = ("approve", "reject", "publish", "hide", "regenerate")

    def has_add_permission(self, request):
        return False  # 토론 목록의 'AI 분석 만들기'로 만든다.

    def _set(self, request, queryset, done, **fields):
        from django.utils import timezone
        now = timezone.now()
        values = {k: (now if v == "now" else v) for k, v in fields.items()}
        n = queryset.update(**values)
        self.message_user(request, f"{n}건을 {done}.", messages.SUCCESS)

    @admin.action(description="분석 승인(판매 리포트에 넣기)", permissions=["change"])
    def approve(self, request, queryset):
        self._set(request, queryset, "승인했어요", analysis_status=DebateInsight.Review.APPROVED, reviewed_at="now")

    @admin.action(description="분석 반려", permissions=["change"])
    def reject(self, request, queryset):
        self._set(request, queryset, "반려했어요", analysis_status=DebateInsight.Review.REJECTED, reviewed_at="now")

    @admin.action(description="이야기 발행(누구나 읽기)", permissions=["change"])
    def publish(self, request, queryset):
        empty = queryset.filter(story_title="") | queryset.filter(story_body="")
        if empty.exists():
            self.message_user(request, "제목이나 본문이 빈 이야기는 발행할 수 없어요.", messages.WARNING)
        ready = queryset.exclude(pk__in=empty.values("pk"))
        targets = list(ready.select_related("debate"))
        self._set(request, ready, "발행했어요", story_status=DebateInsight.Story.PUBLISHED, published_at="now")
        from engagement.notifications import notify_story_published
        for insight in targets:
            notify_story_published(insight.debate)

    @admin.action(description="이야기 내리기", permissions=["change"])
    def hide(self, request, queryset):
        self._set(request, queryset, "내렸어요", story_status=DebateInsight.Story.HIDDEN)

    @admin.action(description="AI로 다시 만들기(승인·발행 전만)", permissions=["change"])
    def regenerate(self, request, queryset):
        _run(self, request, queryset, lambda pk: generate_insight(DebateInsight.objects.get(pk=pk).debate_id), "다시 만들었어요")


@admin.register(TrendDigest)
class TrendDigestAdmin(admin.ModelAdmin):
    list_display = ("id", "period_start", "period_end", "category", "status", "created_at")
    list_filter = ("status", "category")
    readonly_fields = ("status", "stats", "model", "created_at")
    fields = ("period_start", "period_end", "category", "summary", "status", "stats", "model", "created_at")
    actions = ("approve", "reject", "rebuild")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:
            try:
                build_digest(obj.pk)
                self.message_user(request, "AI 요약 초안을 만들었어요. 읽어 보고 승인해 주세요.", messages.SUCCESS)
            except InsightSkipped as e:
                self.message_user(request, str(e), messages.WARNING)

    @admin.action(description="승인(구독 고객에게 보이기)", permissions=["change"])
    def approve(self, request, queryset):
        n = queryset.exclude(summary="").update(status=TrendDigest.Review.APPROVED)
        self.message_user(request, f"{n}건을 승인했어요.", messages.SUCCESS)

    @admin.action(description="반려", permissions=["change"])
    def reject(self, request, queryset):
        n = queryset.update(status=TrendDigest.Review.REJECTED)
        self.message_user(request, f"{n}건을 반려했어요.", messages.SUCCESS)

    @admin.action(description="AI로 다시 만들기", permissions=["change"])
    def rebuild(self, request, queryset):
        _run(self, request, queryset, build_digest, "다시 만들었어요")


@admin.register(DataDelivery)
class DataDeliveryAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "kind", "order", "debate_ids", "file_format", "created_at")
    list_filter = ("kind", "client")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
