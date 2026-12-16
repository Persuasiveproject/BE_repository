import hashlib
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from debates.api_contract import ContractError
from debates.serializers import utc
from debates.insight_report import ReportUnavailable, build_report, load_closed_debate

from .models import DataClient, DataDelivery, ReportOrder

KEY_PREFIX = "yd_"
PLAN_DAYS = {DataClient.Plan.MONTHLY: 30, DataClient.Plan.YEARLY: 365}
OPEN_STATUSES = (ReportOrder.Status.REQUESTED, ReportOrder.Status.AWAITING_PAYMENT, ReportOrder.Status.PAID)


def hash_key(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_api_key(client):
    """새 키를 발급하고 이전 키는 바로 못 쓰게 한다. 원문은 이때 한 번만 돌려준다."""
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    client.api_key_hash = hash_key(raw)
    client.api_key_prefix = raw[:10]
    client.save(update_fields=["api_key_hash", "api_key_prefix"])
    return raw


def client_for_key(raw):
    if not raw or not raw.startswith(KEY_PREFIX):
        return None
    return DataClient.objects.filter(api_key_hash=hash_key(raw)).first()


# ---- 고객 주문 --------------------------------------------------------------

def create_order(client, data):
    kind = data.get("kind")
    if kind == ReportOrder.Kind.SINGLE:
        try:
            debate_id = int(data.get("debateId"))
        except (TypeError, ValueError):
            raise ContractError(400, "VALIDATION_ERROR", "debateId를 숫자로 보내 주세요.")
        try:
            debate = load_closed_debate(debate_id)
        except ReportUnavailable:
            raise ContractError(404, "REPORT_NOT_AVAILABLE", "종료된 토론만 주문할 수 있어요.")
        existing = ReportOrder.objects.filter(
            client=client, kind=kind, debate=debate,
            status__in=(*OPEN_STATUSES, ReportOrder.Status.DELIVERED),
        ).first()
        if existing:
            return existing, False
        return ReportOrder.objects.create(client=client, kind=kind, debate=debate), True
    if kind == ReportOrder.Kind.REQUEST:
        topic = " ".join(str(data.get("topic") or "").split())
        if not 2 <= len(topic) <= 200:
            raise ContractError(400, "VALIDATION_ERROR", "의뢰 주제를 2~200자로 적어 주세요.")
        note = str(data.get("note") or "").strip()[:2000]
        return ReportOrder.objects.create(client=client, kind=kind, topic=topic, note=note), True
    if kind == ReportOrder.Kind.SUBSCRIPTION:
        plan = data.get("plan")
        if plan not in PLAN_DAYS:
            raise ContractError(400, "VALIDATION_ERROR", "plan은 MONTHLY 또는 YEARLY예요.")
        return ReportOrder.objects.create(client=client, kind=kind, plan=plan), True
    raise ContractError(400, "VALIDATION_ERROR", "kind는 SINGLE, REQUEST, SUBSCRIPTION 중 하나예요.")


def order_json(order):
    return {
        "id": str(order.pk),
        "kind": order.kind,
        "status": order.status,
        "debateId": str(order.debate_id) if order.debate_id else None,
        "plan": order.plan or None,
        "topic": order.topic or None,
        "debateTitle": order.debate.title if order.debate_id else None,
        "priceKrw": order.price_krw,
        "createdAt": utc(order.created_at),
        "quotedAt": utc(order.quoted_at),
        "paidAt": utc(order.paid_at),
        "deliveredAt": utc(order.delivered_at),
        "reportReady": order.status == ReportOrder.Status.DELIVERED and order.report is not None,
    }


# ---- 관리자 처리 ------------------------------------------------------------

class OrderStateError(Exception):
    pass


@transaction.atomic
def send_quote(order_id):
    order = ReportOrder.objects.select_for_update().get(pk=order_id)
    if order.status != ReportOrder.Status.REQUESTED:
        raise OrderStateError("접수 상태인 주문만 견적을 보낼 수 있어요.")
    if order.price_krw is None:
        raise OrderStateError("견적 금액을 먼저 입력해 주세요.")
    order.status = ReportOrder.Status.AWAITING_PAYMENT
    order.quoted_at = timezone.now()
    order.save(update_fields=["status", "quoted_at", "updated_at"])
    return order


@transaction.atomic
def confirm_payment(order_id, *, now=None):
    """입금·세금계산서 확인 후 결제 완료로 바꾸고, 바로 줄 수 있으면 제공까지 한다."""
    now = now or timezone.now()
    order = ReportOrder.objects.select_for_update().select_related("client").get(pk=order_id)
    if order.status != ReportOrder.Status.AWAITING_PAYMENT:
        raise OrderStateError("결제 대기 상태인 주문만 결제를 확인할 수 있어요.")
    if not order.payment_method:
        raise OrderStateError("결제 수단을 먼저 입력해 주세요.")
    order.status = ReportOrder.Status.PAID
    order.paid_at = now
    order.save(update_fields=["status", "paid_at", "updated_at"])
    if order.kind == ReportOrder.Kind.SUBSCRIPTION:
        client = DataClient.objects.select_for_update().get(pk=order.client_id)
        start = client.subscription_until if client.subscribed(now) else now
        client.subscription_until = start + timedelta(days=PLAN_DAYS[order.plan])
        client.subscription_plan = order.plan
        client.save(update_fields=["subscription_until", "subscription_plan"])
        order.status = ReportOrder.Status.DELIVERED
        order.delivered_at = now
        order.save(update_fields=["status", "delivered_at", "updated_at"])
    elif order.debate_id:
        _deliver(order, now)
    return order


def _deliver(order, now):
    try:
        order.report = build_report(order.debate_id, now=now)
    except ReportUnavailable:
        return False  # 의뢰형 토론이 아직 진행 중이면 결제 완료 상태로 둔다.
    order.status = ReportOrder.Status.DELIVERED
    order.delivered_at = now
    order.save(update_fields=["report", "status", "delivered_at", "updated_at"])
    return True


@transaction.atomic
def deliver_order(order_id, *, now=None):
    order = ReportOrder.objects.select_for_update().get(pk=order_id)
    if order.status != ReportOrder.Status.PAID or order.kind == ReportOrder.Kind.SUBSCRIPTION:
        raise OrderStateError("결제 완료된 단건·의뢰형 주문만 제공할 수 있어요.")
    if not order.debate_id:
        raise OrderStateError("의뢰형 주문에 연결할 토론을 먼저 골라 주세요.")
    if not _deliver(order, now or timezone.now()):
        raise OrderStateError("연결한 토론이 아직 끝나지 않았어요.")
    return order


@transaction.atomic
def cancel_order(order_id):
    order = ReportOrder.objects.select_for_update().get(pk=order_id)
    if order.status in (ReportOrder.Status.DELIVERED, ReportOrder.Status.CANCELED):
        raise OrderStateError("제공했거나 이미 취소한 주문은 취소할 수 없어요.")
    order.status = ReportOrder.Status.CANCELED
    order.save(update_fields=["status", "updated_at"])
    return order


def log_delivery(client, kind, debate_ids, file_format, order=None):
    DataDelivery.objects.create(client=client, order=order, kind=kind,
                                debate_ids=[int(i) for i in debate_ids], file_format=file_format)
