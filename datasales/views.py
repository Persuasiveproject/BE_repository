import json
from datetime import datetime, time

from django.db.models import Q
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from debates.api_contract import ContractError, ContractResponseMixin
from debates.demographics import participants_for_result
from debates.insight_report import ReportUnavailable, build_report, render_markdown
from debates.models import Debate
from debates.serializers import utc
from debates.results import MIN_TRANSITION_PARTICIPANTS

from .auth import DataApiKeyAuthentication, IsDataClient
from .models import DataDelivery, ReportOrder, TrendDigest
from .services import create_order, log_delivery, order_json

PAGE_SIZE = 20
DATASET_LIMIT = 500


class DataApiView(ContractResponseMixin, APIView):
    authentication_classes = [DataApiKeyAuthentication]
    permission_classes = [IsDataClient]

    @property
    def client(self):
        return self.request.auth


def closed_debates(now):
    return (
        Debate.objects.with_deadline()
        .filter(Q(status=Debate.Status.CLOSED) | Q(status=Debate.Status.OPEN, deadline__lte=now))
        .annotate(ended_at=Coalesce("closed_at", "deadline"))
        .select_related("category")
    )


def file_format(request):
    # DRF가 ?format=을 응답 형식 선택에 쓰므로 output으로 받는다.
    fmt = request.query_params.get("output", "json")
    if fmt not in ("json", "md"):
        raise ContractError(400, "VALIDATION_ERROR", "output은 json 또는 md예요.")
    return fmt


def report_response(report, fmt):
    if fmt == "md":
        return HttpResponse(render_markdown(report), content_type="text/markdown; charset=utf-8")
    return Response({"data": report})


class MeView(DataApiView):
    def get(self, request):
        c, now = self.client, timezone.now()
        return Response({"data": {
            "name": c.name,
            "subscription": {
                "active": c.subscribed(now),
                "plan": c.subscription_plan,
                "until": utc(c.subscription_until),
            },
        }})


class CatalogView(DataApiView):
    """판매할 수 있는 종료 토론 목록. 본문·의견은 담지 않는다."""

    def get(self, request):
        try:
            page = max(1, int(request.query_params.get("page", 1)))
        except ValueError:
            raise ContractError(400, "VALIDATION_ERROR", "page는 1 이상의 숫자예요.")
        now = timezone.now()
        qs = closed_debates(now).order_by("-ended_at", "-pk")
        category = request.query_params.get("category")
        if category:
            qs = qs.filter(category__name=category)
        rows = list(qs[(page - 1) * PAGE_SIZE: page * PAGE_SIZE + 1])
        items = []
        for d in rows[:PAGE_SIZE]:
            participants = participants_for_result(d).count()  # 리포트와 같은 기준
            items.append({
                "debateId": str(d.pk),
                "title": d.title,
                "category": d.category.name,
                "type": d.type,
                "closedAt": utc(d.ended_at),
                "participants": participants,
                "detailedStatistics": participants >= MIN_TRANSITION_PARTICIPANTS,
            })
        return Response({"data": {"debates": items, "page": page, "hasNext": len(rows) > PAGE_SIZE}})


class OrdersView(DataApiView):
    def get(self, request):
        orders = ReportOrder.objects.filter(client=self.client).select_related("debate")[:100]
        return Response({"data": {"orders": [order_json(o) for o in orders]}})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        order, created = create_order(self.client, data)
        return Response({"data": order_json(order)}, status=201 if created else 200)


class OrderMixin:
    def get_order(self, order_id):
        order = ReportOrder.objects.filter(client=self.client, pk=order_id).first()
        if order is None:
            raise ContractError(404, "ORDER_NOT_FOUND", "주문을 찾을 수 없어요.")
        return order


class OrderDetailView(OrderMixin, DataApiView):
    def get(self, request, order_id):
        return Response({"data": order_json(self.get_order(order_id))})


class OrderReportView(OrderMixin, DataApiView):
    def get(self, request, order_id):
        fmt = file_format(request)
        order = self.get_order(order_id)
        if order.status != ReportOrder.Status.DELIVERED or order.report is None:
            raise ContractError(409, "REPORT_NOT_READY", "결제 확인 후 리포트가 준비되면 받을 수 있어요.",
                                details={"status": order.status})
        log_delivery(self.client, DataDelivery.Kind.ORDER_REPORT, [order.debate_id], fmt, order)
        return report_response(order.report, fmt)


def require_subscription(client):
    if not client.subscribed(timezone.now()):
        raise ContractError(403, "SUBSCRIPTION_REQUIRED", "구독 중인 고객만 바로 받을 수 있어요. 단건 주문을 이용해 주세요.")


class SubscriptionReportView(DataApiView):
    def get(self, request, debate_id):
        fmt = file_format(request)
        require_subscription(self.client)
        try:
            report = build_report(debate_id)
        except ReportUnavailable:
            raise ContractError(404, "REPORT_NOT_AVAILABLE", "종료된 토론만 받을 수 있어요.")
        log_delivery(self.client, DataDelivery.Kind.SUBSCRIPTION_REPORT, [debate_id], fmt)
        return report_response(report, fmt)


def parse_day(value, name, *, end=False):
    if not value:
        return None
    try:
        day = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ContractError(400, "VALIDATION_ERROR", f"{name}는 YYYY-MM-DD 형식이에요.")
    return timezone.make_aware(datetime.combine(day, time.max if end else time.min))


class DatasetView(DataApiView):
    """구독 고객용 기간 데이터셋(JSONL, 한 줄에 토론 하나). 기간별 비교에 쓴다."""

    def get(self, request):
        require_subscription(self.client)
        start = parse_day(request.query_params.get("from"), "from")
        end = parse_day(request.query_params.get("to"), "to", end=True)
        qs = closed_debates(timezone.now())
        if start:
            qs = qs.filter(ended_at__gte=start)
        if end:
            qs = qs.filter(ended_at__lte=end)
        category = request.query_params.get("category")
        if category:
            qs = qs.filter(category__name=category)
        ids = list(qs.order_by("ended_at", "pk").values_list("pk", flat=True)[:DATASET_LIMIT])
        now = timezone.now()
        lines = []
        for debate_id in ids:
            try:
                lines.append(json.dumps(build_report(debate_id, now=now), ensure_ascii=False))
            except ReportUnavailable:
                continue
        log_delivery(self.client, DataDelivery.Kind.DATASET, ids, "jsonl")
        response = HttpResponse("\n".join(lines) + ("\n" if lines else ""),
                                content_type="application/x-ndjson; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="yeongeopjung-dataset.jsonl"'
        return response


def digest_json(d, *, full=False):
    data = {
        "id": str(d.pk),
        "periodStart": d.period_start.isoformat(),
        "periodEnd": d.period_end.isoformat(),
        "category": d.category.name if d.category_id else None,
        "debates": d.stats.get("debates", 0),
        "participants": d.stats.get("participants", 0),
        "persuasions": d.stats.get("persuasions", 0),
        "averageChangeRate": d.stats.get("averageChangeRate"),
    }
    if full:
        data["byCategory"] = d.stats.get("byCategory", {})
        data["summary"] = d.summary
    return data


def approved_digests():
    return TrendDigest.objects.filter(status=TrendDigest.Review.APPROVED).exclude(summary="").select_related("category")


class DigestListView(DataApiView):
    """구독 고객용 기간 동향 요약(사람이 승인한 것만)."""

    def get(self, request):
        require_subscription(self.client)
        return Response({"data": {"digests": [digest_json(d) for d in approved_digests()[:100]]}})


class DigestDetailView(DataApiView):
    def get(self, request, digest_id):
        require_subscription(self.client)
        digest = approved_digests().filter(pk=digest_id).first()
        if digest is None:
            raise ContractError(404, "DIGEST_NOT_FOUND", "동향 요약을 찾을 수 없어요.")
        log_delivery(self.client, DataDelivery.Kind.DIGEST, digest.stats.get("debateIds", []), "digest")
        return Response({"data": digest_json(digest, full=True)})
