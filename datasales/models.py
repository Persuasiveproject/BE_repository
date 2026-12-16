"""데이터 수익화 5단계 '판매': 기업·기관 고객, 주문(단건·의뢰형·구독), 제공 기록.

실제 결제(PG)는 연동하지 않는다. 관리자가 입금·세금계산서를 확인한 뒤 결제 확인을 누른다.
가격은 주문마다 관리자가 견적으로 정한다(코드에 단가를 두지 않는다).
"""
from django.db import models


class DataClient(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "이용 중"
        SUSPENDED = "SUSPENDED", "중지"

    class Plan(models.TextChoices):
        NONE = "NONE", "없음"
        MONTHLY = "MONTHLY", "월 구독"
        YEARLY = "YEARLY", "연 구독"

    name = models.CharField("고객명", max_length=100)
    contact_email = models.EmailField("담당자 이메일")
    status = models.CharField("상태", max_length=10, choices=Status.choices, default=Status.ACTIVE)
    api_key_hash = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    api_key_prefix = models.CharField("API 키 앞자리", max_length=12, blank=True, editable=False)
    subscription_plan = models.CharField("구독", max_length=8, choices=Plan.choices, default=Plan.NONE)
    subscription_until = models.DateTimeField("구독 만료", null=True, blank=True)
    memo = models.TextField("메모", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "data_clients"
        verbose_name = verbose_name_plural = "데이터 고객"

    def __str__(self):
        return self.name

    def subscribed(self, at):
        return self.subscription_until is not None and self.subscription_until > at


class ReportOrder(models.Model):
    class Kind(models.TextChoices):
        SINGLE = "SINGLE", "단건 리포트"
        REQUEST = "REQUEST", "의뢰형 토론"
        SUBSCRIPTION = "SUBSCRIPTION", "정기 구독"

    class Status(models.TextChoices):
        REQUESTED = "REQUESTED", "접수"
        AWAITING_PAYMENT = "AWAITING_PAYMENT", "결제 대기"
        PAID = "PAID", "결제 완료"
        DELIVERED = "DELIVERED", "제공 완료"
        CANCELED = "CANCELED", "취소"

    class PaymentMethod(models.TextChoices):
        BANK_TRANSFER = "BANK_TRANSFER", "계좌 입금"
        INVOICE = "INVOICE", "세금계산서"
        OTHER = "OTHER", "기타"

    client = models.ForeignKey(DataClient, on_delete=models.PROTECT, related_name="orders", verbose_name="고객")
    kind = models.CharField("종류", max_length=12, choices=Kind.choices)
    status = models.CharField("상태", max_length=16, choices=Status.choices, default=Status.REQUESTED)
    debate = models.ForeignKey("debates.Debate", on_delete=models.PROTECT, null=True, blank=True,
                               verbose_name="토론")
    plan = models.CharField("구독 종류", max_length=8, choices=DataClient.Plan.choices, blank=True)
    topic = models.CharField("의뢰 주제", max_length=200, blank=True)
    note = models.TextField("요청 내용", blank=True)
    price_krw = models.PositiveIntegerField("견적 금액(원)", null=True, blank=True)
    payment_method = models.CharField("결제 수단", max_length=16, choices=PaymentMethod.choices, blank=True)
    payment_ref = models.CharField("입금·계산서 확인 번호", max_length=100, blank=True)
    quoted_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    report = models.JSONField("제공한 리포트", null=True, blank=True, editable=False)
    draft_title = models.CharField("토론 제목 초안", max_length=100, blank=True)
    draft_content = models.TextField("토론 설명 초안", blank=True)
    draft_category = models.ForeignKey("debates.Category", on_delete=models.PROTECT, null=True, blank=True,
                                       related_name="+", verbose_name="분야 초안")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "data_report_orders"
        ordering = ("-created_at", "-id")
        verbose_name = verbose_name_plural = "데이터 주문"

    def __str__(self):
        return f"#{self.pk} {self.client} {self.get_kind_display()}"


class DataDelivery(models.Model):
    """고객에게 실제로 나간 데이터 기록(감사용)."""

    class Kind(models.TextChoices):
        ORDER_REPORT = "ORDER_REPORT", "주문 리포트"
        SUBSCRIPTION_REPORT = "SUBSCRIPTION_REPORT", "구독 리포트"
        DATASET = "DATASET", "기간 데이터셋"
        DIGEST = "DIGEST", "기간 동향 요약"

    client = models.ForeignKey(DataClient, on_delete=models.PROTECT, related_name="deliveries")
    order = models.ForeignKey(ReportOrder, on_delete=models.SET_NULL, null=True, blank=True)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    debate_ids = models.JSONField(default=list)
    file_format = models.CharField(max_length=8)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "data_deliveries"
        ordering = ("-created_at", "-id")
        verbose_name = verbose_name_plural = "데이터 제공 기록"


class DebateInsight(models.Model):
    """종료 토론의 AI 분석(설득 요인·수용 조건)과 공개용 '토론 이야기' 초안. 사람이 승인해야 나간다."""

    class Review(models.TextChoices):
        DRAFT = "DRAFT", "검수 대기"
        APPROVED = "APPROVED", "승인"
        REJECTED = "REJECTED", "반려"

    class Story(models.TextChoices):
        DRAFT = "DRAFT", "초안"
        PUBLISHED = "PUBLISHED", "발행"
        HIDDEN = "HIDDEN", "내림"

    debate = models.OneToOneField("debates.Debate", on_delete=models.CASCADE, related_name="insight", verbose_name="토론")
    factors = models.JSONField("설득 요인", default=list, blank=True)
    conditions = models.JSONField("수용 조건", default=list, blank=True)
    analysis_status = models.CharField("분석 검수", max_length=8, choices=Review.choices, default=Review.DRAFT)
    story_title = models.CharField("이야기 제목", max_length=60, blank=True)
    story_body = models.TextField("이야기 본문", blank=True)
    story_status = models.CharField("이야기 상태", max_length=9, choices=Story.choices, default=Story.DRAFT)
    flagged_opinion_ids = models.JSONField("개인정보 의심 글", default=list, blank=True)
    model = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "debate_insights"
        verbose_name = verbose_name_plural = "토론 AI 분석·이야기"

    def __str__(self):
        return f"{self.debate_id} {self.debate.title}"


class TrendDigest(models.Model):
    """구독 고객용 기간 동향 요약. 수치는 서버가 계산하고 문장만 AI가 쓴다. 승인해야 나간다."""

    class Review(models.TextChoices):
        DRAFT = "DRAFT", "검수 대기"
        APPROVED = "APPROVED", "승인"
        REJECTED = "REJECTED", "반려"

    period_start = models.DateField("시작일")
    period_end = models.DateField("종료일")
    category = models.ForeignKey("debates.Category", on_delete=models.PROTECT, null=True, blank=True, verbose_name="분야")
    stats = models.JSONField(default=dict, editable=False)
    summary = models.TextField("동향 요약", blank=True)
    status = models.CharField("검수", max_length=8, choices=Review.choices, default=Review.DRAFT)
    model = models.CharField(max_length=50, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "trend_digests"
        ordering = ("-period_end", "-id")
        verbose_name = verbose_name_plural = "기간 동향 요약"

    def __str__(self):
        return f"{self.period_start}~{self.period_end} {self.category or '전체'}"
