from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from debates.api.draft.serializers import SpaceDraftInput, draft_data
from debates.api.draft.views import active_category, validated_draft
from debates.api.posts.serializers import opinion_data
from debates.api.posts.views import opinion_cards, visible_opinions
from debates.api_contract import ContractError, IsActiveMember
from debates.demographics import participants_for_result
from debates.models import Debate, DebateParticipant, DebateStatistics, Stance
from debates.results import settle_debate_result, summarize_stances
from debates.serializers import utc
from discussions.ai.service import flat_source_ids
from discussions.models import AISummary, Opinion
from spaces.access import active_group_memberships, lock_space_actor, require_space_member, space_display_names

from .common import SpaceContractMixin
from .serializers import space_debate_item


TOP_OPINIONS_LIMIT = 5


def _ensure_closed_statistics(debate, now):
    with transaction.atomic():
        locked = Debate.objects.with_deadline().select_for_update().filter(pk=debate.pk).first()
        if locked is None:
            return None
        if locked.status == Debate.Status.OPEN and locked.deadline and locked.deadline <= now:
            locked.status = Debate.Status.CLOSED
            locked.closed_at = locked.deadline
            locked.ends_at = locked.deadline
            locked.save(update_fields=["status", "closed_at", "ends_at"])
        if locked.status != Debate.Status.CLOSED:
            return None
        stats = DebateStatistics.objects.filter(debate=locked).first()
        if stats is None:
            stats = settle_debate_result(locked)
        return stats


def _live_statistics_payload(debate):
    groups = (
        participants_for_result(debate)
        .values("initial_stance", "current_stance")
        .annotate(count=Count("id"))
        .order_by("initial_stance", "current_stance")
    )
    posts = Opinion.objects.filter(debate=debate, status=Opinion.Status.VISIBLE)
    post_counts = posts.aggregate(
        opinion_count=Count("id", filter=Q(parent__isnull=True)),
        rebuttal_count=Count("id", filter=Q(parent__isnull=False)),
    )
    summary = summarize_stances(groups)
    return {
        "counts": {
            "totalParticipants": summary["total_participants"],
            "opinionCount": post_counts["opinion_count"],
            "rebuttalCount": post_counts["rebuttal_count"],
            "finalPro": summary["final_pro"],
            "finalCon": summary["final_con"],
            "finalNeutral": summary["final_neutral"],
            "stanceChangedCount": summary["stance_changed_count"],
            "stanceKeptCount": summary["stance_kept_count"],
        },
        "sankeyData": summary["sankey_data"],
        "computedAt": None,
    }


def _persisted_statistics_payload(stats):
    return {
        "counts": {
            "totalParticipants": stats.total_participants,
            "opinionCount": stats.opinion_count,
            "rebuttalCount": stats.rebuttal_count,
            "finalPro": stats.final_pro,
            "finalCon": stats.final_con,
            "finalNeutral": stats.final_neutral,
            "stanceChangedCount": stats.stance_changed_count,
            "stanceKeptCount": stats.stance_kept_count,
        },
        "sankeyData": stats.sankey_data,
        "computedAt": utc(stats.computed_at),
    }


def _summaries_payload(debate):
    latest = []
    for stance in (Stance.PRO, Stance.CON):
        row = AISummary.objects.filter(debate=debate, stance=stance).order_by("-created_at", "-id").first()
        if row is not None:
            latest.append(row)
    source_ids = {int(i) for row in latest for i in flat_source_ids(row.source_opinion_ids) if str(i).isdigit()}
    visible = set(
        Opinion.objects.filter(
            debate=debate, pk__in=source_ids, status=Opinion.Status.VISIBLE,
        ).values_list("id", flat=True),
    )
    return [
        {
            "stance": row.stance,
            "summaryText": row.summary_text,
            "sourcePostIds": [
                str(i) for i in flat_source_ids(row.source_opinion_ids) if str(i).isdigit() and int(i) in visible
            ],
            "createdAt": utc(row.created_at),
        }
        for row in latest
        if all(str(i).isdigit() and int(i) in visible for i in flat_source_ids(row.source_opinion_ids))
    ]


class SpaceDebateListCreateView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request, space_id):
        membership = require_space_member(space_id, request.user)
        as_of = timezone.now()
        status_param = request.query_params.get("status")
        debates = Debate.objects.with_deadline().filter(space_id=space_id)

        if status_param == Debate.Status.DRAFT:
            if not membership.is_manager:
                raise ContractError(403, "SPACE_MANAGER_REQUIRED", "Only space managers can view draft debates.")
            debates = debates.filter(status=Debate.Status.DRAFT)
        elif status_param == Debate.Status.OPEN:
            debates = debates.filter(status=Debate.Status.OPEN).filter(
                Q(deadline__isnull=True) | Q(deadline__gt=as_of),
            )
        elif status_param == Debate.Status.CLOSED:
            debates = debates.filter(Q(status=Debate.Status.CLOSED) | Q(status=Debate.Status.OPEN, deadline__lte=as_of))
        elif status_param is None:
            allowed_statuses = [Debate.Status.OPEN, Debate.Status.CLOSED]
            if request.query_params.get("includeDrafts", "").lower() == "true":
                if not membership.is_manager:
                    raise ContractError(403, "SPACE_MANAGER_REQUIRED", "Only space managers can view draft debates.")
                allowed_statuses.append(Debate.Status.DRAFT)
            debates = debates.filter(status__in=allowed_statuses)
        else:
            raise ContractError(400, "FILTER_INVALID", "Use OPEN, CLOSED, or DRAFT.")

        items = [space_debate_item(debate, as_of) for debate in debates.order_by("-id")]
        return Response({"data": {"debates": items}})

    @transaction.atomic
    def post(self, request, space_id):
        actor = lock_space_actor(request.user)
        membership = require_space_member(space_id, actor, manager_only=True, active_space_only=True)
        data = validated_draft(SpaceDraftInput(data=request.data))
        category = active_category(data["categoryId"])
        identity_mode = data.get("identityMode", membership.space.default_identity_mode)
        result_visibility = data.get("resultVisibility", Debate.ResultVisibility.ALL_MEMBERS)
        debate = Debate.objects.create(
            creator=actor,
            space=membership.space,
            category=category,
            type=data["kind"],
            title=data["title"],
            content=data["content"],
            duration_minutes=data.get("durationMinutes"),
            identity_mode=identity_mode,
            result_visibility=result_visibility,
        )
        return Response({"data": draft_data(debate)}, status=201)


class SpaceDebateCloseView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def post(self, request, space_id, debate_id):
        require_space_member(space_id, request.user, manager_only=True)
        debate = (
            Debate.objects.with_deadline()
            .select_for_update()
            .filter(pk=debate_id, space_id=space_id)
            .first()
        )
        if debate is None:
            raise ContractError(404, "DEBATE_NOT_FOUND", "Debate not found.")
        if debate.status == Debate.Status.DRAFT:
            raise ContractError(409, "DEBATE_NOT_OPEN", "Draft debates cannot be closed.")
        if debate.status == Debate.Status.CANCELED:
            raise ContractError(409, "DEBATE_CANCELED", "Canceled debates cannot be closed.")

        now = timezone.now()
        if debate.status == Debate.Status.OPEN:
            closed_at = min(now, debate.deadline) if debate.deadline else now
            debate.status = Debate.Status.CLOSED
            debate.closed_at = closed_at
            debate.ends_at = closed_at
            debate.save(update_fields=["status", "closed_at", "ends_at"])

        stats = DebateStatistics.objects.filter(debate=debate).first()
        if stats is None:
            stats = settle_debate_result(debate)

        return Response({
            "data": {
                "debateId": str(debate.pk),
                "spaceId": str(debate.space_id),
                "status": debate.status,
                "closedAt": utc(debate.closed_at),
                "endsAt": utc(debate.ends_at),
                "resultReady": True,
                "computedAt": utc(stats.computed_at),
            },
        })


class SpaceDebateReportView(SpaceContractMixin, APIView):
    permission_classes = [IsActiveMember]

    def get(self, request, space_id, debate_id):
        require_space_member(space_id, request.user, manager_only=True)
        debate = (
            Debate.objects.with_deadline()
            .select_related("category")
            .filter(pk=debate_id, space_id=space_id)
            .first()
        )
        if debate is None:
            raise ContractError(404, "DEBATE_NOT_FOUND", "Debate not found.")
        if debate.status in (Debate.Status.DRAFT, Debate.Status.CANCELED):
            raise ContractError(409, "REPORT_UNAVAILABLE", "Report is only available for open or closed debates.")

        now = timezone.now()
        effective = debate.effective_status(now)
        is_final = effective == Debate.Status.CLOSED
        if is_final:
            stats = _ensure_closed_statistics(debate, now)
            debate.refresh_from_db(fields=["status", "closed_at", "ends_at"])
            if stats is None or debate.status != Debate.Status.CLOSED:
                raise ContractError(409, "REPORT_UNAVAILABLE", "Report is only available for open or closed debates.")
            stats_payload = _persisted_statistics_payload(stats)
        else:
            stats_payload = _live_statistics_payload(debate)

        membership_counts = active_group_memberships().filter(space_id=space_id).aggregate(
            members=Count("pk"),
            participants=Count("pk", filter=Q(user_id__in=DebateParticipant.objects.filter(
                debate=debate,
            ).values("user_id"))),
        )
        active_member_count = membership_counts["members"]
        active_participant_count = membership_counts["participants"]
        total_participants = stats_payload["counts"]["totalParticipants"]
        participation_rate = (
            round(active_participant_count / active_member_count, 4)
            if active_member_count > 0
            else 0.0
        )

        top_posts = list(
            opinion_cards(
                visible_opinions().filter(debate=debate, parent__isnull=True),
            ).order_by("-persuasion_count", "-upvote_count", "-id")[:TOP_OPINIONS_LIMIT],
        )

        is_real_name = debate.identity_mode == Debate.IdentityMode.REAL_NAME
        participants_qs = None
        participants_list = None
        name_map = None

        if is_real_name:
            participants_qs = list(
                DebateParticipant.objects.select_related("user")
                .filter(debate=debate)
                .exclude(user__status=User.Status.DELETED)
                .annotate(
                    visible_opinion_count=Count(
                        "opinion",
                        filter=Q(opinion__status=Opinion.Status.VISIBLE),
                    ),
                )
                .order_by("joined_at", "id"),
            )
            user_ids = {p.user_id for p in participants_qs} | {post.participant.user_id for post in top_posts}
            name_map = space_display_names(space_id, user_ids)
            participants_list = [
                {
                    "participantId": str(p.pk),
                    "userId": str(p.user_id),
                    "displayName": name_map.get(p.user_id) or p.user.nickname,
                    "initialStance": p.initial_stance,
                    "currentStance": p.current_stance,
                    "stanceChanged": p.initial_stance != p.current_stance,
                    "opinionCount": p.visible_opinion_count,
                    "joinedAt": utc(p.joined_at),
                }
                for p in participants_qs
            ]

        return Response({
            "data": {
                "debate": {
                    "id": str(debate.pk),
                    "spaceId": str(debate.space_id),
                    "title": debate.title,
                    "kind": debate.type,
                    "status": effective,
                    "isFinal": is_final,
                    "identityMode": debate.identity_mode,
                    "resultVisibility": debate.result_visibility,
                    "startedAt": utc(debate.started_at),
                    "endsAt": utc(debate.deadline if not is_final else debate.ends_at),
                    "closedAt": utc(debate.closed_at),
                },
                "participation": {
                    "activeMemberCount": active_member_count,
                    "activeParticipantCount": active_participant_count,
                    "nonParticipantCount": active_member_count - active_participant_count,
                    "totalParticipants": total_participants,
                    "participationRate": participation_rate,
                },
                "counts": stats_payload["counts"],
                "sankeyData": stats_payload["sankeyData"],
                "computedAt": stats_payload["computedAt"],
                "summaries": _summaries_payload(debate),
                "topOpinions": [
                    opinion_data(post, debate=debate, name_map=name_map)
                    for post in top_posts
                ],
                "participants": participants_list,
            },
        })
