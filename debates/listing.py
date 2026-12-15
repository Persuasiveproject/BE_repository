import re
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .api_contract import MAX_ID, ContractError
from .models import Category, Debate
from .serializers import utc


VISIBLE_STATUSES = (Debate.Status.OPEN, Debate.Status.CLOSED)


ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")


def filter_category(debates, category_id, *, active_only=False):
    categories = Category.objects.all()
    if active_only:
        categories = categories.filter(is_active=True)
    if (
        not ID_PATTERN.fullmatch(category_id) or int(category_id) > MAX_ID
        or not categories.filter(pk=category_id).exists()
    ):
        raise ContractError(400, "FILTER_INVALID", "Use an existing category ID.")
    return debates.filter(category_id=category_id)


def by_recent_participation(debates, as_of):
    recent = Q(debateparticipant__joined_at__gt=as_of - timedelta(hours=24),
               debateparticipant__joined_at__lte=as_of) & ~Q(debateparticipant__user__status="DELETED")
    return debates.annotate(recent_joins=Count("debateparticipant", filter=recent)).order_by(
        "-recent_joins", "-created_at", "-pk",
    )


def filter_visible(debates, status, as_of, *, public_only=True):
    # debates must come from Debate.objects.with_deadline().
    if status is not None and status not in VISIBLE_STATUSES:
        raise ContractError(400, "FILTER_INVALID", "Use OPEN or CLOSED.")
    visible = debates.filter(status__in=VISIBLE_STATUSES)
    if public_only:
        visible = visible.filter(space__isnull=True)
    if status == Debate.Status.OPEN:
        visible = visible.filter(status=Debate.Status.OPEN).filter(
            Q(deadline__isnull=True) | Q(deadline__gt=as_of),
        )
    if status == Debate.Status.CLOSED:
        visible = visible.filter(Q(status=Debate.Status.CLOSED) | Q(deadline__lte=as_of))
    return visible


def today_joins(debate_ids, as_of):
    """토론별로 오늘(서비스 시간대 0시부터) 새로 참여한 인원. 탈퇴한 회원은 세지 않는다.

    진행 중 찬반 비율은 공개하지 않으므로 인원만 센다.
    """
    from .models import DebateParticipant
    if not debate_ids:
        return {}
    start = timezone.localtime(as_of).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = (DebateParticipant.objects.filter(debate_id__in=debate_ids, joined_at__gte=start, joined_at__lte=as_of)
            .exclude(user__status="DELETED").values("debate_id").annotate(n=Count("id")))
    counts = {row["debate_id"]: row["n"] for row in rows}
    return {debate_id: counts.get(debate_id, 0) for debate_id in debate_ids}


def top_opinions(debate_ids):
    """토론별로 찬성·반대 쪽에서 공감을 가장 많이 받은 원글 하나씩(홈 카드용). 없으면 null."""
    from discussions.models import Opinion
    if not debate_ids:
        return {}
    rows = (Opinion.objects.filter(debate_id__in=debate_ids, parent__isnull=True, status=Opinion.Status.VISIBLE,
                                   stance_at_write__in=("PRO", "CON"))
            .order_by("debate_id", "stance_at_write", "-upvote_count", "-id")
            .distinct("debate_id", "stance_at_write")
            .values("id", "debate_id", "stance_at_write", "content", "upvote_count"))
    result = {debate_id: {"PRO": None, "CON": None} for debate_id in debate_ids}
    for row in rows:
        result[row["debate_id"]][row["stance_at_write"]] = {
            "postId": str(row["id"]), "content": row["content"][:200], "upvoteCount": row["upvote_count"],
        }
    return result


def debate_list_item(debate, as_of, *, today=None, top=None):
    status = debate.effective_status(as_of)
    closed_at = debate.deadline if debate.status != status else debate.closed_at
    extra = {}
    if today is not None:
        extra["todayParticipantCount"] = today
    if top is not None:
        extra["topOpinions"] = top
    return {
        "id": str(debate.pk),
        "kind": debate.type,
        "title": debate.title,
        "status": status,
        "createdAt": utc(debate.created_at),
        "categoryId": str(debate.category_id),
        "participantCount": debate.public_participant_count(status),
        "opinionCount": debate.opinion_count,
        "viewCount": debate.view_count,
        "startedAt": utc(debate.started_at),
        "endsAt": utc(debate.deadline),
        "closedAt": utc(closed_at),
        "canceledAt": utc(debate.canceled_at),
        **extra,
    }
