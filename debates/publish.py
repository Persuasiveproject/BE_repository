from datetime import timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from accounts.identity import require_verified_identity
from accounts.models import User
from economy.models import CoinTransaction
from spaces.access import require_debate_access
from spaces.models import Space

from .api_contract import ContractError
from .idempotency import request_hash, require_valid_key, save_response, saved_response
from .listing import filter_visible
from .models import Debate, DebateImage
from .serializers import utc


PUBLISH_COST = 1
MAX_ACTIVE_DEBATES = 3
MAX_DAILY_PUBLICATIONS = 3
SEOUL = ZoneInfo("Asia/Seoul")


def check_publish_limits(account, now):
    own_debates = Debate.objects.filter(creator=account, space__isnull=True)
    active = filter_visible(own_debates.with_deadline(), Debate.Status.OPEN, now)
    if active.count() >= MAX_ACTIVE_DEBATES:
        raise ContractError(
            409, "PUBLISH_LIMIT_EXCEEDED", "You already have 3 active debates.",
            details={"limitType": "ACTIVE", "limit": MAX_ACTIVE_DEBATES},
        )

    day_start = timezone.localtime(now, SEOUL).replace(hour=0, minute=0, second=0, microsecond=0)
    published_today = own_debates.exclude(status=Debate.Status.DRAFT).filter(
        started_at__gte=day_start, started_at__lt=day_start + timedelta(days=1),
    )
    if published_today.count() >= MAX_DAILY_PUBLICATIONS:
        raise ContractError(
            409, "PUBLISH_LIMIT_EXCEEDED", "You already published 3 debates today.",
            details={"limitType": "DAILY", "limit": MAX_DAILY_PUBLICATIONS},
        )


@transaction.atomic
def publish_debate(*, debate_id, user, idempotency_key, request_path):
    require_valid_key(idempotency_key)

    # Lock order matches change_stance: debate -> user.
    debate = Debate.objects.select_for_update(of=("self",)).select_related("space").filter(pk=debate_id).first()
    if debate is None:
        raise ContractError(404, "NOT_FOUND", "Debate not found.")
    if debate.space_id is not None:
        require_debate_access(user, debate, manager_only=True)
        if debate.space.status != Space.Status.ACTIVE:
            raise ContractError(409, "SPACE_ARCHIVED", "This space is archived.")
    elif debate.creator_id != user.pk:
        raise ContractError(403, "NOT_DEBATE_CREATOR", "Only the creator can publish this debate.")
    account = User.objects.select_for_update().filter(pk=user.pk).first()
    if account is None or account.status != User.Status.ACTIVE:
        raise ContractError(403, "FORBIDDEN", "This account cannot publish debates.")
    require_verified_identity(account.pk)

    scope = {
        "user": user,
        "http_method": "POST",
        "request_path": request_path,
        "idempotency_key": idempotency_key,
    }
    body_hash = request_hash([])
    saved = saved_response(scope, body_hash)
    if saved is not None:
        return saved

    if debate.status != Debate.Status.DRAFT:
        raise ContractError(409, "NOT_DRAFT", "Only drafts can be published.")
    if DebateImage.objects.filter(debate=debate).exclude(status=DebateImage.Status.READY).exists():
        raise ContractError(409, "ASSET_NOT_READY", "Images are still being checked.")

    now = timezone.now()
    cost = 0 if debate.space_id is not None else PUBLISH_COST
    if cost > 0:
        if account.coin_balance < cost:
            raise ContractError(409, "INSUFFICIENT_COINS", "Not enough coins to publish.")
        check_publish_limits(account, now)
        account.coin_balance -= cost
        account.save(update_fields=["coin_balance"])
        CoinTransaction.objects.create(
            user=account, amount=-cost, type=CoinTransaction.Type.DEBATE_CREATE,
            balance_after=account.coin_balance,
            ref_type=CoinTransaction.RefType.DEBATE, ref_id=debate.pk,
        )

    if debate.type == Debate.Type.ENDLESS:
        duration = timedelta(hours=72)
    else:
        duration = timedelta(minutes=debate.duration_minutes)
    debate.status = Debate.Status.OPEN
    debate.coin_cost = cost
    debate.started_at = now
    debate.ends_at = now + duration
    debate.save(update_fields=["status", "coin_cost", "started_at", "ends_at"])

    response = {"data": {
        "debateId": str(debate.pk),
        "status": debate.status,
        "startedAt": utc(debate.started_at),
        "endsAt": utc(debate.ends_at),
        "coinBalance": account.coin_balance,
    }}
    save_response(scope, body_hash, response, 200)
    return response, 200
