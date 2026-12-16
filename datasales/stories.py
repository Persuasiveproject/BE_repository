"""공개용 '토론 이야기'. 관리자가 발행한 글만, 로그인 없이 읽는다.

판매용 리포트와 나눈다: 공개에는 최종 비율·바꾼 비율·설득 의견 3개·쟁점만 담고,
참여자 분포·설득 방향별 건수·데이터셋은 판매용에만 남긴다.
"""
from django.db.models import Q
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from debates.api_contract import ContractError, ContractResponseMixin
from debates.insight_report import ReportUnavailable, build_report
from debates.serializers import utc

from .models import DebateInsight

PAGE_SIZE = 20
PUBLIC_OPINIONS = 3


def published():
    return (DebateInsight.objects.filter(story_status=DebateInsight.Story.PUBLISHED)
            .exclude(Q(story_title="") | Q(story_body=""))
            .select_related("debate__category").order_by("-published_at", "-pk"))


def story_card(insight):
    d = insight.debate
    return {
        "debateId": str(d.pk),
        "title": insight.story_title,
        "debateTitle": d.title,
        "category": d.category.name,
        "type": d.type,
        "publishedAt": utc(insight.published_at),
        "preview": " ".join(insight.story_body.split())[:120],
    }


def story_detail(insight):
    report = build_report(insight.debate_id)
    st = report["stance"]
    stats = {
        "participants": st["totalParticipants"],
        "final": {k: v["rate"] for k, v in st["final"].items()},
        "changeRate": st.get("changeRate") if st["detailed"] else None,
    }
    opinions = [
        {"stanceAtWrite": o["stanceAtWrite"], "persuadedCount": o["persuadedCount"], "excerpt": o["excerpt"]}
        for o in report["persuasion"]["topOpinions"][:PUBLIC_OPINIONS]
    ]
    return {**story_card(insight), "body": insight.story_body, "closedAt": utc(insight.debate.closed_at),
            "stats": stats, "persuasiveOpinions": opinions, "issues": report["ai"]["issues"]}


class PublicView(ContractResponseMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


class StoryListView(PublicView):
    def get(self, request):
        try:
            page = max(1, int(request.query_params.get("page", 1)))
        except ValueError:
            raise ContractError(400, "VALIDATION_ERROR", "page는 1 이상의 숫자예요.")
        rows = list(published()[(page - 1) * PAGE_SIZE: page * PAGE_SIZE + 1])
        return Response({"data": {"stories": [story_card(i) for i in rows[:PAGE_SIZE]], "page": page,
                                  "hasNext": len(rows) > PAGE_SIZE}})


class StoryDetailView(PublicView):
    def get(self, request, debate_id):
        insight = published().filter(debate_id=debate_id).first()
        if insight is None:
            raise ContractError(404, "STORY_NOT_FOUND", "발행된 토론 이야기가 없어요.")
        try:
            return Response({"data": story_detail(insight)})
        except ReportUnavailable:
            raise ContractError(404, "STORY_NOT_FOUND", "발행된 토론 이야기가 없어요.")
